"""重复比对逻辑层：图片按 MD5 精准分组，视频按 MD5 + 段级指纹分组。

视频判定分四层，语义各不相同：

    ┌ 完全重复视频（video_exact）
    │    MD5 相同 —— 字节级副本，可安全删除。
    ├ 同一内容视频（video_same）
    │   段级指纹对齐后「占比 >= 阈值」**且两侧均无未匹配的独有内容**——
    │   同一段内容的不同版本（二次压制/改分辨率/换封装）。
    │   ⚠ 碎片被整片完整包含（占比=1.0 但时长不等价）会被降级为
    │   video_contained（不可删），见 _containment_downgrade。
    ├ 非完整副本（video_contained）
    │   占比达到阈值，但任一侧存在共享窗口之外的独有内容（短视频被
    │   长片包含、或两侧各含独有段落）。删任何一份都会丢内容，
    │   因此 deletable=False，仅提示人工复核。
    ├ 含相同片段（video_segment）
    │   共享时长足够长但占比低 —— 混剪、合辑、二次创作。
    │   ⚠ 这类文件互为**片段关系而非副本**，删除会丢失独有内容，
    │   因此 deletable=False，也不计入"可释放空间"。
    └ 文字相似视频（video_ocr，回退）
        OCR 文本高度一致但画面不同（如换画面的同字幕重传），同样不可删除。

历史实现（16 帧 pHash + 双向平均）已由 `video_segment` 取代：它要求两视频
时长严格一致才能让采样点逐点重合，对碎片/裁剪/加黑边的召回为 0。
"""

from collections import defaultdict
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, as_completed, wait
from dataclasses import dataclass, field
import os
import time

from .video_ocr import OCREngine, ocr_text_from_frames, text_similarity, normalize_text
from .video_segment import extract_signature, match_pair, classify, _span
from .video_refine import refine_cached, refine_and_cache
from .feedback import canonical_path
from . import sigcache, indexdb

# 分组标签常量
TAG_IMAGE_EXACT = "image_exact"
TAG_VIDEO_EXACT = "video_exact"
TAG_VIDEO_SAME = "video_same"
TAG_VIDEO_SEGMENT = "video_segment"
TAG_VIDEO_OCR = "video_ocr"
TAG_VIDEO_REVIEW = "video_review"
TAG_VIDEO_MERGE = "video_merge_suggested"
TAG_VIDEO_CONTAINED = "video_contained"
TAG_IMAGE_SIMILAR = "image_similar"

LABELS = {
    TAG_IMAGE_EXACT: "完全相同图片",
    TAG_IMAGE_SIMILAR: "相似图片（请人工确认）",
    TAG_VIDEO_EXACT: "完全重复视频",
    TAG_VIDEO_SAME: "同一内容视频",
    TAG_VIDEO_CONTAINED: "短视频被长片包含·不可删",
    TAG_VIDEO_SEGMENT: "含相同片段",
    TAG_VIDEO_OCR: "文字相似视频",
    TAG_VIDEO_REVIEW: "疑似相似场景·人工核查",
    TAG_VIDEO_MERGE: "中段重叠·建议合并剪辑",
}

# 可安全删除（互为副本）的类型：只有这些计入"可释放空间"
_DELETABLE_KINDS = (TAG_IMAGE_EXACT, TAG_VIDEO_EXACT, TAG_VIDEO_SAME)
_REVIEW_KINDS = (TAG_VIDEO_REVIEW, TAG_VIDEO_MERGE, TAG_VIDEO_CONTAINED)

# OCR 回退判定的门槛：文本足够长且高度一致
OCR_FALLBACK_SIM = 0.90
OCR_MIN_CHARS = 60

MERGE_EXTRA_MIN_SEC = 3.0
MERGE_EXTRA_MIN_FRACTION = 0.05
MERGE_MIN_SHARED_SEC = 12.0
MERGE_MIN_SHARED_RATIO = 0.25
REVIEW_AMBIGUITY = 0.42
# 包含/部分重叠降级门槛：共享窗口之外的独有内容超过该值则不再视为完整副本。
# 与 _merge_advice 的扩展门槛保持一致口径。
CONTAINED_EXTRA_MIN_SEC = 3.0
CONTAINED_EXTRA_MIN_FRACTION = 0.05


def _merge_advice(m, path_q, path_t, duration_q, duration_t):
    """非破坏性地提示中段重合而两侧仍含不同内容，可人工合并剪辑。"""
    if not m.q_range or not m.t_range or min(duration_q, duration_t) <= 0:
        return None
    # A brief overlap is a reusable segment, not sufficient evidence for a re-edit.
    shared_ratio = m.shared_sec / max(1e-6, min(float(duration_q), float(duration_t)))
    if m.shared_sec < MERGE_MIN_SHARED_SEC or shared_ratio < MERGE_MIN_SHARED_RATIO:
        return None
    ranges = (m.q_range, m.t_range)
    paths = (path_q, path_t)
    durations = (duration_q, duration_t)
    extras = []
    for (start, end), path, duration in zip(ranges, paths, durations):
        if start < -0.05 or end > duration + 0.05 or end <= start:
            return None
        head = max(0.0, start)
        tail = max(0.0, duration - end)
        # Sampling/offset error can reach a few seconds: only surface clear extensions.
        threshold = max(MERGE_EXTRA_MIN_SEC, duration * MERGE_EXTRA_MIN_FRACTION)
        extras.append((path, head, tail, threshold))
    # Recommend re-edit only when the clips contribute complementary ends:
    # one has a clear lead-in and the other a clear tail after the shared middle.
    q, t = extras
    q_head, q_tail = q[1] >= q[3], q[2] >= q[3]
    t_head, t_tail = t[1] >= t[3], t[2] >= t[3]
    if not ((q_head and t_tail) or (q_tail and t_head)):
        return None
    selected = ((q, "head" if q_head and t_tail else "tail"),
                (t, "tail" if q_head and t_tail else "head"))
    lines = []
    for (path, head, tail, _threshold), side in selected:
        name = os.path.basename(path)
        extra = head if side == "head" else tail
        label = "前面" if side == "head" else "后面"
        lines.append(f"{name} {label}多约 {extra:.1f}s")
    return ("两段画面在中间重合，但视频各自有未匹配的前后内容：" +
            "；".join(lines) + "。可人工对照后合并重剪；原文件不会自动删除。")


def _containment_downgrade(m) -> bool:
    """same 判定的安全闸：任一侧存在明显未匹配的独有内容 → 并非完整副本。

    典型场景：48s 短片完全包含于 60s 长片，score=1.0 却互不等价——
    短片若码率更高，按体积保留的默认策略反而会把长片（连同其独有的
    前后内容）送进废纸篓。两侧各含独有段落的「中段重叠但不互补」
    同样危险：删任何一份都会丢失独有内容。

    独有内容用 expansion（共享窗口外的前后缀秒数）度量，门槛与
    _merge_advice 一致：max(3s, 时长的 5%)。返回 True 时调用方应把
    same 降级为 TAG_VIDEO_CONTAINED（不可删除，仅提示复核）。
    """
    if not (m.q_range and m.t_range and m.q_full_dur > 0 and m.t_full_dur > 0):
        return False
    q_extra = sum(m.q_expansion or (0.0, 0.0))
    t_extra = sum(m.t_expansion or (0.0, 0.0))
    q_gate = max(CONTAINED_EXTRA_MIN_SEC, m.q_full_dur * CONTAINED_EXTRA_MIN_FRACTION)
    t_gate = max(CONTAINED_EXTRA_MIN_SEC, m.t_full_dur * CONTAINED_EXTRA_MIN_FRACTION)
    return q_extra > q_gate or t_extra > t_gate


def _effective_match_kind(m, threshold, advice=None):
    """Only strong, stable temporal evidence may make a candidate deletable."""
    base_kind = classify(m, threshold)
    advice = advice if advice is not None else getattr(m, "candidate_recommendation", None)
    if (advice is None and m.q_source_path and m.t_source_path
            and m.q_full_dur > 0 and m.t_full_dur > 0):
        advice = _merge_advice(m, m.q_source_path, m.t_source_path,
                               m.q_full_dur, m.t_full_dur)
        m.candidate_recommendation = advice
    if base_kind is None:
        return None
    if getattr(m, "geometry_rejected", False) or getattr(m, "geometry_state", "") == "rejected":
        return None
    if getattr(m, "refinement_failed", False):
        return TAG_VIDEO_REVIEW
    if getattr(m, "low_information", False) and getattr(m, "geometry_state", "") != "passed":
        return TAG_VIDEO_REVIEW
    if m.low_confidence and m.ambiguity >= REVIEW_AMBIGUITY:
        return TAG_VIDEO_REVIEW
    # 注意：alignment_coverage = 对齐上的采样点数 / **查询视频自身**的总点数，
    # 因此它是「这条视频里有多大比例被对上」，而不是「匹配结果可不可信」。
    # 对「含相同片段」（长片里复用一小段）这个值天然就低——拿它当门槛会把
    # 真实命中整批降级成"人工核查"（实测「周也系列01↔三」共享 315s、时间推进
    # 一致性 1.00、歧义 0.00，仅因 cov=0.35 被降级）。
    # 这里按分类分别设门槛：只有「同一内容」才要求高覆盖率。
    if m.temporal_consistency < 0.55:
        return TAG_VIDEO_REVIEW
    if base_kind == "same" and m.alignment_coverage < 0.55:
        return TAG_VIDEO_REVIEW
    if advice and base_kind == "same":
        # Re-edit recommendations are reserved for same-content/containment matches.
        # A short shared ad or a segment reused in another video is only a segment hit.
        return TAG_VIDEO_MERGE
    if (base_kind == "same" and not (m.q_range and m.t_range
                                   and m.q_full_dur > 0 and m.t_full_dur > 0)):
        return TAG_VIDEO_REVIEW
    if base_kind == "same" and _containment_downgrade(m):
        # 占比达标不代表互为副本：短视频被长片包含（或两侧各含独有内容）
        # 时删任何一份都会丢失独有内容，必须降级为不可删、仅提示复核。
        return TAG_VIDEO_CONTAINED
    return base_kind


# 分组结果排序权重（越小越靠前）
_KIND_ORDER = {
    TAG_IMAGE_EXACT: 0, TAG_VIDEO_EXACT: 1, TAG_VIDEO_SAME: 2,
    TAG_VIDEO_CONTAINED: 3, TAG_VIDEO_SEGMENT: 4, TAG_VIDEO_MERGE: 5,
    TAG_VIDEO_REVIEW: 6, TAG_IMAGE_SIMILAR: 7, TAG_VIDEO_OCR: 8,
}


def _ocr_workers(cap=4):
    """特征提取并行度：解码 + Vision 识别为计算/内存偏重型，
    限流在 2~cap，避免过多解码线程抢占内存与神经引擎拖慢系统。"""
    return max(2, min(cap, (os.cpu_count() or 4) // 2 or 2))


@dataclass
class DuplicateGroup:
    """一个重复分组。"""

    kind: str
    files: list = field(default_factory=list)
    detail: str = ""          # 供 UI 展示的补充信息（如"共享 12.0s｜00:40–00:52"）
    match_ranges: dict = field(default_factory=dict)  # path -> (start_sec, end_sec)
    match_offset: float | None = None
    match_shared_sec: float = 0.0
    advice: str = ""
    confidence: float = 1.0
    warning: str = ""
    manual_keep: str = ""     # 手动保留策略下用户指定的保留文件路径（UI 层维护）

    @property
    def label(self) -> str:
        return LABELS.get(self.kind, "重复文件")

    @property
    def deletable(self) -> bool:
        """组内文件是否互为副本（可安全删除多余份）。"""
        return self.kind in _DELETABLE_KINDS

    @property
    def size(self) -> int:
        """组内单份文件大小（取第一个）。"""
        return self.files[0].size if self.files else 0

    @property
    def wasted_bytes(self) -> int:
        """若每组仅保留一份，可释放的空间。

        仅对"互为副本"的分组生效：片段包含/文字相似的文件各含独有内容，
        删掉并不等于释放冗余。
        """
        if len(self.files) < 2 or not self.deletable:
            return 0
        total = sum(f.size for f in self.files)
        keep = max(f.size for f in self.files)
        return total - keep


def group_images_by_md5(images):
    """图片按 MD5 精准分组，并遵守独立的用户“不同文件”反馈。"""
    buckets = defaultdict(list)
    for m in images:
        if m.md5:
            buckets[m.md5].append(m)

    from .feedback import get_ignored_pairs, canonical_pair
    ignored = get_ignored_pairs([m.path for m in images])
    groups = []
    for md5, items in buckets.items():
        if len(items) < 2:
            continue
        items.sort(key=lambda x: x.path)
        partitions = []
        for media in items:
            # Add only if no explicitly rejected pair would be reconnected in this group.
            target = next((part for part in partitions
                           if all(canonical_pair(media.path, prior.path) not in ignored
                                  for prior in part)), None)
            if target is None:
                partitions.append([media])
            else:
                target.append(media)
        for part in partitions:
            if len(part) >= 2:
                for it in part:
                    it.tag = TAG_IMAGE_EXACT
                groups.append(DuplicateGroup(kind=TAG_IMAGE_EXACT, files=part))
    return groups


# ---------------- 视频分组 ----------------
def _extract_one(media, ocr_engine, ocr_on, on_log, should_stop=None,
                 hwaccel=False, threads=0, chunks=1):
    """单个视频：段级签名 + OCR 文本。

    先查磁盘缓存（键 = 路径 + 大小 + 修改时间 + 算法版本）。命中时连 OCR 文本
    一起拿回，不重新解码、不重跑 Vision —— 这是「同一目录再扫一次」能把
    分钟级降到秒级的关键。

    OCR 复用的 3 张彩色帧由解码通道在采样后按时间点单独抓取（约 0.05s/张），
    不再需要为 OCR 保留整段解码帧。
    """
    hit = sigcache.load(media.path, media.size, media.mtime)
    if hit is not None:
        sig, text = hit
        return media, sig, text, True

    sig = extract_signature(media.path, on_log=on_log, should_stop=should_stop,
                            hwaccel=hwaccel, want_probes=ocr_on,
                            threads=threads, chunks=chunks)
    text = ""
    if ocr_on and sig.probes:
        try:
            text = normalize_text(ocr_text_from_frames(sig.probes, ocr_engine))
        except Exception as e:  # OCR 失败不影响主流程
            if on_log:
                on_log(f"OCR 失败，已跳过文本特征：{media.name}（{e}）", "warn")
    sig.free_frames()
    sigcache.save(sig, media.size, media.mtime, text)
    return media, sig, text, False


def _metrics(m) -> tuple:
    """把一次比对结果压成可入库的原始指标（不含分类结论）。

    分类结论依赖用户滑块的阈值，存下来会在调阈值后变成过期结论，
    因此只存数值，查询时再按当前阈值调用 `classify()`。
    """
    return (m.score, m.shared_sec, m.run_sec, m.offset,
            m.q_range[0] if m.q_range else None,
            m.q_range[1] if m.q_range else None,
            m.t_range[0] if m.t_range else None,
            m.t_range[1] if m.t_range else None,
            m.q_dur, m.t_dur, m.matched, m.total, m.votes, m.peak_ratio,
            m.q_full_dur, m.t_full_dur,
            m.q_source_path or "", m.t_source_path or "",
            *(m.q_expansion or (0.0, 0.0)), *(m.t_expansion or (0.0, 0.0)),
            m.alignment_coverage, m.temporal_consistency, m.ambiguity,
            int(m.low_confidence),
            float(getattr(m, "aggregate_run_sec", 0.0) or 0.0),
             int(getattr(m, "low_information", False)),
             str(getattr(m, "geometry_state", "") or ""),
             float(getattr(m, "geometry_score", 0.0) or 0.0),
             int(getattr(m, "geometry_rejected", False)))


def _rebuild(metrics):
    """指标元组 -> SegmentMatch（None 表示这对没有缓存）。"""
    if metrics is None:
        return None
    from .video_segment import SegmentMatch
    (score, shared, run_sec, offset, q0, q1, t0, t1, qd, td,
     matched, total, votes, peak, qfull, tfull, qpath, tpath,
     qpre, qpost, tpre, tpost, coverage, temporal, ambiguity, low_confidence,
     *rest) = metrics
    aggregate_run = float(rest[0]) if rest and rest[0] is not None else 0.0
    low_information = bool(rest[1]) if len(rest) > 1 else False
    geometry_state = str(rest[2] or "") if len(rest) > 2 else ""
    geometry_score = float(rest[3] or 0.0) if len(rest) > 3 else 0.0
    geometry_rejected = bool(rest[4]) if len(rest) > 4 else False
    match = SegmentMatch(
        score=score or 0.0,
        shared_sec=shared or 0.0, run_sec=run_sec or 0.0, offset=offset,
        aggregate_run_sec=aggregate_run,
        q_range=(q0, q1) if q0 is not None else None,
        t_range=(t0, t1) if t0 is not None else None,
        q_dur=qd or 0.0, t_dur=td or 0.0, matched=matched or 0, total=total or 0,
        votes=votes or 0, peak_ratio=peak or 0.0,
        q_full_dur=qfull or 0.0, t_full_dur=tfull or 0.0,
        q_expansion=(qpre or 0.0, qpost or 0.0),
        t_expansion=(tpre or 0.0, tpost or 0.0),
        alignment_coverage=coverage or 0.0, temporal_consistency=temporal or 0.0,
        ambiguity=ambiguity or 0.0, low_confidence=bool(low_confidence),
        low_information=low_information, geometry_state=geometry_state,
        geometry_score=geometry_score, geometry_rejected=geometry_rejected,
        q_source_path=qpath or None, t_source_path=tpath or None)
    # 旧版 video_segment 没有几何字段时保持公开 _rebuild 兼容。
    for name, value in (("low_information", low_information),
                        ("geometry_state", geometry_state),
                        ("geometry_score", geometry_score),
                        ("geometry_rejected", geometry_rejected)):
        if not hasattr(match, name):
            setattr(match, name, value)
    return match


def _match_pass(sigs, threshold, should_stop, on_progress, log,
                 hwaccel=False, decode_threads=0):
    """并行比对，索引状态一次批量读取、每批写回。

    只复用精查后的阳性与阈值允许的负结论；精查失败不落缓存。调度保留逐行
    512 个 Future：本机实测跨行持续流水没有净收益，不为想象中的并行牺牲简单性。
    """
    n = len(sigs)
    pairs_total = n * (n - 1) // 2
    edges = {}
    if pairs_total == 0:
        return edges, 0, 0

    keys = [t[2] for t in sigs]
    workers = max(2, min(8, (os.cpu_count() or 4) // 2))
    use_index = indexdb.enabled()
    states = indexdb.load_states(keys) if use_index else {}
    partner_hash = [indexdb.partner_hash(k) for k in keys] if use_index else []
    hits = done = 0

    def refine_if_candidate(i, j, m):
        """粗筛先定位；只对候选共享区间做局部重解码复核。"""
        kind = _effective_match_kind(m, threshold)
        if not kind or not m.q_range or not m.t_range:
            return m
        media_a, sig_a = sigs[i][0], sigs[i][1]
        media_b, sig_b = sigs[j][0], sigs[j][1]
        duration_a = float(sig_a.duration or 0.0)
        duration_b = float(sig_b.duration or 0.0)
        if duration_a <= 0 or duration_b <= 0:
            log("局部精查跳过：缺少有效视频时长，保留粗筛候选。", "warn")
            m.refinement_failed = True
            return m
        qpath, tpath = getattr(m, "q_source_path", None), getattr(m, "t_source_path", None)
        if qpath and tpath:
            swap = qpath == media_b.path
        else:
            qfull = float(m.q_full_dur or m.q_dur or 0.0)
            swap = abs(qfull - duration_b) < abs(qfull - duration_a)
        if swap:
            path_q, dur_q, range_q = media_b.path, duration_b, m.q_range
            path_t, dur_t, range_t = media_a.path, duration_a, m.t_range
        else:
            path_q, dur_q, range_q = media_a.path, duration_a, m.q_range
            path_t, dur_t, range_t = media_b.path, duration_b, m.t_range
        kwargs = dict(threads=decode_threads, hwaccel=hwaccel)
        refined = refine_cached(path_q, dur_q, range_q,
                                path_t, dur_t, range_t, **kwargs)
        if refined is None:
            refined = refine_and_cache(path_q, dur_q, range_q,
                                       path_t, dur_t, range_t,
                                       should_stop=should_stop, **kwargs)
        state = getattr(refined, "geometry_state", "")
        if getattr(refined, "geometry_rejected", False) or state == "rejected":
            return refined
        if getattr(refined, "refinement_failed", False) or state == "unavailable":
            log(f"局部精查不可用：{media_a.name} ↔ {media_b.name}；"
                "保留原粗筛结果，不丢弃候选；本次配对不会写入完成缓存。", "warn")
            m.refinement_failed = True
            return m
        # 已完成精查：ok=False 且未标失败是有效负结论，也必须排除粗筛候选。
        refined.candidate_recommendation = _merge_advice(
            refined, path_q, path_t, dur_q, dur_t)
        refined_kind = _effective_match_kind(refined, threshold,
                                             advice=refined.candidate_recommendation)
        if refined_kind:
            log(f"局部精查确认：{media_a.name} ↔ {media_b.name}，"
                f"{refined.shared_sec:.1f}s / 偏移 {refined.offset or 0:.2f}s。", "info")
        else:
            log(f"局部精查未确认粗筛候选：{media_a.name} ↔ {media_b.name}；"
                "已按精查结果排除该候选。", "warn")
        return refined

    def _needs_refine(m):
        """与 refine_if_candidate 的入口条件一致：只有分类候选才值得精查。"""
        return bool(_effective_match_kind(m, threshold) and m.q_range and m.t_range)

    def consider(i, j, m):
        kind = _effective_match_kind(m, threshold)
        if kind in _DELETABLE_KINDS:
            if not (getattr(sigs[i][1], "complete", True)
                    and getattr(sigs[j][1], "complete", True)):
                kind = TAG_VIDEO_REVIEW
        if kind:
            edges[(i, j)] = (kind, m)
        return kind

    updates = defaultdict(list)
    positives = []
    buffered_hashes = 0

    def flush():
        nonlocal updates, buffered_hashes, positives
        if use_index and (updates or positives):
            indexdb.save_state(dict(updates), positives, threshold)
        updates = defaultdict(list)
        positives = []
        buffered_hashes = 0

    # 进度按「已跨过的里程碑」上报：done 是按行跳变的，用取模会让整段比对
    # 一次都不上报（129 万对里几乎不会恰好落在 4096 的整数倍上）。
    # 改为每跨过 1% 就发一次，并保证完成时一定发。
    progress_step = max(1, pairs_total // 100)
    last_reported = [0]

    def report():
        if not on_progress or pairs_total <= 400:
            return
        if done - last_reported[0] >= progress_step or done >= pairs_total:
            last_reported[0] = done
            on_progress(60 + int(35 * min(done, pairs_total) / pairs_total), 100)

    # 实测跨 i 持续流水在本机没有收益；保留逐行 512 个 Future 的简单调度，
    # 但索引状态批量读取、写回按批提交，避免每行三次 SQL 与逐行 commit。
    with ThreadPoolExecutor(max_workers=workers) as ex:
        for i in range(n):
            if should_stop and should_stop():
                log("视频比对被用户停止。", "warn")
                flush()
                return edges, done, hits
            checked, cached_matches, cached_threshold = states.get(
                keys[i], (set(), {}, 1.0))
            todo = []
            for j in range(i + 1, n):
                if (use_index and partner_hash[j] in checked
                        and cached_threshold <= threshold):
                    hits += 1
                    done += 1
                    m = _rebuild(cached_matches.get(keys[j]))
                    if m is not None:
                        try:
                            consider(i, j, m)
                        except Exception as e:
                            log(f"缓存结果处理异常，已跳过一对：{e}", "warn")
                    report()
                else:
                    todo.append(j)
            for start in range(0, len(todo), 512):
                if should_stop and should_stop():
                    log("视频比对被用户停止。", "warn")
                    flush()
                    return edges, done, hits
                batch = todo[start:start + 512]
                refine_out = {}

                def _match_chunk(sig_i, chunk_js):
                    out = []
                    for jj in chunk_js:
                        try:
                            out.append((jj, match_pair(sig_i, sigs[jj][1]), None))
                        except Exception as exc:
                            out.append((jj, None, exc))
                    return out

                # 批量分组提交（每 Future 64 对），把百万级单对 Future 调度与 GIL 争抢压低 64×
                chunk_size = 64
                futs = [
                    ex.submit(_match_chunk, sigs[i][1], batch[k:k + chunk_size])
                    for k in range(0, len(batch), chunk_size)
                ]
                coarse = []
                for fut in as_completed(futs):
                    for j, m_res, err in fut.result():
                        done += 1
                        if err is not None:
                            log(f"比对异常，已跳过一对：{err}", "warn")
                            report()
                        else:
                            coarse.append((j, m_res))
                refine_futs = {ex.submit(refine_if_candidate, i, j, m): (j, m)
                               for j, m in coarse if _needs_refine(m)}
                for fut in as_completed(refine_futs):
                    j, original = refine_futs[fut]
                    try:
                        refine_out[j] = (fut.result(), None)
                    except Exception as e:
                        refine_out[j] = (original, e)
                for j, m in coarse:
                    if j in refine_out:
                        m, err = refine_out[j]
                        if err is not None:
                            log(f"局部精查异常，已降级为人工核查：{sigs[i][0].name} ↔ "
                                f"{sigs[j][0].name}（{err}）", "warn")
                            m.refinement_failed = True
                    failed = getattr(m, "refinement_failed", False)
                    if use_index and not failed:
                        updates[keys[i]].append(partner_hash[j])
                        buffered_hashes += 1
                    kind = consider(i, j, m)
                    if use_index and not failed and kind:
                        positives.append((keys[i], keys[j], _metrics(m)))
                    if buffered_hashes >= 16384:
                        flush()
                    report()
    flush()
    return edges, done, hits

def group_videos(videos, ocr_engine: OCREngine, similarity_threshold: float,
                 should_stop=None, on_progress=None, on_log=None,
                 hwaccel: bool = False):
    """视频分组：MD5 完全重复 → 段级指纹 → OCR 回退。

    参数:
        videos               : 视频 MediaFile 列表（已计算 md5，可能为空串）。
        ocr_engine           : OCR 引擎实例（可为 None）。
        similarity_threshold : 「占比」阈值（0~1）。占比 = 共享时长 / 较短视频时长，
                               达到该值判为「同一内容」；低于它但共享时长够长则判为
                               「含相同片段」。默认 0.80。
        should_stop          : 停止回调。
        on_progress          : 回调 (done, total, media) 汇报进度（统一按 0~100 汇报）。
        on_log               : 日志回调。
        hwaccel              : 视频解码是否使用 VideoToolbox 硬件解码（默认关闭）。

    返回:
        (groups, similar_used, failed_videos) —— 分组列表、是否做了相似
        判定、指纹提取失败/无法比对的视频数（上层并入 failed_items）。
    """
    def log(msg, level="info"):
        if on_log:
            on_log(msg, level)

    def report(done, total, media=None):
        if on_progress:
            on_progress(done, total, media)

    groups = []

    # === 第一步：MD5 完全重复 ===
    buckets = defaultdict(list)
    for m in videos:
        if m.md5:
            buckets[m.md5].append(m)

    from .feedback import get_ignored_pairs, canonical_pair
    ignored_exact = get_ignored_pairs([m.path for m in videos])
    exact_paths = set()
    for md5, items in buckets.items():
        if len(items) < 2:
            continue
        items.sort(key=lambda x: x.path)
        parts = []
        for media in items:
            part = next((p for p in parts if all(
                canonical_pair(media.path, prior.path) not in ignored_exact for prior in p)), None)
            if part is None:
                parts.append([media])
            else:
                part.append(media)
        for part in parts:
            if len(part) < 2:
                continue
            for it in part:
                it.tag = TAG_VIDEO_EXACT
                exact_paths.add(it.path)
            groups.append(DuplicateGroup(kind=TAG_VIDEO_EXACT, files=part))
    log(f"视频完全重复分组：{len(groups)} 组。", "info")

    # === 第二步：段级指纹（核心）===
    remaining = [m for m in videos if m.path not in exact_paths]
    if len(remaining) < 2:
        return groups, False, 0

    ocr_on = ocr_engine is not None and ocr_engine.available
    log(f"开始为 {len(remaining)} 个视频生成段级指纹"
        f"（等间隔密采样{'，叠加 OCR 文本' if ocr_on else ''}）…", "info")

    total = len(remaining)
    workers = _ocr_workers()
    cpu_cnt = os.cpu_count() or 4
    # 按实际未命中缓存的新视频数动态分配线程：增量仅新增 1~2 个超大视频时
    # 把全部核心和分段并发给它，避免 14 核机器被锁死在 -threads 3。
    uncached_count = sum(1 for m in remaining
                         if not sigcache.has_cache(m.path, m.size, m.mtime))
    active_decode = max(1, min(workers, uncached_count or 1))
    decode_threads = max(2, cpu_cnt // active_decode)
    decode_chunks = (min(6, max(1, cpu_cnt // (active_decode * 2)))
                     if (not hwaccel and active_decode <= 2 and cpu_cnt >= 6) else 1)
    done = 0
    hits = 0
    failures = []
    pending = {}
    source = iter(remaining)
    exhausted = stopped = False
    with ThreadPoolExecutor(max_workers=workers) as ex:
        while pending or not exhausted:
            while not exhausted and len(pending) < workers * 2:
                try:
                    m = next(source)
                except StopIteration:
                    exhausted = True
                    break
                pending[ex.submit(_extract_one, m, ocr_engine, ocr_on, on_log,
                                  should_stop, hwaccel, decode_threads,
                                  decode_chunks)] = m
            if not pending:
                break
            finished, _ = wait(pending, return_when=FIRST_COMPLETED)
            for fut in finished:
                m = pending.pop(fut)
                if should_stop and should_stop():
                    log("视频指纹提取被用户停止。", "warn")
                    stopped = True
                    break
                try:
                    m, sig, text, cached = fut.result()
                except Exception as e:
                    failures.append(str(e))
                    log(f"指纹提取异常，已跳过：{e}", "warn")
                    continue
                m.extra["sig"] = sig
                m.extra["sig_points"] = sig.n
                m.extra["sig_step"] = round(sig.step, 2)
                if sig.crop:
                    m.extra["sig_crop"] = sig.crop_px or sig.crop
                m.ocr_text = text
                done += 1
                hits += 1 if cached else 0
                detail = (f"{sig.n} 点/每 {sig.step:.1f}s"
                          + (" 缓存命中" if cached else "")
                          + (f" 文本:{text[:20]}" if text else " 无字幕")
                          + ("" if sig.ok else f"（{sig.note or '采样点不足'}）"))
                log(f"指纹完成 [{done}/{total}]：{m.name} -> {detail}", "ocr")
                report(int(60 * done / max(1, total)), 100, m)
            if stopped:
                ex.shutdown(cancel_futures=True)
                break
    if hits:
        log(f"本次有 {hits}/{total} 个视频直接命中签名缓存，未重新解码。", "info")
    if failures and len(failures) == total:
        # 全军覆没通常意味着环境问题（依赖缺失/路径异常），不能静默成"没有重复"
        log(f"全部 {total} 个视频指纹提取失败，最后一条错误：{failures[-1]}", "error")

    if should_stop and should_stop():
        return groups, False, 0

    # 按签名键排序：让「第 i 个」的键恒为配对中较小者，索引状态只记 i 侧，
    # 于是每对只需读一次位图、写一次，而不是 n² 行落库。
    sigs = [(m, m.extra.get("sig"),
             sigcache.entry_key(m.path, m.size, m.mtime))
            for m in remaining
            if m.extra.get("sig") is not None and m.extra["sig"].ok]
    sigs.sort(key=lambda t: t[2])
    # 提取异常/无法解码/采样点不足的视频：不计入任何分组，计入失败数。
    failed_videos = len(remaining) - len(sigs)
    for m in remaining:
        m.extra.pop("sig", None)      # 比对结束后释放内存，仅保留统计值
    n = len(sigs)
    if n < 2:
        log("可用于比对的有效指纹不足 2 个（解码失败或视频过短）。", "warn")
        return groups, True, failed_videos

    # === 第三步：两两段级比对（并行 + 索引命中）===
    pairs_total = n * (n - 1) // 2
    log(f"开始两两比对：{n} 个视频，{pairs_total} 对。", "info")
    if pairs_total > 20000:
        log(f"比对规模较大（{pairs_total} 对），可先用「忽略小于」过滤短视频以提速。",
            "warn")
    edges, done_pairs, idx_hits = _match_pass(  # (i, j) -> (kind, match)
        sigs, similarity_threshold, should_stop, report, log,
        hwaccel=hwaccel, decode_threads=decode_threads)
    if done_pairs:
        ratio = idx_hits / max(1, done_pairs)
        log(f"比对完成：共 {done_pairs} 对，其中 {idx_hits} 对直接复用索引结果"
            f"（{ratio*100:.0f}%），实际新算 {done_pairs - idx_hits} 对。", "info")
    if should_stop and should_stop():
        return groups, True, failed_videos
    report(95, 100)

    # === 第四步：聚类（星型，避免单链接把无关视频串成一串）===
    order = sorted(range(n), key=lambda k: -sigs[k][0].size)  # 大文件优先当"原件"
    rank = {idx: pos for pos, idx in enumerate(order)}

    from .feedback import get_ignored_pairs
    scanned_paths = [sigs[k][0].path for k in range(n)]
    ignored_pairs = get_ignored_pairs(scanned_paths)
    # 规范化路径含 realpath（每对要 40+ 次 lstat）。原先在 O(n²) 内层里按对现算，
    # 2000 个视频就是 200 万次 × 40 syscall —— 这正是「CPU 不高但很慢」的来源。
    # 规范化结果只取决于文件自身，与配对无关：每个文件算一次，之后只做集合查找。
    canon = [canonical_path(sigs[k][0].path) for k in range(n)]

    def pair_ignored(i, j):
        if not ignored_pairs:
            return False          # 没有反馈记录时直接短路，跳过全部 realpath
        try:
            a, b = canon[i], canon[j]
            return ((a, b) if a < b else (b, a)) in ignored_pairs
        except (TypeError, ValueError, OSError):
            return False

    # 只遍历真正存在的边：edges 里通常只有几十条，远少于 n²。
    adj = defaultdict(list)
    for (ei, ej) in edges:
        adj[ei].append(ej)
        adj[ej].append(ei)
    for key in adj:
        adj[key].sort(key=lambda x: rank[x])   # 保持「按体积降序」的原语义

    def edge_of(i, j):
        if pair_ignored(i, j):
            return None
        return edges.get((i, j) if i < j else (j, i))

    assigned = set()

    def _match_range_map(i, j, m):
        if not m.q_range or not m.t_range:
            return {}
        qpath = getattr(m, "q_source_path", None)
        tpath = getattr(m, "t_source_path", None)
        if qpath and tpath:
            return {qpath: m.q_range, tpath: m.t_range}
        sig_i, sig_j = sigs[i][1], sigs[j][1]
        qfull = float(m.q_full_dur or m.q_dur or 0.0)
        if abs(qfull - float(sig_i.full_duration or sig_i.duration or 0.0)) <= abs(
                qfull - float(sig_j.full_duration or sig_j.duration or 0.0)):
            return {sigs[i][0].path: m.q_range, sigs[j][0].path: m.t_range}
        return {sigs[j][0].path: m.q_range, sigs[i][0].path: m.t_range}

    # 4.1 Separate high-confidence same-content, merge-advice and manual-review edges.
    same_count = 0
    for i in order:
        if i in assigned:
            continue
        members, best = [], None
        # 只遍历与该视频真有匹配边、且体积不更大（order 已按体积降序，rank 更小者
        # 是"更早当原件"的）邻居——原实现对每一对都查一次 edge_of，n=2000 时就是
        # 200 万次空转。
        for j in adj.get(i, ()):
            if j in assigned:
                continue
            e = edge_of(i, j)
            if e and e[0] in ("same", TAG_VIDEO_REVIEW, TAG_VIDEO_MERGE):
                # Avoid grouping unlike confidence/presentation tiers together.
                if members and e[0] != edge_of(i, members[0])[0]:
                    continue
                members.append(j)
                if best is None or e[1].shared_sec > best[1].shared_sec:
                    best = (j, e[1], (i, j) if (i, j) in edges else (j, i), e[0])
        if not members:
            continue
        # A user-rejected pair may otherwise reconnect through this star's hub.
        # Build a conflict-free clique conservatively; rejected pairs never co-appear.
        safe_members = []
        for candidate in members:
            if all(not pair_ignored(candidate, prior) for prior in [i] + safe_members):
                safe_members.append(candidate)
            else:
                log(f"已按用户反馈拆分忽略配对：{sigs[i][0].name} ↔ "
                    f"{sigs[candidate][0].name}。", "info")
        group_idx = [i] + safe_members
        if len(group_idx) < 2:
            continue
        # The previously strongest edge may have been removed by a feedback conflict;
        # choose presentation/ranges only from an edge still present inside the safe group.
        safe_best = []
        for member in safe_members:
            edge = edge_of(i, member)
            if edge and edge[0] == best[3]:
                key = (min(i, member), max(i, member))
                safe_best.append((member, edge[1], key))
        if safe_best:
            member, match_obj, key = max(safe_best, key=lambda item: item[1].shared_sec)
            best = (member, match_obj, key, best[3])
        else:
            continue
        kind = TAG_VIDEO_SAME if best[3] == "same" else best[3]
        for it in group_idx:
            sigs[it][0].tag = kind
        assigned.update(group_idx)
        best_ranges = (_match_range_map(best[2][0], best[2][1], best[1]) if best else {})
        advice = None
        confidence = 1.0
        if best:
            confidence = max(0.0, 1.0 - float(best[1].ambiguity or 0.0))
            # Pair-cache hits store numeric evidence, not localized advice; reconstruct
            # the non-destructive clip suggestion from explicit q/t source identities.
            if kind == TAG_VIDEO_MERGE and not getattr(best[1], "candidate_recommendation", None):
                qpath, tpath = best[1].q_source_path, best[1].t_source_path
                media_by_path = {s[0].path: (s[0], s[1]) for s in sigs}
                if qpath in media_by_path and tpath in media_by_path:
                    advice = _merge_advice(
                        best[1], qpath, tpath,
                        media_by_path[qpath][1].full_duration or media_by_path[qpath][1].duration,
                        media_by_path[tpath][1].full_duration or media_by_path[tpath][1].duration)
            display_kind = kind
            if kind == TAG_VIDEO_REVIEW:
                if getattr(best[1], "refinement_failed", False):
                    advice = ("局部精查未能完成，当前仅为粗筛候选；请人工核查，"
                              "不能据此删除或合并。")
                else:
                    advice = ("视觉指纹命中存在歧义（重复画面或时序推进不足）。"
                              "这是待复核候选，不能据此删除。")
            elif kind == TAG_VIDEO_MERGE:
                advice = (getattr(best[1], "candidate_recommendation", None) or advice or
                          "中段画面重复且扩展不同；建议人工比较后合并重剪，原文件保留。")
            else:
                advice = "视频整体内容匹配；删除前请目视确认，操作仍可从废纸篓恢复。"
            group_files = sorted((sigs[k][0] for k in group_idx),
                                 key=lambda x: (-x.size, x.path))
            groups.append(DuplicateGroup(
                kind=display_kind,
                files=group_files,
                detail=best[1].describe() if best else "",
                match_ranges=best_ranges,
                match_offset=best[1].offset if best else None,
                match_shared_sec=best[1].shared_sec if best else 0.0,
                advice=advice or "", confidence=confidence,
                warning="只按已比对的最佳文件对标注时间区间；组内其它成员也需逐一复核。"))
        same_count += 1
    log(f"同一内容视频分组：{same_count} 组。", "info")

    # 4.2 含相同片段 / 包含关系：按共享时长从长到短贪心配对。
    # 两类都是「二元关系」而非等价类（A 复用 B 的一段 / A 包含 B），不做星型
    # 聚类，每条边独立成组，避免把无关成员串进同一个大组。
    from .group_feedback import filter_segment_edges
    allowed_segment_edges = filter_segment_edges(
        edges, pair_ignored, kinds=("segment", TAG_VIDEO_CONTAINED))
    seg_edges = sorted(allowed_segment_edges.items(),
                       key=lambda kv: -kv[1][1].shared_sec)
    seg_count = 0
    for (i, j), (edge_kind, m) in seg_edges:
        if i in assigned or j in assigned:
            continue
        group_kind = edge_kind if edge_kind == TAG_VIDEO_CONTAINED else TAG_VIDEO_SEGMENT
        a, b = sigs[i][0], sigs[j][0]
        a.tag = b.tag = group_kind
        assigned.update((i, j))
        groups.append(DuplicateGroup(
            kind=group_kind,
            files=sorted((a, b), key=lambda x: (-x.size, x.path)),
            detail=m.describe(),
            match_ranges=_match_range_map(i, j, m),
            match_offset=m.offset,
            match_shared_sec=m.shared_sec))
        seg_count += 1
    log(f"含相同片段分组：{seg_count} 组。", "info")

    # 4.3 OCR 回退：画面不同但文字高度一致（换画面的同字幕重传等）
    ocr_count = 0
    left = [k for k in range(n) if k not in assigned and sigs[k][0].ocr_text]
    if ocr_on and 2 <= len(left) <= 300:
        used = set()
        for x in range(len(left)):
            i = left[x]
            if i in used:
                continue
            ti = sigs[i][0].ocr_text
            if len(ti) < OCR_MIN_CHARS:
                continue
            found = []
            for y in range(x + 1, len(left)):
                j = left[y]
                if j in used:
                    continue
                tj = sigs[j][0].ocr_text
                if len(tj) < OCR_MIN_CHARS:
                    continue
                if min(len(ti), len(tj)) / max(len(ti), len(tj)) < 0.5:
                    continue          # 长度悬殊，不可能高度一致
                if text_similarity(ti, tj) >= OCR_FALLBACK_SIM:
                    found.append(j)
            if found:
                group_idx = [i] + found
                used.update(group_idx)
                for it in group_idx:
                    sigs[it][0].tag = TAG_VIDEO_OCR
                groups.append(DuplicateGroup(
                    kind=TAG_VIDEO_OCR,
                    files=sorted((sigs[k][0] for k in group_idx),
                                 key=lambda x: (-x.size, x.path)),
                    detail="文字高度一致（画面不同）"))
                ocr_count += 1
    if ocr_count:
        log(f"文字相似视频分组：{ocr_count} 组。", "info")

    groups.sort(key=lambda g: (_KIND_ORDER.get(g.kind, 9), -g.wasted_bytes))
    return groups, True, failed_videos


@dataclass
class DedupResult:
    """整体去重结果汇总，供 UI 统计区展示。"""

    groups: list = field(default_factory=list)
    total_media: int = 0
    total_size: int = 0
    # ---- 结束原因（UI 状态机据此区分「完成 / 已取消 / 空目录」）----
    cancelled: bool = False
    scanned_count: int = 0
    failed_items: int = 0

    @property
    def redundant_copy_count(self) -> int:
        """真正冗余、可删的副本数量（每组保留一份后多出来的文件数）。

        与「可释放空间」口径一致，避免旧版「完全重复文件」把原件也算进去。
        """
        return sum(max(0, len(g.files) - 1) for g in self.groups if g.deletable)

    @property
    def exact_dup_count(self) -> int:
        """完全重复文件数量（图片精确 + 视频完全），保留旧语义供导出使用。"""
        cnt = 0
        for g in self.groups:
            if g.kind in (TAG_IMAGE_EXACT, TAG_VIDEO_EXACT):
                cnt += len(g.files)
        return cnt

    @property
    def similar_video_count(self) -> int:
        """相似视频文件数量（同一内容 + 含相同片段 + 文字相似）。"""
        return sum(len(g.files) for g in self.groups
                   if g.kind in (TAG_VIDEO_SAME, TAG_VIDEO_CONTAINED, TAG_VIDEO_SEGMENT,
                                 TAG_VIDEO_OCR, TAG_VIDEO_REVIEW, TAG_VIDEO_MERGE))

    @property
    def segment_group_count(self) -> int:
        return sum(1 for g in self.groups if g.kind == TAG_VIDEO_SEGMENT)

    @property
    def image_similar_count(self) -> int:
        """感知相似图片数量（不可删，仅提示复核）。"""
        return sum(len(g.files) for g in self.groups if g.kind == TAG_IMAGE_SIMILAR)

    @property
    def wasted_bytes(self) -> int:
        """可释放的磁盘空间（仅统计互为副本的分组）。"""
        return sum(g.wasted_bytes for g in self.groups)


def deduplicate(images, videos, ocr_engine, similarity_threshold,
                should_stop=None, on_video_progress=None, on_log=None,
                total_media=0, total_size=0, hwaccel=False, root=None):
    """执行完整去重流程，返回 DedupResult。

    顺带维护持久化索引（`indexdb`）：
      扫描前按「路径 + 大小 + mtime」比对上次索引，算出新增/变更/未变；
      扫描后写回文件行与本次汇总，供下一次增量扫描使用。
    """
    started = time.time()

    def log(msg, level="info"):
        if on_log:
            on_log(msg, level)

    # ---- 增量比对：本次与索引里的记录差在哪 ----
    all_media = list(images) + list(videos)
    known = indexdb.snapshot_paths() if indexdb.enabled() else {}
    scanned = [(m, sigcache.entry_key(m.path, m.size, m.mtime)) for m in all_media]
    added, changed, unchanged, stale = indexdb.diff(scanned, known)
    if known and (added or changed):
        log(f"索引比对：新增 {len(added)} 个、变更 {len(changed)} 个、"
            f"未变 {len(unchanged)} 个（未变的文件跳过解码与重复比对）。", "info")
    if stale:
        indexdb.forget_keys(stale)       # 文件被改过，旧比对结果作废

    from .feedback import get_ignored_pairs
    from .group_feedback import split_group_by_ignored_pairs
    all_feedback_paths = [m.path for m in all_media]
    ignored_all_media = get_ignored_pairs(all_feedback_paths)
    groups = []
    groups.extend(group_images_by_md5(images))

    video_groups, _, failed_videos = group_videos(
        videos, ocr_engine, similarity_threshold,
        should_stop=should_stop, on_progress=on_video_progress, on_log=on_log,
        hwaccel=hwaccel)
    groups.extend(video_groups)

    # 图片感知哈希层：全量图片聚类；只保留含「未命中 MD5 精确组的孤立
    # 图片」的分量（孤立图与精确副本的相似关系同样值得提示，纯 exact
    # 分量已有 image_exact 组不重复展示）。只提示不删除，解码失败计入
    # failed_items（HEIC 等不支持的格式）。
    exact_img_paths = {f.path for g in groups for f in g.files
                       if g.kind == TAG_IMAGE_EXACT}
    rest_images = [m for m in images if m.path not in exact_img_paths]
    failed_items = failed_videos
    if images:
        from .image_fingerprint import group_images_by_perceptual_hash
        log(f"开始为 {len(images)} 张图片计算感知哈希（缩放/重压缩/水印级相似）…", "info")
        img_groups, img_failed = group_images_by_perceptual_hash(
            images, on_log=on_log,
            anchor_paths={m.path for m in rest_images},
            ignored_pairs=ignored_all_media,
            should_stop=should_stop)
        groups.extend(img_groups)
        failed_items += img_failed

    # Pair feedback applies consistently across image-MD5, exact-video and video groups.
    # Split conflicting groups conservatively; do not let an unrelated common member
    # reconnect a pair the user explicitly rejected.
    from .feedback import canonical_pair
    filtered = []
    for group in groups:
        parts = split_group_by_ignored_pairs(group.files, ignored_all_media, canonical_pair)
        for members in parts:
            if len(members) < 2:
                continue
            filtered.append(DuplicateGroup(
                kind=group.kind, files=members, detail=group.detail,
                match_ranges={p: r for p, r in group.match_ranges.items()
                              if any(m.path == p for m in members)},
                match_offset=group.match_offset, match_shared_sec=group.match_shared_sec,
                advice=group.advice, confidence=group.confidence, warning=group.warning))
    groups = filtered

    result = DedupResult(groups=groups, total_media=total_media,
                          total_size=total_size, failed_items=failed_items)

    # ---- 写回索引 ----
    if indexdb.enabled() and not (should_stop and should_stop()):
        records = []
        for (m, key) in scanned:
            records.append((
                m.path, key, m.size, m.mtime, m.media_type, m.md5,
                (m.ocr_text or "")[:2000],
                m.extra.get("sig_points"), m.extra.get("sig_step")))
        indexdb.upsert_files(records)
        indexdb.record_run(root or "", started, total_media, len(videos),
                           len(groups), result.wasted_bytes,
                           len(added), len(changed), len(unchanged))
    return result


# ---------------- 保留策略（UI 层调用，纯函数，便于单测） ----------------

POLICY_QUALITY = "quality"
POLICY_OLDEST = "oldest"
POLICY_NEWEST = "newest"
POLICY_SHORTEST = "shortest"
POLICY_MANUAL = "manual"

RETAIN_POLICIES = (
    (POLICY_QUALITY, "质量优先（推荐）"),
    (POLICY_OLDEST, "保留最旧"),
    (POLICY_NEWEST, "保留最新"),
    (POLICY_SHORTEST, "保留路径最短"),
    (POLICY_MANUAL, "手动指定"),
)


def keep_strategy_index(files, policy=POLICY_QUALITY):
    """返回该组中「应保留」的文件下标；纯函数，不修改入参。

    quality 四步判定，命中即停（与 Phase 2 交互规格 §6.1 一致）：
      1. 体积差 >= 1% -> 体积最大者（码率/画质更高）
      2. 体积相同     -> mtime 最早者（通常是原件）
      3. mtime 相同   -> 路径最短者（层级浅，不在 copy/ 子目录）
      4. 仍相同       -> 路径字典序最小（确定性兜底，结果可复现）
    """
    if not files:
        return 0
    n = len(files)
    if n == 1:
        return 0
    if policy == POLICY_MANUAL:
        return 0
    if policy == POLICY_OLDEST:
        return min(range(n), key=lambda i: (files[i].mtime, files[i].path))
    if policy == POLICY_NEWEST:
        return max(range(n), key=lambda i: (files[i].mtime, -len(files[i].path)))
    if policy == POLICY_SHORTEST:
        return min(range(n), key=lambda i: (len(files[i].path), files[i].path))

    # quality（默认）
    sizes = [f.size for f in files]
    mx, mn = max(sizes), min(sizes)
    if mn > 0 and (mx - mn) / mx >= 0.01:
        return max(range(n), key=lambda i: (files[i].size, -len(files[i].path)))
    return min(range(n), key=lambda i: (
        files[i].mtime, len(files[i].path), files[i].path))


def keep_reason(files, index, policy=POLICY_QUALITY):
    """生成一句可解释的保留理由，供 tooltip / a11y description 使用。"""
    if not files or index >= len(files):
        return ""
    f = files[index]
    if policy == POLICY_OLDEST:
        return f"保留最旧：{f.mtime_str}"
    if policy == POLICY_NEWEST:
        return f"保留最新：{f.mtime_str}"
    if policy == POLICY_SHORTEST:
        return f"保留路径最短：{f.path}"
    if policy == POLICY_MANUAL:
        return "由用户手动指定保留"
    sizes = [x.size for x in files]
    if len(sizes) > 1 and min(sizes) > 0 and (max(sizes) - min(sizes)) / max(sizes) >= 0.01:
        return f"质量优先：{f.size_str}，组内体积最大"
    return f"质量优先：体积相同，取修改时间最早（{f.mtime_str}）"
