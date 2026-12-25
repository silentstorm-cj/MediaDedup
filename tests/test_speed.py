"""Minimal speed/safety regressions; no network or real user data."""
import os
import sqlite3
import tempfile
import threading
import time
import unittest
from unittest import mock

from core import deduplicator, hasher, indexdb
from core.scanner import MediaFile
from core.video_segment import SegmentMatch, SegmentSignature


class SpeedSafetyTests(unittest.TestCase):
    def test_failed_quick_hash_keeps_video_for_visual_stage(self):
        videos = [MediaFile("/tmp/a.mp4", 10, 1, "video"),
                  MediaFile("/tmp/b.mp4", 10, 1, "video")]
        progress = []
        with mock.patch.object(hasher, "quick_signature", side_effect=[None, "sig"]), \
             mock.patch.object(hasher, "compute_md5") as full:
            result = hasher.two_level_video_md5(videos, on_progress=lambda *a: progress.append(a))
        self.assertEqual(result, videos)
        self.assertEqual(len(progress), 2)
        full.assert_not_called()

    def test_bounded_hash_queue_cancels_without_draining(self):
        visited = []
        files = [MediaFile(f"/tmp/{i}.jpg", 1, 1, "image") for i in range(4)]
        with mock.patch.object(hasher, "compute_md5", side_effect=lambda p, **k: visited.append(p) or "x"):
            result = hasher.compute_md5_for_files(
                files, workers=1, should_stop=lambda: True)
        self.assertIs(result, files)
        self.assertEqual(len(visited), 1, "取消后至多执行一个已提交任务")

    def test_bounded_hash_queue_really_bounds_inflight_work(self):
        lock = threading.Lock()
        active = peak = 0
        def slow(path, **kwargs):
            nonlocal active, peak
            with lock:
                active += 1
                peak = max(peak, active)
            time.sleep(.01)
            with lock:
                active -= 1
            return "x"
        files = [MediaFile(f"/tmp/{i}.jpg", 1, 1, "image") for i in range(8)]
        with mock.patch.object(hasher, "compute_md5", side_effect=slow):
            hasher.compute_md5_for_files(files, workers=2)
        self.assertLessEqual(peak, 2)
        self.assertTrue(all(m.md5 == "x" for m in files))

    def test_missing_duration_is_review_not_deletable(self):
        m = SegmentMatch(score=1, shared_sec=60, run_sec=60, matched=60, total=60,
                         q_range=(0, 60), t_range=(0, 60), q_dur=60, t_dur=60,
                         alignment_coverage=1, temporal_consistency=1)
        self.assertEqual(deduplicator._effective_match_kind(m, .8), deduplicator.TAG_VIDEO_REVIEW)

    def test_low_information_requires_passed_geometry(self):
        m = SegmentMatch(score=1, shared_sec=60, run_sec=60, matched=60, total=60,
                         q_range=(0, 60), t_range=(0, 60), q_dur=60, t_dur=60,
                         q_full_dur=60, t_full_dur=60, q_expansion=(0, 0),
                         t_expansion=(0, 0), alignment_coverage=1, temporal_consistency=1,
                         low_confidence=False, ambiguity=0, low_information=True)
        self.assertEqual(deduplicator._effective_match_kind(m, .8), deduplicator.TAG_VIDEO_REVIEW)
        m.geometry_state = "passed"
        self.assertEqual(deduplicator._effective_match_kind(m, .8), "same")

    def test_geometry_metrics_survive_cache_roundtrip(self):
        m = SegmentMatch(score=1, shared_sec=60, run_sec=60, matched=60, total=60,
                         q_range=(0, 60), t_range=(0, 60), q_full_dur=60, t_full_dur=60,
                         low_information=True, geometry_state="passed", geometry_score=.75)
        rebuilt = deduplicator._rebuild(deduplicator._metrics(m))
        self.assertTrue(rebuilt.low_information)
        self.assertEqual(rebuilt.geometry_state, "passed")
        self.assertAlmostEqual(rebuilt.geometry_score, .75)

    def test_same_version_missing_column_is_repaired(self):
        """版本号没变但建表语句后补了字段：旧库会缺列，save_state 静默失败。"""
        with tempfile.TemporaryDirectory() as td:
            db = os.path.join(td, "index.sqlite")
            c = sqlite3.connect(db)
            # 按「当前版本号」建库，但 pairs 故意只给两列，模拟后补字段前的结构。
            c.executescript(
                "CREATE TABLE meta(k TEXT PRIMARY KEY,v TEXT);"
                "INSERT INTO meta VALUES('version','" + str(indexdb.DB_VERSION) + "');"
                "CREATE TABLE files(path TEXT PRIMARY KEY,key TEXT,size INTEGER,mtime REAL,"
                " kind TEXT,md5 TEXT,ocr_text TEXT,points INTEGER,step REAL,"
                " first_seen REAL,last_seen REAL);"
                "INSERT INTO files(path,key) VALUES('/tmp/a.mp4','key-a');"
                "CREATE TABLE checked(key TEXT PRIMARY KEY,partners BLOB,min_threshold REAL);"
                "CREATE TABLE pairs(a TEXT,b TEXT);")
            c.commit()
            c.close()
            indexdb.close()
            try:
                with mock.patch.object(indexdb, "app_dir", lambda: td), \
                     mock.patch.object(indexdb, "db_path", lambda: db):
                    c = indexdb.connect()
                    self.assertIsNotNone(c)
                    have = {r[1] for r in c.execute("PRAGMA table_info(pairs)")}
                    self.assertTrue(set(indexdb.METRIC_COLS) <= have,
                                    "缺列必须触发重建，否则精查结论写不进缓存")
                    self.assertEqual(c.execute("SELECT path FROM files").fetchone()[0],
                                     "/tmp/a.mp4")
                    # 读写必须真的可用，而不只是列齐全。
                    indexdb.save_state({"k1": [1, 2, 3]}, [], 0.5)
                    got, _m, thr = indexdb.load_state("k1")
                    self.assertEqual(len(got), 3)
                    self.assertAlmostEqual(thr, 0.5)
            finally:
                indexdb.close()

    def test_index_migration_drops_only_derived_pair_cache(self):
        with tempfile.TemporaryDirectory() as td:
            db = os.path.join(td, "index.sqlite")
            c = sqlite3.connect(db)
            c.executescript("""
                CREATE TABLE meta(k TEXT PRIMARY KEY,v TEXT);
                INSERT INTO meta VALUES('version','11');
                CREATE TABLE files(path TEXT PRIMARY KEY,key TEXT,size INTEGER,mtime REAL,
                kind TEXT,md5 TEXT,ocr_text TEXT,points INTEGER,step REAL,first_seen REAL,last_seen REAL);
                INSERT INTO files(path,key) VALUES('/tmp/a.mp4','key-a');
                CREATE TABLE checked(key TEXT PRIMARY KEY,partners BLOB,min_threshold REAL);
                INSERT INTO checked VALUES('key-a',X'00',0.8);
                CREATE TABLE pairs(a TEXT,b TEXT);
                INSERT INTO pairs VALUES('key-a','key-b');
            """)
            c.commit()
            c.close()
            with open(os.path.join(td, "feedback.sqlite"), "wb") as f:
                f.write(b"feedback-sentinel")
            indexdb.close()
            try:
                with mock.patch.object(indexdb, "app_dir", lambda: td), \
                     mock.patch.object(indexdb, "db_path", lambda: db):
                    c = indexdb.connect()
                    self.assertIsNotNone(c)
                    self.assertEqual(c.execute("SELECT COUNT(*) FROM pairs").fetchone()[0], 0)
                    self.assertEqual(c.execute("SELECT COUNT(*) FROM checked").fetchone()[0], 0)
                    self.assertEqual(c.execute("SELECT path FROM files").fetchone()[0], "/tmp/a.mp4")
                    self.assertIn("geometry_score", {r[1] for r in c.execute("PRAGMA table_info(pairs)")})
            finally:
                indexdb.close()
            with open(os.path.join(td, "feedback.sqlite"), "rb") as f:
                self.assertEqual(f.read(), b"feedback-sentinel")

    def test_bulk_index_load_matches_single_load(self):
        with tempfile.TemporaryDirectory() as td:
            db = os.path.join(td, "index.sqlite")
            indexdb.close()
            try:
                with mock.patch.object(indexdb, "app_dir", lambda: td), \
                     mock.patch.object(indexdb, "db_path", lambda: db):
                    m = SegmentMatch(score=1, shared_sec=60, run_sec=60, matched=60,
                                     q_range=(0, 60), t_range=(0, 60),
                                     low_information=True, geometry_state="passed", geometry_score=.8)
                    metrics = deduplicator._metrics(m)
                    indexdb.save_state({"a": [indexdb.partner_hash("b")]}, [("a", "b", metrics)], .8)
                    bulk = indexdb.load_states(["a", "b", "missing"])
                    single = indexdb.load_state("a")
                    self.assertEqual(bulk["a"][0], single[0])
                    self.assertEqual(bulk["a"][1], single[1])
                    self.assertEqual(bulk["b"][1]["a"], metrics)
                    self.assertEqual(bulk["missing"], (set(), {}, 1.0))
            finally:
                indexdb.close()

    def test_unclassified_pair_never_becomes_deletable_from_coarse_cache(self):
        other = 0xEEEEEEEEEEEEEEEE
        same = 0x1111111111111111
        times = [float(i) for i in range(20)]
        a = SegmentSignature(path="/tmp/a.mp4", times=times,
                            phash=[same] * 11 + [other] * 9,
                            dhash=[same] * 11 + [other] * 9,
                            duration=20, full_duration=20)
        b = SegmentSignature(path="/tmp/b.mp4", times=times,
                            phash=[same] * 11 + [~other & ((1 << 64) - 1)] * 9,
                            dhash=[same] * 11 + [~other & ((1 << 64) - 1)] * 9,
                            duration=20, full_duration=20)
        sigs = [(MediaFile(a.path, 1, 1, "video"), a, "key-a"),
                (MediaFile(b.path, 1, 1, "video"), b, "key-b")]
        calls = []
        def refine(*args, **kwargs):
            calls.append(1)
            m = SegmentMatch(score=.55, shared_sec=11, run_sec=11, matched=11, total=20,
                             q_range=(0, 11), t_range=(0, 11), q_dur=20, t_dur=20,
                             q_full_dur=20, t_full_dur=20, q_expansion=(0, 9),
                             t_expansion=(0, 9), alignment_coverage=.55,
                             temporal_consistency=1, geometry_state="passed")
            return m
        coarse = SegmentMatch(score=.55, shared_sec=11, run_sec=11, matched=11, total=20,
                              q_range=(0, 11), t_range=(0, 11), q_dur=20, t_dur=20,
                              q_full_dur=20, t_full_dur=20, q_expansion=(0, 9),
                              t_expansion=(0, 9), alignment_coverage=.55,
                              temporal_consistency=1, ambiguity=.1)
        with mock.patch.object(indexdb, "enabled", return_value=True), \
             mock.patch.object(indexdb, "load_states", return_value={}), \
             mock.patch.object(indexdb, "save_state") as save, \
             mock.patch.object(deduplicator, "match_pair", return_value=coarse), \
             mock.patch.object(deduplicator, "refine_cached", side_effect=refine):
            high, _, _ = deduplicator._match_pass(sigs, .8, None, None, lambda *a, **k: None)
            self.assertFalse(high)
            self.assertFalse(save.call_args.args[1], "未分类粗筛不得进入 pairs 缓存")
            self.assertEqual(len(calls), 0, "高阈值未分类时不应精查")
            low, _, hits = deduplicator._match_pass(sigs, .5, None, None, lambda *a, **k: None)
        self.assertEqual(low[(0, 1)][0], deduplicator.TAG_VIDEO_CONTAINED)
        self.assertEqual(len(calls), 1, "降阈值后必须重新精查")
        self.assertEqual(hits, 0)

    def test_geometry_rejection_never_falls_back_to_coarse_match(self):
        times = [float(i) for i in range(20)]
        a = SegmentSignature("/tmp/a.mp4", times, [1] * 20, [1] * 20,
                            duration=20, full_duration=20)
        b = SegmentSignature("/tmp/b.mp4", times, [1] * 20, [1] * 20,
                            duration=20, full_duration=20)
        sigs = [(MediaFile(a.path, 1, 1, "video"), a, "key-a"),
                (MediaFile(b.path, 1, 1, "video"), b, "key-b")]
        coarse = SegmentMatch(score=1, shared_sec=20, run_sec=20, matched=20, total=20,
                              q_range=(0, 20), t_range=(0, 20), q_dur=20, t_dur=20,
                              q_full_dur=20, t_full_dur=20, q_expansion=(0, 0),
                              t_expansion=(0, 0), alignment_coverage=1,
                              temporal_consistency=1, geometry_state="passed")
        rejected = SegmentMatch(geometry_state="rejected", geometry_rejected=True)
        with mock.patch.object(indexdb, "enabled", return_value=True), \
             mock.patch.object(indexdb, "load_states", return_value={}), \
             mock.patch.object(indexdb, "save_state"), \
             mock.patch.object(deduplicator, "match_pair", return_value=coarse), \
             mock.patch.object(deduplicator, "refine_cached", return_value=rejected), \
             mock.patch.object(deduplicator, "refine_and_cache") as fallback:
            edges, done, hits = deduplicator._match_pass(sigs, .8, None, None, lambda *a, **k: None)
        self.assertEqual((edges, done, hits), ({}, 1, 0))
        fallback.assert_not_called()

    def test_geometry_rejection_survives_metrics_roundtrip(self):
        m = SegmentMatch(score=1, shared_sec=20, run_sec=20, matched=20, total=20,
                         q_range=(0, 20), t_range=(0, 20), q_full_dur=20, t_full_dur=20,
                         alignment_coverage=1, temporal_consistency=1,
                         geometry_state="rejected", geometry_rejected=True)
        rebuilt = deduplicator._rebuild(deduplicator._metrics(m))
        self.assertTrue(rebuilt.geometry_rejected)
        self.assertEqual(rebuilt.geometry_state, "rejected")
        self.assertIsNone(deduplicator._effective_match_kind(rebuilt, .8))

    def test_group_videos_extracts_with_bounded_futures(self):
        videos = [MediaFile(f"/tmp/{i}.mp4", 1, 1, "video") for i in range(6)]
        active = peak = 0
        lock = threading.Lock()
        def extract(media, *args, **kwargs):
            nonlocal active, peak
            with lock:
                active += 1
                peak = max(peak, active)
            time.sleep(.005)
            with lock:
                active -= 1
            sig = SegmentSignature(media.path, [0, 1], [1, 2], [1, 2],
                                   duration=2, full_duration=2)
            return media, sig, "", False
        with mock.patch.object(deduplicator, "_extract_one", side_effect=extract), \
             mock.patch.object(deduplicator, "_ocr_workers", return_value=2), \
             mock.patch.object(deduplicator, "_match_pass", return_value=({}, 0, 0)) as match:
            groups, used, failed = deduplicator.group_videos(videos, None, .8)
        self.assertEqual((groups, used, failed), ([], True, 0))
        self.assertEqual(match.call_count, 1)
        self.assertLessEqual(peak, 4, "提取 Future 最多为 2×workers")

    def test_failed_refinement_is_review_and_not_cached(self):
        times = [float(i) for i in range(20)]
        a = SegmentSignature("/tmp/a.mp4", times, [1] * 20, [1] * 20,
                            duration=20, full_duration=20)
        b = SegmentSignature("/tmp/b.mp4", times, [1] * 20, [1] * 20,
                            duration=20, full_duration=20)
        sigs = [(MediaFile(a.path, 1, 1, "video"), a, "key-a"),
                (MediaFile(b.path, 1, 1, "video"), b, "key-b")]
        coarse = SegmentMatch(score=1, shared_sec=20, run_sec=20, matched=20, total=20,
                              q_range=(0, 20), t_range=(0, 20), q_dur=20, t_dur=20,
                              q_full_dur=20, t_full_dur=20, q_expansion=(0, 0),
                              t_expansion=(0, 0), alignment_coverage=1,
                              temporal_consistency=1, geometry_state="passed")
        unavailable = SegmentMatch(geometry_state="unavailable")
        unavailable.refinement_failed = True
        with mock.patch.object(indexdb, "enabled", return_value=True), \
             mock.patch.object(indexdb, "load_states", return_value={}), \
             mock.patch.object(indexdb, "save_state") as save, \
             mock.patch.object(deduplicator, "match_pair", return_value=coarse), \
             mock.patch.object(deduplicator, "refine_cached", return_value=unavailable):
            edges, _, _ = deduplicator._match_pass(sigs, .8, None, None, lambda *a, **k: None)
        self.assertEqual(edges[(0, 1)][0], deduplicator.TAG_VIDEO_REVIEW)
        self.assertTrue(edges[(0, 1)][1].refinement_failed)
        save.assert_not_called()

    def test_match_pass_reads_index_once_and_reuses_threshold_negatives(self):
        n = 12
        sigs = []
        for i in range(n):
            sig = SegmentSignature(path=f"/tmp/{i}.mp4", times=[0, 1, 2],
                                   phash=[i + 1] * 3, dhash=[i + 1] * 3,
                                   duration=3, full_duration=3)
            sigs.append((MediaFile(sig.path, 1, 1, "video"), sig, f"key-{i:02d}"))
        with mock.patch.object(indexdb, "enabled", return_value=True), \
             mock.patch.object(indexdb, "load_states", return_value={}) as load, \
             mock.patch.object(indexdb, "save_state") as save, \
             mock.patch.object(deduplicator, "match_pair", return_value=SegmentMatch()) as match:
            edges, done, hits = deduplicator._match_pass(sigs, .8, None, None, lambda *a, **k: None)
        self.assertEqual(done, n * (n - 1) // 2)
        self.assertEqual(match.call_count, done)
        self.assertEqual(load.call_count, 1)
        self.assertEqual(save.call_count, 1)
        self.assertEqual((edges, hits), ({}, 0))


if __name__ == "__main__":
    unittest.main()