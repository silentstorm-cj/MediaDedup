"""候选视频片段的局部精查。

该模块只在粗筛已给出候选时间区间后调用；不改变全量指纹提取和粗筛索引。
精查时直接从源文件重解码短区间，以更密采样计算 pHash/dHash，并沿用
video_segment 的时间偏移投票与对齐实现，再结合「单应变换前景局部残差 /
分块相关性（NCC）+ 跨时刻反证 + 可选音频包络相关性」做独立核验。
结果不应直接授权删除，仍需 UI 复核。
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
import subprocess

try:
    import numpy as np
except Exception:  # pragma: no cover
    np = None

from . import videopipe
from .video_segment import (
    OFFSET_TOL,
    SegmentMatch,
    SegmentSignature,
    describe_frames,
    detect_crop,
    match as match_direction,
)

# 8：独立几何核验升级为「单应前景分块残差 + NCC + 跨时刻反证 + 音频包络加权」，
#    并收紧多数帧通过门槛；旧 refine-v7 结果作废。
REFINE_VERSION = 8
DEFAULT_INTERVAL = 0.1
MAX_REFINE_INTERVAL = 4.0
DEFAULT_MARGIN = 2.0
MAX_RANGE_SEC = 180.0
MAX_POINTS = 1200

# 视觉强通过 vs 边界区的分界（由真实误判集 24 对 + 真重复集 + 合成回归集校准）：
# 强通过无需音频即可放行（兼容静音/换 BGM 真副本）；边界区才叠加跨时刻反证与音频包络裁决。
_STRONG_VISUAL_MAD = 6.5
_STRONG_VISUAL_P90 = 15.0
_STRONG_VISUAL_P20_NCC = 0.78
_STATIC_SELF_MOTION_MIN = 3.0
_AUDIO_CONFIRM_CORR = 0.70
_AUDIO_RESCUE_CORR = 0.82
_AUDIO_REJECT_CORR = 0.45


def _safe_range(rng, duration: float, margin: float) -> tuple[float, float] | None:
    if not rng or len(rng) != 2 or duration <= 0:
        return None
    start, end = sorted((float(rng[0]), float(rng[1])))
    start = max(0.0, start - max(0.0, margin))
    end = min(duration, end + max(0.0, margin))
    if end <= start:
        return None
    if end - start > MAX_RANGE_SEC:
        center = (start + end) / 2.0
        start = max(0.0, center - MAX_RANGE_SEC / 2.0)
        end = min(duration, start + MAX_RANGE_SEC)
    return start, end


def _cache_key(path: str, size: int, mtime: float, rng: tuple[float, float],
               interval: float, crop: tuple | None) -> str:
    raw = json.dumps({
        "version": REFINE_VERSION,
        "path": os.path.abspath(path),
        "size": int(size),
        "mtime_ns": int(mtime * 1e9),
        "range": [round(rng[0], 3), round(rng[1], 3)],
        "interval": round(interval, 4),
        "crop": list(crop) if crop else None,
    }, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8", "surrogateescape")).hexdigest()[:32]


def _cache_dir() -> str:
    from . import indexdb
    return os.path.join(indexdb.app_dir(), f"refine-v{REFINE_VERSION}")


def _load_cache(key: str, path: str):
    if np is None:
        return None
    f = os.path.join(_cache_dir(), key + ".npz")
    if not os.path.isfile(f):
        return None
    try:
        with np.load(f, allow_pickle=False) as z:
            return SegmentSignature(
                path=path,
                times=z["times"].astype(np.float64).tolist(),
                phash=[int(x) for x in z["phash"]],
                dhash=[int(x) for x in z["dhash"]],
                duration=float(z["duration"]),
                full_duration=float(z["full_duration"]),
                origin_sec=float(z["origin_sec"]),
                interval=float(z["interval"]), engine="refine-cache")
    except Exception:
        try:
            os.remove(f)
        except OSError:
            pass
        return None


def _save_cache(key: str, sig: SegmentSignature) -> None:
    if np is None or not sig.ok:
        return
    d = _cache_dir()
    tmp = os.path.join(d, f"{key}.{os.getpid()}.tmp.npz")
    target = os.path.join(d, key + ".npz")
    try:
        os.makedirs(d, exist_ok=True)
        np.savez_compressed(
            tmp, times=np.asarray(sig.times, dtype=np.float64),
            phash=np.asarray(sig.phash, dtype=np.uint64),
            dhash=np.asarray(sig.dhash, dtype=np.uint64),
            duration=np.asarray(sig.duration, dtype=np.float64),
            full_duration=np.asarray(sig.full_duration, dtype=np.float64),
            origin_sec=np.asarray(sig.origin_sec, dtype=np.float64),
            interval=np.asarray(sig.interval, dtype=np.float64))
        os.replace(tmp, target)
    except Exception:
        try:
            os.remove(tmp)
        except OSError:
            pass


def _decode_window_chunks(exe, path, start, span, fps_out, sample_size,
                          max_points, hwaccel, threads, should_stop,
                          fast_decode=True):
    cmd = [exe, "-nostdin", "-hide_banner", "-v", "error"]
    if hwaccel and videopipe.toolbox_supported():
        cmd += ["-hwaccel", "videotoolbox"]
    elif fast_decode:
        # 0.1s 局部精查只跳去块环路滤波、不跳过 B 帧，避免短窗口精准时间戳漂移。
        cmd += ["-skip_loop_filter", "all"]
    if threads:
        cmd += ["-threads", str(int(threads))]
    cmd += ["-ss", f"{start:.3f}", "-i", path, "-t", f"{span:.3f}",
            "-an", "-sn", "-dn", "-vf",
            f"fps={fps_out:.6f},scale={sample_size}:{sample_size}:flags=area,format=gray",
            "-frames:v", str(max_points + 2), "-f", "rawvideo", "-pix_fmt", "gray", "-"]
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                            bufsize=sample_size * sample_size * 8)
    frame_bytes = sample_size * sample_size
    chunks = []
    cancelled = False
    try:
        while len(chunks) < max_points + 2:
            if should_stop is not None and len(chunks) % 32 == 0 and should_stop():
                cancelled = True
                break
            buf = proc.stdout.read(frame_bytes)
            if not buf or len(buf) != frame_bytes:
                break
            chunks.append(buf)
    finally:
        try:
            proc.stdout.close()
        except Exception:
            pass
        try:
            if cancelled or len(chunks) >= max_points + 2:
                proc.kill()
            proc.wait(timeout=10)
        except Exception:
            pass
    return chunks, cancelled


def extract_window(path: str, window: tuple[float, float], *,
                   duration: float, interval: float = DEFAULT_INTERVAL,
                   margin: float = DEFAULT_MARGIN, max_points: int = MAX_POINTS,
                   crop: tuple | None = None, should_stop=None,
                   hwaccel: bool = False, threads: int = 0,
                   use_cache: bool = True) -> SegmentSignature:
    """只对源视频的候选时间窗做密集抽帧，返回局部时间坐标系的签名。

    ffmpeg 解码失败时显式返回 note，不静默声称精查通过。缓存按源文件元信息、
    时间窗、采样间隔、裁剪框和精查版本隔离；快取命中不会重新解码。
    """
    sig = SegmentSignature(path=path, duration=max(0.0, duration),
                           full_duration=max(0.0, duration), interval=max(0.01, float(interval)))
    if np is None:
        sig.note = "缺少 numpy，无法执行精查"
        return sig
    try:
        st = os.stat(path)
    except OSError as exc:
        sig.note = f"源文件不可访问：{exc}"
        return sig
    rng = _safe_range(window, duration, margin)
    if rng is None:
        sig.note = "候选时间区间无效"
        return sig
    start, end = rng
    sig.origin_sec = start
    step = max(0.05, float(interval))
    step = max(step, (end - start) / max(1, int(max_points)))
    step = min(MAX_REFINE_INTERVAL, step)
    count = min(int((end - start) / step) + 1, max_points + 2)
    local_duration = min(end - start, max(0.0, (count - 1) * step))
    sig.interval = step
    sig.duration = local_duration
    sig.times = []
    key = _cache_key(path, st.st_size, st.st_mtime, rng, step, crop)
    if use_cache:
        cached = _load_cache(key, path)
        if cached is not None:
            return cached

    exe = videopipe.ffmpeg_path()
    if not exe:
        sig.note = "ffmpeg 不可用；精查未执行，粗筛结果保持不变"
        return sig
    sample_size = videopipe.SAMPLE_SIZE
    fps_out = 1.0 / step
    try:
        chunks, cancelled = _decode_window_chunks(
            exe, path, start, end - start, fps_out, sample_size, max_points,
            hwaccel, threads, should_stop, fast_decode=True)
        # 少数非常规编码流在跳过非参考帧时可能输出为空：自动回退一次常规软解
        if not chunks and not cancelled and not hwaccel:
            chunks, cancelled = _decode_window_chunks(
                exe, path, start, end - start, fps_out, sample_size, max_points,
                hwaccel, threads, should_stop, fast_decode=False)
        if cancelled:
            sig.note = "精查已取消"
        if not chunks:
            sig.note = sig.note or "候选区间没有可解码采样帧"
            return sig
        frames = np.frombuffer(b"".join(chunks), dtype=np.uint8).reshape(-1, sample_size, sample_size)
        sig.crop = crop or detect_crop(frames[::max(1, len(frames) // 12)][:12])
        sig.phash, sig.dhash = describe_frames(frames, sig.crop)
        sig.times = [round(i * step, 3) for i in range(len(sig.phash))]
        sig.engine = "ffmpeg-refine"
        sig.duration = min(end - start, max(0.0, (len(sig.times) - 1) * step))
        if sig.ok and use_cache:
            _save_cache(key, sig)
        if not sig.ok:
            sig.note = "精查有效采样点不足"
        return sig
    except Exception as exc:
        sig.note = f"局部解码失败：{exc}"
        return sig


def _extract_audio_envelope(path: str, start: float, span: float):
    """提取对齐区间的单声道 4kHz 对数 RMS 能量包络（50ms 步长）；无音轨/静音返回 None。"""
    exe = videopipe.ffmpeg_path()
    if not exe or np is None or span < 3.0:
        return None
    cmd = [exe, "-nostdin", "-hide_banner", "-v", "error",
           "-ss", f"{max(0.0, float(start)):.3f}", "-i", path,
           "-t", f"{float(span):.3f}",
           "-vn", "-sn", "-dn", "-ac", "1", "-ar", "4000", "-f", "s16le", "-"]
    try:
        r = subprocess.run(cmd, capture_output=True, timeout=15)
    except Exception:
        return None
    if r.returncode != 0 or not r.stdout or len(r.stdout) < 4000:
        return None
    pcm = np.frombuffer(r.stdout, dtype=np.int16).astype(np.float32)
    nblk = len(pcm) // 200  # 50ms/帧
    if nblk < 20:
        return None
    rms = np.sqrt(np.mean(pcm[:nblk * 200].reshape(nblk, 200) ** 2, axis=1))
    env = np.log1p(rms)
    if float(env.std()) < 1e-3:
        return None
    return env


def _audio_envelope_similarity(path_q: str, range_q: tuple[float, float],
                               path_t: str, range_t: tuple[float, float],
                               *, max_span: float = 30.0) -> float | None:
    """计算两段对齐视频窗口的音频能量包络最大互相关（允许 ±2s 同步抖动）。

    仅在视觉处于边界/静态机位嫌疑时用作辅助判据：
    - 返回 None 表示任一视频无音轨、静音或时长不足，上层不得据此否决。
    """
    if np is None:
        return None
    dur_q = max(0.0, float(range_q[1]) - float(range_q[0]))
    dur_t = max(0.0, float(range_t[1]) - float(range_t[0]))
    shared = min(dur_q, dur_t)
    if shared < 3.0:
        return None
    span = min(shared, float(max_span))
    # 居中取样，避开起止裁切误差
    q0 = float(range_q[0]) + max(0.0, (dur_q - span) / 2.0)
    t0 = float(range_t[0]) + max(0.0, (dur_t - span) / 2.0)
    with ThreadPoolExecutor(max_workers=2) as ex:
        fq = ex.submit(_extract_audio_envelope, path_q, q0, span)
        ft = ex.submit(_extract_audio_envelope, path_t, t0, span)
        eq, et = fq.result(), ft.result()
    if eq is None or et is None:
        return None
    length = min(len(eq), len(et))
    if length < 20:
        return None
    eq, et = eq[:length], et[:length]
    sq, st = float(eq.std()), float(et.std())
    if sq < 1e-4 or st < 1e-4:
        return None
    eq_n = (eq - float(eq.mean())) / sq
    et_n = (et - float(et.mean())) / st
    max_lag = min(40, length // 4)  # ±2.0s
    best = -1.0
    for lag in range(-max_lag, max_lag + 1):
        if lag >= 0:
            x, y = eq_n[lag:], et_n[:length - lag]
        else:
            x, y = eq_n[:length + lag], et_n[-lag:]
        if x.size >= 20:
            corr = float(np.mean(x * y))
            if corr > best:
                best = corr
    return round(best, 4)


def _self_motion(feat_first, feat_last) -> float:
    """估算单段视频首尾采样帧之间的自身画面变化幅度。"""
    if feat_first is None or feat_last is None:
        return 0.0
    a, b = feat_first.raw_gray, feat_last.raw_gray
    if a.shape != b.shape:
        import cv2
        b = cv2.resize(b, (a.shape[1], a.shape[0]), interpolation=cv2.INTER_AREA)
    return float(np.mean(np.abs(a.astype(np.float32) - b.astype(np.float32))))


def _geometry_check(path_q, range_q, path_t, range_t, *, hwaccel=False,
                    should_stop=None, offset: float | None = None):
    """对候选的多个对应时刻做独立局部特征 + 前景残差 + 跨时刻反证 + 音频加权核验。

    返回 ``(state, score, note)``。
    - ``passed``：多数对齐帧在单应变换后局部前景残差与分块相关性达标（边界区结合
      跨时刻反证与音频包络相关性确认）；
    - ``rejected``：明确冲突（主色相不同 / 前景明显不同 / 边界同房间且音频无关）；
    - ``unavailable``：取帧不足、特征不足或静音同房间边界，保守降级为人工复核。
    """
    from .image_fingerprint import extract_image_features, verify_image_features

    duration = min(float(range_q[1] - range_q[0]), float(range_t[1] - range_t[0]))
    if duration <= 0:
        return "unavailable", 0.0, "候选区间无效"
    count = 5 if duration >= 2.0 else 3

    def sample_times(rng):
        # 末尾恰是 EOF 时 ffmpeg 会少一帧，留出半个采样步长。
        gap = max(0.02, float(rng[1] - rng[0]) / max(1, count) * 0.1)
        return np.linspace(float(rng[0]) + gap, float(rng[1]) - gap, count)

    # 优先用精查求出的时间偏移 offset 计算严格对应的时间点 (t_q, t_q + offset)，
    # 避免两侧匹配窗宽略有差异时采样点整体错位。
    aligned_done = False
    if offset is not None:
        q_lo = max(float(range_q[0]), float(range_t[0]) - float(offset))
        q_hi = min(float(range_q[1]), float(range_t[1]) - float(offset))
        if q_hi - q_lo >= max(0.3, duration * 0.4):
            times_q = sample_times((q_lo, q_hi))
            times_t = times_q + float(offset)
            aligned_done = True
    if not aligned_done:
        times_q = sample_times(range_q)
        times_t = sample_times(range_t)
        shared_duration = min(float(range_q[1] - range_q[0]), float(range_t[1] - range_t[0]))
        if shared_duration > 1.0:
            shift_q = (shared_duration - (float(range_q[1]) - float(range_q[0]))) / 2.0
            shift_t = (shared_duration - (float(range_t[1]) - float(range_t[0]))) / 2.0
            times_q = sample_times((float(range_q[0]) + shift_q,
                                    float(range_q[0]) + shift_q + shared_duration))
            times_t = sample_times((float(range_t[0]) + shift_t,
                                    float(range_t[0]) + shift_t + shared_duration))

    frames_q = videopipe.grab_frames_bgr(path_q, times_q.tolist(), width=640,
                                         hwaccel=hwaccel)
    frames_t = videopipe.grab_frames_bgr(path_t, times_t.tolist(), width=640,
                                         hwaccel=hwaccel)
    if len(frames_q) != count or len(frames_t) != count:
        retry_q = videopipe.grab_frames_bgr(path_q, times_q.tolist(), width=1280,
                                            hwaccel=hwaccel)
        retry_t = videopipe.grab_frames_bgr(path_t, times_t.tolist(), width=1280,
                                            hwaccel=hwaccel)
        if len(retry_q) == count and len(retry_t) == count:
            frames_q, frames_t = retry_q, retry_t
        else:
            return "unavailable", 0.0, "精查取帧不足"

    feats_q = [extract_image_features(f) for f in frames_q]
    feats_t = [extract_image_features(f) for f in frames_t]

    states, passed_scores, hue_distances = [], [], []
    passed_mads, passed_p90s, passed_p20s = [], [], []
    all_mads, all_inliers, all_scores = [], [], []
    for fa, fb in zip(feats_q, feats_t):
        if should_stop is not None and should_stop():
            return "unavailable", 0.0, "精查已取消"
        state, score, _detail, metrics = verify_image_features(
            fa, fb, mode="video", return_metrics=True)
        states.append(state)
        if metrics.get("hue_dist", 0.0) > 0:
            hue_distances.append(float(metrics["hue_dist"]))
        if "mad" in metrics:
            all_mads.append(float(metrics["mad"]))
        if "inliers" in metrics:
            all_inliers.append(int(metrics["inliers"]))
            all_scores.append(float(score))
        if state == "passed":
            passed_scores.append(score)
            if "mad" in metrics:
                passed_mads.append(float(metrics["mad"]))
            if "p90" in metrics:
                passed_p90s.append(float(metrics["p90"]))
            if metrics.get("p20_ncc") is not None:
                passed_p20s.append(float(metrics["p20_ncc"]))

    majority = max(1, (count + 1) // 2)
    # 同构主体/背景但主色不同：颜色是必要的独立否决项。
    if (len(hue_distances) >= majority
            and sum(d >= 0.65 for d in hue_distances) >= majority):
        return "rejected", 0.0, "对齐画面主色相持续不一致"

    passed = states.count("passed")
    rejected = states.count("rejected")
    unavailable = states.count("unavailable")

    # 1) 明确多数帧通过视觉单应 + 前景残差核验
    if passed >= majority and passed > rejected:
        med_mad = float(np.median(passed_mads)) if passed_mads else 0.0
        med_p90 = float(np.median(passed_p90s)) if passed_p90s else 0.0
        med_p20 = float(np.median(passed_p20s)) if passed_p20s else 1.0
        avg_score = round(sum(passed_scores) / len(passed_scores), 4)

        strong_visual = (med_mad <= _STRONG_VISUAL_MAD
                         and med_p90 <= _STRONG_VISUAL_P90
                         and med_p20 >= _STRONG_VISUAL_P20_NCC)
        if strong_visual:
            return "passed", avg_score, ""

        # 边界视觉区（如固定机位同房间或重压缩）：做跨时刻反证 + 音频包络裁决
        static_bg_suspect = False
        if count >= 3:
            motion = max(_self_motion(feats_q[0], feats_q[-1]),
                         _self_motion(feats_t[0], feats_t[-1]))
            if motion >= _STATIC_SELF_MOTION_MIN:
                cross_mads = []
                for ca, cb in ((feats_q[0], feats_t[-1]), (feats_q[-1], feats_t[0])):
                    _cst, _csc, _cd, cm = verify_image_features(
                        ca, cb, mode="video", return_metrics=True)
                    if "mad" in cm:
                        cross_mads.append(float(cm["mad"]))
                if cross_mads and min(cross_mads) <= max(med_mad, 1.0) * 1.25:
                    static_bg_suspect = True

        audio_sim = _audio_envelope_similarity(path_q, range_q, path_t, range_t)
        if audio_sim is not None:
            if audio_sim >= _AUDIO_CONFIRM_CORR:
                return "passed", avg_score, ""
            if audio_sim < _AUDIO_REJECT_CORR and (static_bg_suspect or med_p20 < 0.70):
                return "rejected", 0.0, (
                    f"边界画面疑似同场景静态背景且音频不相关（aud={audio_sim:.2f}）")
        if static_bg_suspect:
            return "unavailable", 0.0, "对齐与错位画面差异接近（疑似固定机位同场景），需人工复核"
        return "passed", avg_score, ""

    # 2) 未达视觉多数通过，但存在稳定 SIFT 几何结构且残差处于轻度超限区：
    #    若音频高度一致且非同房间静态背景，可挽救重压/强滤镜/大水印真副本；
    #    绝不挽救无共同几何结构（纯共 BGM）或同房间低音频相关性误报。
    if (passed >= 1 and len(all_inliers) >= majority
            and float(np.median(all_inliers)) >= 10
            and float(np.median(all_scores)) >= 0.55
            and all_mads and float(np.median(all_mads)) <= 15.0):
        audio_sim = _audio_envelope_similarity(path_q, range_q, path_t, range_t)
        if audio_sim is not None and audio_sim >= _AUDIO_RESCUE_CORR:
            return "passed", round(float(np.median(all_scores)), 4), ""

    if rejected >= majority and rejected > max(passed, unavailable):
        return "rejected", 0.0, "对应画面缺少稳定前景内容一致性"
    if rejected >= 2 and passed == 0:
        return "rejected", 0.0, "对应画面缺少稳定前景内容一致性"
    return "unavailable", 0.0, "局部特征不足，需人工复核"


def refine_candidate(path_a: str, duration_a: float, coarse_range_a: tuple[float, float],
                     path_b: str, duration_b: float, coarse_range_b: tuple[float, float],
                     *, interval: float = DEFAULT_INTERVAL,
                     margin: float = DEFAULT_MARGIN, tolerance: float = OFFSET_TOL,
                     crop_a: tuple | None = None, crop_b: tuple | None = None,
                     should_stop=None, hwaccel: bool = False,
                     threads: int = 0, use_cache: bool = True) -> SegmentMatch:
    """对粗筛命中的两段视频各自加密采样并重新验证，返回精查指标。

    两侧窗口应来自粗筛匹配的 q_range/t_range；不会扫描时间窗之外的内容。
    如任一精查失败，返回带 note 的零命中结果，调用方应保留原粗筛候选供复核，
    不得把它静默降为“确认重复”。
    """
    a = extract_window(path_a, coarse_range_a, duration=duration_a,
                       interval=interval, margin=margin, crop=crop_a,
                       should_stop=should_stop, hwaccel=hwaccel,
                       threads=threads, use_cache=use_cache)
    b = extract_window(path_b, coarse_range_b, duration=duration_b,
                       interval=interval, margin=margin, crop=crop_b,
                       should_stop=should_stop, hwaccel=hwaccel,
                       threads=threads, use_cache=use_cache)
    if not a.ok or not b.ok:
        result = SegmentMatch(q_dur=a.duration, t_dur=b.duration)
        result.note = a.note or b.note or "局部精查失败"
        result.refinement_failed = True
        return result
    tol = max(float(tolerance), interval * 2.5, 1.0)
    m_ab = match_direction(a, b, tol=tol)
    m_ba = match_direction(b, a, tol=tol)
    result = m_ab if (m_ab.shared_sec, m_ab.score) >= (m_ba.shared_sec, m_ba.score) else m_ba
    actual_a = _safe_range(coarse_range_a, duration_a, margin)
    actual_b = _safe_range(coarse_range_b, duration_b, margin)
    if result is m_ab:
        range_q, range_t = result.q_range, result.t_range
        q0, t0 = actual_a[0], actual_b[0]
    else:
        range_q, range_t = result.q_range, result.t_range
        q0, t0 = actual_b[0], actual_a[0]
    raw_q = tuple(x + q0 for x in range_q) if range_q else None
    raw_t = tuple(x + t0 for x in range_t) if range_t else None
    q_duration = duration_a if result is m_ab else duration_b
    t_duration = duration_b if result is m_ab else duration_a

    def _clamp_range(rng, full_duration):
        if not rng or full_duration <= 0:
            return None
        start = max(0.0, min(float(full_duration), float(rng[0])))
        end = max(start, min(float(full_duration), float(rng[1])))
        return round(start, 2), round(end, 2)

    result.q_range = _clamp_range(raw_q, q_duration)
    result.t_range = _clamp_range(raw_t, t_duration)
    if (not result.q_range or not result.t_range
            or result.q_range[1] <= result.q_range[0]
            or result.t_range[1] <= result.t_range[0]):
        result.shared_sec = 0.0
        result.matched = 0
        result.low_confidence = True
        result.note = "精查匹配区间越过源视频边界，已降级为需复核"
        result.refinement_failed = True
        return result
    if result.offset is not None:
        result.offset = round(result.offset + t0 - q0, 2)
    full_q = duration_a if result is m_ab else duration_b
    full_t = duration_b if result is m_ab else duration_a
    result.score = min(1.0, round(result.shared_sec / max(1e-6, min(full_q, full_t)), 4))
    result.q_dur = full_q
    result.t_dur = full_t
    result.q_full_dur = full_q
    result.t_full_dur = full_t
    result.q_source_path = path_a if result is m_ab else path_b
    result.t_source_path = path_b if result is m_ab else path_a
    if result.q_range:
        result.q_expansion = (round(max(0.0, result.q_range[0]), 2),
                              round(max(0.0, full_q - result.q_range[1]), 2))
    if result.t_range:
        result.t_expansion = (round(max(0.0, result.t_range[0]), 2),
                              round(max(0.0, full_t - result.t_range[1]), 2))
    if not result.ok:
        result.note = "精查窗口内未找到足够的连续画面匹配"
        return result
    state, geometry_score, geometry_note = _geometry_check(
        result.q_source_path, result.q_range, result.t_source_path, result.t_range,
        hwaccel=hwaccel, should_stop=should_stop, offset=result.offset)
    result.geometry_state = state
    result.geometry_score = geometry_score
    if state == "passed":
        # 裁切/位移会让哈希连续段碎裂，但独立几何+前景已通过；聚合证据按
        # 实际对齐覆盖度重建，避免把真实裁切副本误杀在 run 门槛上。
        coverage = float(result.alignment_coverage or 0.0)
        if coverage >= 0.55:
            result.aggregate_run_sec = max(result.aggregate_run_sec,
                                           result.shared_sec * min(1.0, coverage + 0.1))
        result.low_information = False
        result.low_confidence = False
        result.ambiguity = min(result.ambiguity, 0.2)
    elif state == "rejected":
        result.shared_sec = 0.0
        result.matched = 0
        result.low_confidence = True
        result.note = geometry_note
        result.refinement_failed = False
        result.geometry_rejected = True
    else:
        result.low_confidence = True
        result.ambiguity = max(result.ambiguity, 0.42)
        result.note = geometry_note
    return result


def refine_cached(path_a: str, duration_a: float, range_a: tuple[float, float],
                  path_b: str, duration_b: float, range_b: tuple[float, float], **kwargs):
    """版本化缓存的候选精查结果；None 表示缓存未命中或失效。"""
    try:
        sa, sb = os.stat(path_a), os.stat(path_b)
    except OSError:
        return None
    params = {
        "version": REFINE_VERSION,
        "a": [os.path.abspath(path_a), sa.st_size, sa.st_mtime_ns],
        "b": [os.path.abspath(path_b), sb.st_size, sb.st_mtime_ns],
        "duration_a": round(float(duration_a), 3),
        "duration_b": round(float(duration_b), 3),
        "range_a": [round(float(x), 3) for x in range_a],
        "range_b": [round(float(x), 3) for x in range_b],
        "interval": float(kwargs.get("interval", DEFAULT_INTERVAL)),
        "margin": float(kwargs.get("margin", DEFAULT_MARGIN)),
        "tolerance": float(kwargs.get("tolerance", OFFSET_TOL)),
    }
    key = hashlib.sha256(json.dumps(params, sort_keys=True).encode()).hexdigest()[:32]
    cache_file = os.path.join(_cache_dir(), "pairs", key + ".json")
    try:
        with open(cache_file, "r", encoding="utf-8") as f:
            data = json.load(f)
        result = SegmentMatch(**data)
        result.refined = True
        result.candidate_recommendation = None
        return result
    except (OSError, ValueError, TypeError):
        return None


def refine_and_cache(path_a: str, duration_a: float, range_a: tuple[float, float],
                     path_b: str, duration_b: float, range_b: tuple[float, float], **kwargs):
    """运行精查并将指标原子写入专用缓存目录。"""
    result = refine_candidate(path_a, duration_a, range_a, path_b, duration_b,
                              range_b, **kwargs)
    if getattr(result, "refinement_failed", False):
        return result
    try:
        sa, sb = os.stat(path_a), os.stat(path_b)
        params = {
            "version": REFINE_VERSION,
            "a": [os.path.abspath(path_a), sa.st_size, sa.st_mtime_ns],
            "b": [os.path.abspath(path_b), sb.st_size, sb.st_mtime_ns],
            "duration_a": round(float(duration_a), 3),
            "duration_b": round(float(duration_b), 3),
            "range_a": [round(float(x), 3) for x in range_a],
            "range_b": [round(float(x), 3) for x in range_b],
            "interval": float(kwargs.get("interval", DEFAULT_INTERVAL)),
            "margin": float(kwargs.get("margin", DEFAULT_MARGIN)),
            "tolerance": float(kwargs.get("tolerance", OFFSET_TOL)),
        }
        key = hashlib.sha256(json.dumps(params, sort_keys=True).encode()).hexdigest()[:32]
        d = os.path.join(_cache_dir(), "pairs")
        os.makedirs(d, exist_ok=True)
        target = os.path.join(d, key + ".json")
        tmp = target + f".{os.getpid()}.tmp"
        data = {name: getattr(result, name) for name in (
            "score", "shared_sec", "run_sec", "aggregate_run_sec", "offset", "matched",
            "total", "peak_ratio", "votes", "q_range", "t_range", "q_dur", "t_dur",
            "q_full_dur", "t_full_dur", "q_source_path", "t_source_path",
            "q_expansion", "t_expansion", "alignment_coverage",
            "temporal_consistency", "ambiguity", "low_confidence",
            "low_information", "geometry_state", "geometry_score",
            "geometry_rejected")}
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, separators=(",", ":"))
        os.replace(tmp, target)
    except Exception:
        pass
    result.refined = True
    return result
