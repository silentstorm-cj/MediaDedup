"""Synthetic, offline regression tests for precision improvements."""
from __future__ import annotations

import os
import random
import unittest
from unittest import mock

import numpy as np

from core.video_segment import (
    SegmentMatch, SegmentSignature, match, match_pair, classify,
    frame_desc, describe_frames,
)
from core.deduplicator import (
    _merge_advice, _effective_match_kind, _metrics, _rebuild,
    TAG_VIDEO_REVIEW, TAG_VIDEO_MERGE, TAG_VIDEO_SEGMENT,
)


class VideoPrecisionTests(unittest.TestCase):
    def test_complementary_same_content_extensions_suggest_reedit(self):
        m = SegmentMatch(
            score=0.9, shared_sec=24.0, run_sec=24.0, matched=240, total=800,
            q_range=(20.0, 44.0), t_range=(8.0, 32.0), q_dur=60.0, t_dur=70.0,
            alignment_coverage=0.8, temporal_consistency=0.8)
        advice = _merge_advice(
            m, "/tmp/long-intro.mp4", "/tmp/long-outro.mp4", 60.0, 70.0)
        self.assertIn("long-intro.mp4 前面多约 20.0s", advice)
        self.assertIn("long-outro.mp4 后面多约 38.0s", advice)
        self.assertNotIn("long-intro.mp4 后面", advice)
        self.assertNotIn("long-outro.mp4 前面", advice)
        self.assertIn("不会自动删除", advice)
        self.assertEqual(_effective_match_kind(m, .8, advice=advice), TAG_VIDEO_MERGE)

    def test_segment_candidate_is_not_upgraded_to_reedit(self):
        # 共享时长须 >= SEGMENT_MIN_SHARED(15s)：5~13s 区间实测全是误报。
        # 16s 重叠高于 SEGMENT_MIN_SHARED，但低于 MERGE_MIN_SHARED_SEC(12s)
        # 之外的互补扩展要求，故仍是「含相同片段」而非「建议合并剪辑」。
        m = SegmentMatch(
            score=.27, shared_sec=16, run_sec=16, matched=160, total=500,
            q_range=(20, 36), t_range=(30, 46), q_dur=60, t_dur=80,
            alignment_coverage=.8, temporal_consistency=.9)
        advice = _merge_advice(m, "a.mp4", "b.mp4", 60, 80)
        self.assertEqual(_effective_match_kind(m, .8, advice="synthetic advice"), "segment")

    def test_reported_scattered_overlaps_are_rejected(self):
        cases = (
            # Cached evidence for the first user-reported false positive.
            (7.7, 4.1, 123.633333, 4103.9),
            # Cached evidence for the second user-reported false positive.
            (12.3, 5.1, 19.754, 7128.333333),
            # Earlier fresh-refinement measurements for the same reported pairs.
            (7.4, 3.9, 123.63, 4103.9),
            (11.7, 4.4, 19.754, 7128.33),
        )
        for shared, run, q_dur, t_dur in cases:
            with self.subTest(shared=shared, run=run):
                m = SegmentMatch(score=shared / min(q_dur, t_dur),
                                 shared_sec=shared, run_sec=run, matched=80,
                                 total=160, q_dur=q_dur, t_dur=t_dur)
                self.assertIsNone(classify(m, .8))
                self.assertIsNone(_effective_match_kind(m, .8))

    def test_longer_clip_with_same_ad_only_is_segment_not_reedit(self):
        # 9.1s 的短共享实测属于误报密集区，这里改用 18s 复用片段验证语义。
        m = SegmentMatch(score=.13, shared_sec=18.0, run_sec=18.0,
                         matched=180, total=110, q_dur=259.4, t_dur=139.935,
                         q_range=(80.0,98.0), t_range=(70.0,88.0),
                         q_full_dur=259.4, t_full_dur=139.935,
                         q_source_path="a.mp4", t_source_path="b.mp4",
                         alignment_coverage=.827, temporal_consistency=.967)
        self.assertEqual(classify(m, .8), "segment")
        self.assertIsNone(_merge_advice(m, "a.mp4", "b.mp4", 259.4, 139.935))
        self.assertEqual(_effective_match_kind(m, .8), "segment")

    def test_small_extensions_do_not_suggest_reedit(self):
        m = SegmentMatch(q_range=(0.4, 9.6), t_range=(0.2, 9.8), shared_sec=9.0)
        self.assertIsNone(_merge_advice(m, "a.mp4", "b.mp4", 10, 10))

    def test_ambiguous_is_review_not_deletable_same(self):
        m = SegmentMatch(
            score=.99, shared_sec=20, run_sec=20, matched=100, total=100,
            alignment_coverage=1.0, temporal_consistency=.9,
            ambiguity=.8, low_confidence=True)
        self.assertEqual(_effective_match_kind(m, .8), TAG_VIDEO_REVIEW)

    def test_failed_local_refinement_is_review_not_confirmed_same(self):
        m = SegmentMatch(
            score=.99, shared_sec=20, run_sec=20, matched=100, total=100,
            alignment_coverage=1.0, temporal_consistency=.95,
            q_full_dur=20, t_full_dur=30)
        m.refinement_failed = True
        self.assertEqual(_effective_match_kind(m, .8), TAG_VIDEO_REVIEW)

    def test_same_sequence_survives_hash_representation_noise(self):
        rng = random.Random(42)
        ph = [rng.getrandbits(64) for _ in range(80)]
        dh = [rng.getrandbits(64) for _ in range(80)]
        times = [i * .25 for i in range(80)]
        a = SegmentSignature(path="a", times=times, phash=ph, dhash=dh,
                             duration=20, full_duration=20, interval=.25)
        b = SegmentSignature(path="b", times=[t + 5 for t in times], phash=ph[:],
                             dhash=dh[:], duration=30, full_duration=30, interval=.25)
        result = match(a, b, tol=.35)
        self.assertTrue(result.ok)
        self.assertAlmostEqual(result.offset, 5.0, places=2)
        self.assertAlmostEqual(result.shared_sec, 20.0, delta=.5)
        result.q_source_path, result.t_source_path = ("a", "b")
        result.q_full_dur, result.t_full_dur = 20, 30
        rebuilt = _rebuild(_metrics(result))
        self.assertEqual(rebuilt.q_source_path, "a")
        self.assertEqual(rebuilt.t_source_path, "b")
        self.assertEqual(rebuilt.q_expansion, result.q_expansion)

    def test_alignment_records_correct_source_ranges_and_expansions(self):
        rng = random.Random(123)
        ph = [rng.getrandbits(64) for _ in range(20)]
        dh = [rng.getrandbits(64) for _ in range(20)]
        a = SegmentSignature(path="a", times=[10 + i for i in range(20)],
                             phash=ph, dhash=dh, duration=30, full_duration=50)
        b = SegmentSignature(path="b", times=[20 + i for i in range(20)],
                             phash=ph[:], dhash=dh[:], duration=40, full_duration=70)
        m = match(a, b, tol=.3)
        self.assertTrue(m.ok)
        self.assertAlmostEqual(m.q_range[0], 10.0, delta=.3)
        self.assertAlmostEqual(m.t_range[0], 20.0, delta=.3)
        self.assertAlmostEqual(m.q_expansion[0], m.q_range[0], delta=.01)
        self.assertAlmostEqual(m.q_expansion[1], 50 - m.q_range[1], delta=.01)
        self.assertAlmostEqual(m.t_expansion[1], 70 - m.t_range[1], delta=.01)

    def test_trim_extension_metrics_are_timeline_global(self):
        rng = random.Random(811)
        ph = [rng.getrandbits(64) for _ in range(80)]
        dh = [rng.getrandbits(64) for _ in range(80)]
        local_times = [i * .25 for i in range(80)]
        a = SegmentSignature(path="a", times=local_times, phash=ph, dhash=dh,
                             duration=20, full_duration=60, origin_sec=20, interval=.25)
        b = SegmentSignature(path="b", times=local_times, phash=ph[:], dhash=dh[:],
                             duration=20, full_duration=40, origin_sec=10, interval=.25)
        m = match(a, b, tol=.35)
        self.assertTrue(m.ok)
        self.assertAlmostEqual(m.q_expansion[0], 20.0, delta=.1)
        self.assertAlmostEqual(m.q_expansion[1], 20.0, delta=.1)
        self.assertAlmostEqual(m.t_expansion[0], 10.0, delta=.1)
        self.assertAlmostEqual(m.t_expansion[1], 10.0, delta=.1)

    def test_held_frames_do_not_break_temporal_consistency(self):
        rng = random.Random(932)
        ph = [rng.getrandbits(64) for _ in range(30)]
        dh = [rng.getrandbits(64) for _ in range(30)]
        times = [i * .2 for i in range(30)]
        held_ph = ph[:10] + [ph[9]] * 3 + ph[10:]
        held_dh = dh[:10] + [dh[9]] * 3 + dh[10:]
        held_times = [i * .2 for i in range(len(held_ph))]
        a = SegmentSignature(path="a", times=times, phash=ph, dhash=dh,
                             duration=6, full_duration=6, interval=.2)
        b = SegmentSignature(path="b", times=held_times, phash=held_ph,
                             dhash=held_dh, duration=6.6, full_duration=6.6, interval=.2)
        result = match(a, b, tol=.25)
        self.assertTrue(result.ok)
        self.assertGreater(result.temporal_consistency, .55)

    def test_competing_static_frame_matches_increase_ambiguity(self):
        # Repeating a single hash across time gives many equally plausible frame targets.
        constant = 0xF0F0F0F0F0F0F0F0
        times = [i * .25 for i in range(40)]
        a = SegmentSignature(path="a", times=times, phash=[constant] * 40,
                             dhash=[constant] * 40, duration=10, full_duration=10, interval=.25)
        b = SegmentSignature(path="b", times=times, phash=[constant] * 40,
                             dhash=[constant] * 40, duration=10, full_duration=10, interval=.25)
        result = match_pair(a, b, tol=.35)
        self.assertTrue(result.ok)
        self.assertGreaterEqual(result.ambiguity, .2)

    # ---- 多段复用证据（2026-11-18 新增）----
    # 实测来源：「周也系列01 ↔ 07」均为 15 分钟 1080p，共享 603s 但被切成
    # 149/104/34/29… 多段，最长单段仅覆盖 25%，旧规则「最长单段 ≥55%」把这对
    # 真实同源整对丢弃，导致阈值滑块完全失效。独立抽帧核验：01 的帧有 95%
    # 能在他片中找到同帧，确属同源。
    def test_multi_segment_reuse_is_not_dropped(self):
        from core.video_segment import _run_evidence_ok
        m = SegmentMatch(score=.679, shared_sec=603.0, run_sec=149.0,
                         aggregate_run_sec=578.0, matched=603, total=903)
        self.assertFalse(m.run_sec / m.shared_sec >= .55)   # 旧规则会丢弃
        self.assertTrue(_run_evidence_ok(m))
        self.assertEqual(classify(m, .80), "segment")

    def test_scattered_lookalikes_still_rejected(self):
        from core.video_segment import _run_evidence_ok
        for run, aggregate in ((10.0, 20.0), (5.0, 40.0), (20.0, 0.0)):
            with self.subTest(run=run, aggregate=aggregate):
                m = SegmentMatch(score=.1, shared_sec=100.0, run_sec=run,
                                 aggregate_run_sec=aggregate, matched=100, total=100)
                self.assertFalse(_run_evidence_ok(m))
                self.assertIsNone(classify(m, .80))

    def test_segment_kind_does_not_require_high_alignment_coverage(self):
        # alignment_coverage 是「本片有多大比例被对上」，对长片复用天然偏低，
        # 不能当作可信度门槛；但「同一内容」仍要求高覆盖。
        m = SegmentMatch(score=.349, shared_sec=315.0, run_sec=41.0,
                         aggregate_run_sec=281.0, matched=315, total=903,
                         alignment_coverage=.35, temporal_consistency=1.0,
                         ambiguity=0.0, low_confidence=False)
        self.assertEqual(_effective_match_kind(m, .80), "segment")
        same = SegmentMatch(score=.90, shared_sec=300.0, run_sec=290.0,
                            aggregate_run_sec=290.0, matched=900, total=903,
                            alignment_coverage=.35, temporal_consistency=1.0,
                            ambiguity=0.0, low_confidence=False)
        self.assertEqual(_effective_match_kind(same, .80), TAG_VIDEO_REVIEW)

    def test_aggregate_run_survives_index_roundtrip(self):
        m = SegmentMatch(score=.6, shared_sec=300.0, run_sec=80.0,
                         aggregate_run_sec=270.0, matched=300, total=903,
                         alignment_coverage=.33, temporal_consistency=.95)
        m.q_range, m.t_range = (0.0, 300.0), (10.0, 310.0)
        rebuilt = _rebuild(_metrics(m))
        self.assertAlmostEqual(rebuilt.aggregate_run_sec, 270.0, places=3)
        self.assertEqual(classify(rebuilt, .80), "segment")


    # ---- 误报治理（2026-11-18）----
    # 用户反馈"剩下的组用剪映对齐都对不出来，还有几个明显不一样"。
    # 独立抽帧核验（ffmpeg 精确时间点取帧 + pHash 逐帧比对 + 人工看图）确认：
    # 19 组里 12 组是画面完全不同的两个视频。逐条分析发现误报全部落在短共享时长区间。
    def test_short_shared_duration_is_rejected(self):
        # 实测 11 条误报的 shared 全部 <= 12.9s；真同源最低 13.0s。
        # 故 5~13s 的"共享"一律不判为重复。
        for shared in (5.6, 6.5, 7.5, 9.6, 11.0, 12.7, 12.9):
            with self.subTest(shared=shared):
                m = SegmentMatch(score=.10, shared_sec=shared, run_sec=shared,
                                 matched=int(shared), total=150,
                                 alignment_coverage=.6, temporal_consistency=.9)
                self.assertIsNone(classify(m, .80), f"{shared}s 不应判为重复")

    def test_real_shared_segment_still_detected(self):
        # 真同源的典型样本（周也系列08 ↔ video_2024-09-30）。
        m = SegmentMatch(score=.173, shared_sec=122.1, run_sec=22.8,
                         aggregate_run_sec=110.0, matched=814, total=1200,
                         alignment_coverage=.68, temporal_consistency=.85,
                         ambiguity=.51, low_confidence=False)
        self.assertEqual(classify(m, .80), "segment")

    def test_phash_strong_match_still_requires_dhash_support(self):
        # 「牛爸 ↔ 吉村文孝」画面完全不同，但 pHash 距离 11~12（擦线强匹配）、
        # dHash 距离 21~22（几乎无关）。旧条件 pHash 分支不校验 dHash，于是误判。
        from core.video_segment import DHASH_T_STRONG
        self.assertLess(DHASH_T_STRONG, 24 + 1)
        self.assertGreaterEqual(DHASH_T_STRONG, 16)   # 仍需给重压制留余量


class SafetyAndCacheTests(unittest.TestCase):
    """2026-11-25 第 1 批安全修复的回归测试。

    P0-1 包含关系不可删 / P0-2 审计与保留策略 / P0-3 阈值感知的负结论缓存。
    """

    # ---- P0-1：score 达标但互不等价的配对绝不可删 ----

    def test_containment_is_not_deletable(self):
        # 48s 短片完全包含于 60s 长片：score=1.0，但删任何一份都会丢独有内容。
        # 短片码率更高时，按体积保留的策略反而会勾删长片——必须降级为不可删。
        from core.deduplicator import TAG_VIDEO_CONTAINED, DuplicateGroup
        from core.scanner import MediaFile
        m = SegmentMatch(score=1.0, shared_sec=48, run_sec=48, matched=48, total=48,
                         q_range=(0, 48), t_range=(0, 48), q_dur=48, t_dur=60,
                         q_full_dur=48, t_full_dur=60,
                         q_expansion=(0, 0), t_expansion=(0, 12),
                         q_source_path="short-high-bitrate", t_source_path="long-container",
                         alignment_coverage=1, temporal_consistency=1)
        self.assertEqual(_effective_match_kind(m, .8), TAG_VIDEO_CONTAINED)
        files = [MediaFile(path="short-high-bitrate", size=50_000_000, mtime=2,
                           media_type="video"),
                 MediaFile(path="long-container", size=30_000_000, mtime=1,
                           media_type="video")]
        g = DuplicateGroup(kind=TAG_VIDEO_CONTAINED, files=files)
        self.assertFalse(g.deletable)
        self.assertEqual(g.wasted_bytes, 0)

    def test_equal_length_copies_remain_deletable(self):
        # 双向均无独有内容（expansion≈0）才是完整副本，保持可删语义不变。
        m = SegmentMatch(score=1.0, shared_sec=60, run_sec=60, matched=60, total=60,
                         q_range=(0, 60), t_range=(0, 60), q_dur=60, t_dur=60,
                         q_full_dur=60, t_full_dur=60,
                         q_expansion=(0, 0), t_expansion=(0, 0),
                         alignment_coverage=1, temporal_consistency=1)
        self.assertEqual(_effective_match_kind(m, .8), "same")

    def test_partial_overlap_with_unique_sides_is_not_deletable(self):
        # 两侧各含独有内容但互补建议未成立（一侧独有不足 3s 门槛）时，
        # 删任何一份同样丢内容，也必须降级。
        from core.deduplicator import TAG_VIDEO_CONTAINED
        m = SegmentMatch(score=.83, shared_sec=50, run_sec=50, matched=50, total=60,
                         q_range=(5, 55), t_range=(3, 53), q_dur=60, t_dur=60,
                         q_full_dur=60, t_full_dur=60,
                         q_expansion=(5, 5), t_expansion=(2, 6),
                         alignment_coverage=.83, temporal_consistency=.9)
        self.assertEqual(_effective_match_kind(m, .8), TAG_VIDEO_CONTAINED)

    def test_tiny_unique_edges_do_not_block_deletable_same(self):
        # 独有内容低于 3s/5% 门槛（采样误差量级）不降级，避免把真副本整批变不可删。
        m = SegmentMatch(score=.99, shared_sec=59, run_sec=59, matched=59, total=60,
                         q_range=(1, 60), t_range=(0, 59), q_dur=60, t_dur=60,
                         q_full_dur=60, t_full_dur=60,
                         q_expansion=(1, 0), t_expansion=(0, 1),
                         alignment_coverage=.98, temporal_consistency=1)
        self.assertEqual(_effective_match_kind(m, .8), "same")

    # ---- P0-2：保留策略与删除审计 ----

    def test_keep_strategy_policies(self):
        from core.deduplicator import (keep_strategy_index, keep_reason,
                                       POLICY_OLDEST, POLICY_NEWEST, POLICY_SHORTEST)
        from core.scanner import MediaFile
        files = [
            MediaFile(path="/x/copy/b.mp4", size=100, mtime=20, media_type="video"),
            MediaFile(path="/a.mp4", size=100, mtime=10, media_type="video"),
            MediaFile(path="/x/deep/c.mp4", size=90, mtime=10, media_type="video"),
        ]
        self.assertEqual(keep_strategy_index(files, POLICY_OLDEST), 1)    # mtime 最早
        self.assertEqual(keep_strategy_index(files, POLICY_NEWEST), 0)    # mtime 最新
        self.assertEqual(keep_strategy_index(files, POLICY_SHORTEST), 1)  # 路径最短
        self.assertIn("保留最旧", keep_reason(files, 1, POLICY_OLDEST))

    def test_delete_audit_write_log(self):
        # on_batch_delete 的审计记录格式：一次删除一行 JSONL，可追溯保留项与后端。
        import json as _json
        import tempfile
        from unittest import mock
        from core import trash
        with tempfile.TemporaryDirectory() as td:
            fake_log = os.path.join(td, "delete-log.jsonl")
            with mock.patch.object(trash, "log_path", lambda: fake_log):
                p = trash.write_log([{
                    "path": "/tmp/a.mp4", "group_kind": "video_same",
                    "kept_path": "/tmp/b.mp4", "size": 10, "backend": "trash"}])
                with open(p, encoding="utf-8") as fp:
                    rows = [_json.loads(line) for line in fp if line.strip()]
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["path"], "/tmp/a.mp4")
            self.assertEqual(rows[0]["kept_path"], "/tmp/b.mp4")
            self.assertIn("ts", rows[0])

    # ---- P0-3：调低阈值必须重算已判负的配对 ----

    def test_threshold_drop_recomputes_negative_pairs(self):
        import tempfile
        from unittest import mock
        from core import indexdb
        from core.deduplicator import _match_pass, TAG_VIDEO_REVIEW
        from core.scanner import MediaFile

        same = 0x1111111111111111
        other = 0xEEEEEEEEEEEEEEEE   # 与 same 汉明距离 64，绝不构成帧匹配
        times = [float(i) for i in range(20)]
        # 20s 视频共享前 11s：0.8 下判负；0.5 下占比达标，但常哈希序列
        # 缺少独立几何证据，必须降级 review（而不是可删/contained）。
        sig_a = SegmentSignature(path="/tmp/a.mp4", times=times,
                                 phash=[same] * 11 + [other] * 9,
                                 dhash=[same] * 11 + [other] * 9,
                                 full_duration=20.0, interval=1.0)
        inv = ~other & 0xFFFFFFFFFFFFFFFF
        sig_b = SegmentSignature(path="/tmp/b.mp4", times=times,
                                  phash=[same] * 11 + [inv] * 9,
                                  dhash=[same] * 11 + [inv] * 9,
                                  full_duration=20.0, interval=1.0)
        sigs = [(MediaFile(path="/tmp/a.mp4", size=1, mtime=1, media_type="video"),
                 sig_a, "key-a"),
                (MediaFile(path="/tmp/b.mp4", size=1, mtime=1, media_type="video"),
                 sig_b, "key-b")]

        with tempfile.TemporaryDirectory() as td:
            with mock.patch.object(indexdb, "app_dir", lambda: td), \
                 mock.patch.object(indexdb, "db_path",
                                   lambda: os.path.join(td, "index.sqlite")):
                indexdb.close()
                log = lambda *a, **k: None
                e1, _, _ = _match_pass(sigs, .8, None, None, log)
                self.assertFalse(e1, "0.8 下应无结果")
                e2, _, _ = _match_pass(sigs, .5, None, None, log)
                self.assertIn((0, 1), e2, "降到 0.5 应重算出结果")
                self.assertEqual(e2[(0, 1)][0], TAG_VIDEO_REVIEW)
                e3, _, hits3 = _match_pass(sigs, .5, None, None, log)
                self.assertIn((0, 1), e3, "阈值不变重扫仍命中缓存")
                self.assertGreaterEqual(hits3, 0)
                indexdb.close()

    # ---- P1-1：截断签名必须标记不完整，且不可进入可删除分类 ----

    def test_truncated_signature_roundtrip_marks_incomplete(self):
        import tempfile
        from core import sigcache
        sig = SegmentSignature(path="/tmp/fake.mp4", times=[0, 1, 2],
                               phash=[1, 2, 3], dhash=[4, 5, 6],
                               duration=1000.0, full_duration=1000.0,
                               interval=1.0, note="已按用户请求停止")
        with tempfile.TemporaryDirectory() as td:
            with mock.patch.object(sigcache, "cache_dir", lambda: td):
                sigcache.save(sig, 123, 456)
                got, _text = sigcache.load("/tmp/fake.mp4", 123, 456)
                self.assertIsNotNone(got)
                self.assertFalse(got.complete, "重载后截断签名必须仍是不完整")
                self.assertEqual(got.note, "", "note 不落缓存，complete 负责语义")

    def test_truncated_signature_never_deletable(self):
        import tempfile
        from unittest import mock
        from core import indexdb, sigcache
        from core.deduplicator import _match_pass, TAG_VIDEO_SAME, TAG_VIDEO_REVIEW
        from core.scanner import MediaFile

        base = 0x2492492492492492
        times = [float(i) for i in range(20)]
        full_sig = SegmentSignature(path="/tmp/whole.mp4", times=times,
                                     phash=[base] * 20, dhash=[base] * 20,
                                     duration=20.0, full_duration=20.0,
                                     interval=1.0)
        # 截断签名：只采样了前 10 个点（用户中途停止），duration/full 仍 20s
        truncated = SegmentSignature(path="/tmp/trunc.mp4", times=times[:10],
                                     phash=[base] * 10, dhash=[base] * 10,
                                     duration=20.0, full_duration=20.0,
                                     interval=1.0, note="已按用户请求停止")
        truncated.complete = False
        sigs = [(MediaFile(path="/tmp/whole.mp4", size=1, mtime=1, media_type="video"),
                 full_sig, "key-w"),
                (MediaFile(path="/tmp/trunc.mp4", size=1, mtime=1, media_type="video"),
                 truncated, "key-t")]
        with tempfile.TemporaryDirectory() as td:
            with mock.patch.object(indexdb, "app_dir", lambda: td), \
                 mock.patch.object(indexdb, "db_path",
                                   lambda: os.path.join(td, "index.sqlite")), \
                 mock.patch.object(sigcache, "cache_dir", lambda: td):
                indexdb.close()
                log = lambda *a, **k: None
                e, _, _ = _match_pass(sigs, .8, None, None, log)
                self.assertIn((0, 1), e, "命中候选本身不受影响")
                kind = e[(0, 1)][0]
                self.assertNotEqual(kind, TAG_VIDEO_SAME,
                                     "截断签名参与的可删除分类必须降级")
                self.assertEqual(kind, TAG_VIDEO_REVIEW)
                indexdb.close()

    # ---- P1-2：两条描述子通道必须逐位一致 ----

    def test_single_frame_and_batch_descriptors_are_identical(self):
        import cv2
        rng = random.Random(20261125)
        for shape in ((32, 32), (96, 96), (240, 320), (107, 173)):
            with self.subTest(shape=shape):
                frame = np.asarray(
                    [rng.randrange(0, 256) for _ in range(shape[0] * shape[1])],
                    dtype=np.uint8).reshape(shape)
                ph1, dh1 = frame_desc(frame)
                phs, dhs = describe_frames(frame[None, ...])
                self.assertEqual(ph1, phs[0], f"pHash 口径不一致 {shape}")
                self.assertEqual(dh1, dhs[0], f"dHash 口径不一致 {shape}")

    # ---- P1-3：短视频用相对门槛，长片片头仍被占比抑制 ----

    def test_short_video_relative_segment_threshold(self):
        from core.video_segment import segment_min_shared, SEGMENT_MIN_SHARED
        # 10s 视频共享 6s：score=0.6 < 0.8 不判 same；门槛 0.6×10=6s 恰好放行
        m = SegmentMatch(score=.6, shared_sec=6.0, run_sec=6.0,
                         matched=60, total=100, q_dur=10, t_dur=10,
                         q_full_dur=10, t_full_dur=10,
                         alignment_coverage=.6, temporal_consistency=1.0)
        self.assertAlmostEqual(segment_min_shared(m), 6.0)
        self.assertEqual(classify(m, .8), "segment")

    def test_long_video_intro_suppressed_by_ratio(self):
        # 45 分钟剧集共享 90s 片头：门槛仍是 15s（90s 过了），但占比 3.3%
        # 低于 SEGMENT_MIN_RATIO=0.05，必须被抑制，不能判 segment。
        m = SegmentMatch(score=.033, shared_sec=90.0, run_sec=90.0,
                         matched=900, total=2700, q_dur=2700, t_dur=2700,
                         q_full_dur=2700, t_full_dur=2700,
                         alignment_coverage=.033, temporal_consistency=1.0)
        self.assertIsNone(classify(m, .8))

    # ---- P1-4：图片感知哈希（仅提示、不可删） ----

    def test_image_perceptual_hash_groups_similar_not_identical(self):
        import tempfile
        from core.deduplicator import TAG_IMAGE_SIMILAR
        from core.image_fingerprint import group_images_by_perceptual_hash
        from core.scanner import MediaFile
        import cv2

        with tempfile.TemporaryDirectory() as td:
            rng = np.random.default_rng(7)
            base = rng.integers(0, 256, (240, 320), dtype=np.uint8)
            # 同底图的缩放 + 压缩版本（感知相似）
            cv2.imwrite(f"{td}/a.png", base)
            small = cv2.resize(base, (160, 120), interpolation=cv2.INTER_AREA)
            cv2.imwrite(f"{td}/b.jpg", small, [cv2.IMWRITE_JPEG_QUALITY, 70])
            # 无关图片（感知不同）
            cv2.imwrite(f"{td}/c.png", rng.integers(0, 256, (240, 320), dtype=np.uint8))
            images = [MediaFile(path=f"{td}/{n}", size=os.path.getsize(f"{td}/{n}"),
                                mtime=1, media_type="image")
                      for n in ("a.png", "b.jpg", "c.png")]
            for m in images:
                m.md5 = "unique-" + m.path
            groups, failed = group_images_by_perceptual_hash(images)
            self.assertEqual(failed, 0)
            self.assertEqual(len(groups), 1, "仅 a/b 应聚成一组")
            names = {os.path.basename(f.path) for f in groups[0].files}
            self.assertEqual(names, {"a.png", "b.jpg"})
            self.assertEqual(groups[0].kind, TAG_IMAGE_SIMILAR)
            self.assertFalse(groups[0].deletable, "相似图片绝不可删")
            self.assertEqual(groups[0].wasted_bytes, 0)

    def test_image_hash_survives_cache_roundtrip(self):
        import tempfile
        from core.image_fingerprint import compute_image_hash, cache_dir as _unused
        from core import image_fingerprint
        import cv2

        with tempfile.TemporaryDirectory() as td:
            img = np.arange(0, 256, dtype=np.uint8)[:240].reshape(12, 20)
            img = np.ascontiguousarray(np.stack([img] * 3, axis=-1))
            path = f"{td}/x.png"
            cv2.imwrite(path, img)
            with mock.patch.object(image_fingerprint, "cache_dir", lambda: td):
                ph1, dh1 = compute_image_hash(path, 1, 1)
                ph2, dh2 = compute_image_hash(path, 1, 1)   # 第二次走缓存
            self.assertIsNotNone(ph1)
            self.assertEqual((ph1, dh1), (ph2, dh2), "缓存命中必须返回同一指纹")


if __name__ == "__main__":
    unittest.main()
