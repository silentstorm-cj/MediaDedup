"""离线精度回归：真实 mp4/图片正反例，不依赖用户媒体库。"""
from __future__ import annotations

import os
import tempfile
import unittest
from unittest import mock

import cv2
import numpy as np

from core import indexdb, sigcache
from core.deduplicator import group_videos, TAG_VIDEO_REVIEW
from core.image_fingerprint import (compute_image_hash, group_images_by_perceptual_hash,
                                    verify_image_similarity)
from core.scanner import MediaFile
from core.video_refine import refine_candidate, refine_cached
from core.video_segment import (SegmentSignature, SegmentMatch, classify, extract_signature,
                                match_pair)


def _write_video(path, frames, size=(320, 180), fps=12):
    writer = cv2.VideoWriter(path, cv2.VideoWriter_fourcc(*"mp4v"), fps, size)
    assert writer.isOpened(), path
    try:
        for frame in frames:
            if frame.shape[1] != size[0] or frame.shape[0] != size[1]:
                frame = cv2.resize(frame, size, interpolation=cv2.INTER_AREA)
            writer.write(frame)
    finally:
        writer.release()


def _background(seed):
    rng = np.random.default_rng(seed)
    noise = rng.integers(0, 256, (180, 320), dtype=np.uint8)
    image = cv2.cvtColor(cv2.GaussianBlur(noise, (0, 0), 7), cv2.COLOR_GRAY2BGR)
    for x in range(0, 320, 40):
        cv2.line(image, (x, 0), (x, 180), (30, 30, 30), 1)
    for y in range(0, 180, 30):
        cv2.line(image, (0, y), (320, y), (30, 30, 30), 1)
    return image


def _scene(bg, t, label="A", speed=1.0, reverse=False, different=False):
    phase = (t * speed) % 10
    if reverse:
        phase = 10 - phase
    x = int(35 + 210 * phase / 10)
    y = int(45 + 55 * np.sin(phase * 2 * np.pi / 10))
    color = (40, 140, 240) if label == "A" else (40, 200, 150)
    if different:
        color = (220, 80, 40)
        x, y = int(285 - 210 * phase / 10), int(35 + 70 * np.cos(phase * 2 * np.pi / 10))
    image = bg.copy()
    cv2.rectangle(image, (x, y), (x + 55, y + 65), color, -1)
    cv2.rectangle(image, (x + 7, y + 7), (x + 48, y + 58), (245, 245, 245), 2)
    cv2.circle(image, (x + 27, y + 32), 10, (255, 255, 255), -1)
    cv2.line(image, (x + 27, y + 18), (x + 27, y + 46), (20, 20, 20), 2)
    cv2.line(image, (x + 13, y + 32), (x + 41, y + 32), (20, 20, 20), 2)
    x2 = int(240 - ((phase * 1.4) % 200))
    cv2.rectangle(image, (x2, 130), (x2 + 35, 158), (230, 180, 40), -1)
    cv2.putText(image, label, (x2 + 8, 151), cv2.FONT_HERSHEY_SIMPLEX,
                .55, (20, 20, 20), 1, cv2.LINE_AA)
    return image


class RealMediaPrecisionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(prefix="mediadedup-precision-")
        cls.root = cls.tmp.name
        cls.bg_a, cls.bg_b = _background(11), _background(29)
        cls.base_a = [_scene(cls.bg_a, i / 12) for i in range(120)]
        cls.base_b = [_scene(cls.bg_b, i / 12, "B") for i in range(120)]
        _write_video(cls.path("A_base.mp4"), cls.base_a)
        _write_video(cls.path("A_scale.mp4"), cls.base_a, (192, 108))
        _write_video(cls.path("A_crop.mp4"), [f[12:-12, 24:-24] for f in cls.base_a], (272, 156))
        _write_video(cls.path("A_speed.mp4"), [_scene(cls.bg_a, i / 12 * .85) for i in range(120)])
        _write_video(cls.path("A_reverse.mp4"), list(reversed(cls.base_a)))
        _write_video(cls.path("B_base.mp4"), cls.base_b)
        _write_video(cls.path("B_scale.mp4"), cls.base_b, (192, 108))
        _write_video(cls.path("static1.mp4"), [cls.base_a[40]] * 96)
        _write_video(cls.path("static1_copy.mp4"), [cls.base_a[40]] * 96, (192, 108))
        _write_video(cls.path("static2.mp4"), [cls.base_b[40]] * 96)
        cls.sigs = {name: extract_signature(cls.path(name))
                    for name in os.listdir(cls.root) if name.endswith(".mp4")}

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    @classmethod
    def path(cls, name):
        return os.path.join(cls.root, name)

    def refine(self, a, b):
        sa, sb = self.sigs[a], self.sigs[b]
        coarse = match_pair(sa, sb)
        self.assertTrue(coarse.ok, (a, b, coarse))
        return refine_candidate(self.path(a), sa.full_duration, coarse.q_range,
                                self.path(b), sb.full_duration, coarse.t_range,
                                use_cache=False)

    def test_four_same_composition_color_negatives_are_rejected(self):
        for a in ("A_base.mp4", "A_scale.mp4"):
            for b in ("B_base.mp4", "B_scale.mp4"):
                with self.subTest(a=a, b=b):
                    result = self.refine(a, b)
                    self.assertEqual(result.geometry_state, "rejected")
                    self.assertTrue(result.geometry_rejected)
                    self.assertFalse(result.ok)
                    self.assertIsNone(classify(result, .8))

    def test_real_recompressed_scaled_sped_and_cropped_copies_survive(self):
        for a, b in (("A_base.mp4", "A_scale.mp4"),
                     ("A_base.mp4", "A_speed.mp4"),
                     ("A_base.mp4", "A_crop.mp4"),
                     ("B_base.mp4", "B_scale.mp4"),
                     ("static1.mp4", "static1_copy.mp4")):
            with self.subTest(a=a, b=b):
                result = self.refine(a, b)
                self.assertEqual(result.geometry_state, "passed", getattr(result, "note", ""))
                self.assertIn(classify(result, .8), ("same", "segment"))

    def test_static_different_content_is_rejected(self):
        result = self.refine("static1.mp4", "static2.mp4")
        self.assertEqual(result.geometry_state, "rejected")
        self.assertTrue(result.geometry_rejected)
        self.assertIsNone(classify(result, .8))

    def test_full_pipeline_never_puts_cross_scene_or_static2_in_deletable_group(self):
        names = ["A_base.mp4", "A_scale.mp4", "A_speed.mp4", "A_crop.mp4",
                 "B_base.mp4", "B_scale.mp4", "static1.mp4", "static1_copy.mp4",
                 "static2.mp4"]
        videos = [MediaFile(self.path(n), os.path.getsize(self.path(n)), 1,
                            media_type="video") for n in names]
        store = os.path.join(self.root, "pipeline-store")
        with mock.patch.object(indexdb, "app_dir", lambda: store), \
             mock.patch.object(indexdb, "db_path", lambda: os.path.join(store, "index.sqlite")), \
             mock.patch.object(sigcache, "cache_dir", lambda: os.path.join(store, "sig")), \
             mock.patch("core.feedback.db_path", lambda: os.path.join(store, "feedback.sqlite")):
            indexdb.close()
            groups, _used, failed = group_videos(videos, None, .8,
                                                  on_log=lambda *a, **k: None)
            indexdb.close()
        self.assertEqual(failed, 0)
        deletable = [g for g in groups if g.deletable]
        self.assertTrue(deletable)
        for group in deletable:
            members = {os.path.basename(f.path) for f in group.files}
            self.assertFalse(any(n.startswith("B_") for n in members) and
                             any(n.startswith("A_") for n in members), members)
            self.assertNotIn("static2.mp4", members)

    def test_rejected_refinement_verdict_survives_json_cache(self):
        a, b = "static1.mp4", "static2.mp4"
        sa, sb = self.sigs[a], self.sigs[b]
        coarse = match_pair(sa, sb)
        from core.video_refine import refine_and_cache
        with mock.patch("core.video_refine._cache_dir", lambda: os.path.join(self.root, "refine-pairs")):
            first = refine_candidate(self.path(a), sa.full_duration, coarse.q_range,
                                     self.path(b), sb.full_duration, coarse.t_range,
                                     use_cache=False)
            written = refine_and_cache(self.path(a), sa.full_duration, coarse.q_range,
                                       self.path(b), sb.full_duration, coarse.t_range,
                                       use_cache=False)
            cached = refine_cached(self.path(a), sa.full_duration, coarse.q_range,
                                   self.path(b), sb.full_duration, coarse.t_range)
        self.assertEqual(first.geometry_state, "rejected")
        self.assertTrue(written.geometry_rejected)
        self.assertIsNotNone(cached)
        self.assertEqual(cached.geometry_state, "rejected")
        self.assertTrue(cached.geometry_rejected)
        self.assertFalse(cached.ok)

    def test_refine_version_eight_isolated_from_v7_cache(self):
        from core.video_refine import REFINE_VERSION, _cache_dir
        self.assertEqual(REFINE_VERSION, 8)
        self.assertTrue(_cache_dir().endswith("refine-v8"))

    def test_same_room_different_action_video_is_rejected(self):
        same_room_diff = [_scene(self.bg_a, i / 12, label="A", different=True) for i in range(120)]
        path_d = self.path("A_same_room_diff.mp4")
        _write_video(path_d, same_room_diff)
        sig_d = extract_signature(path_d)
        coarse = match_pair(self.sigs["A_base.mp4"], sig_d)
        if coarse.ok and coarse.q_range and coarse.t_range:
            result = refine_candidate(self.path("A_base.mp4"), self.sigs["A_base.mp4"].full_duration,
                                      coarse.q_range, path_d, sig_d.full_duration, coarse.t_range,
                                      use_cache=False)
            self.assertEqual(result.geometry_state, "rejected")
            self.assertIsNone(classify(result, .8))

    def test_audio_tiebreaker_rejects_borderline_low_audio_and_confirms_high_audio(self):
        from core import video_refine
        frames_q = [self.base_a[i * 10] for i in range(5)]
        frames_t = [self.base_a[i * 10] for i in range(5)]
        borderline_metrics = {
            "mad": 8.5, "p90": 20.0, "top4_mad": 35.0,
            "p20_ncc": 0.62, "inliers": 80, "good": 100, "hue_dist": 0.1,
        }
        with mock.patch("core.videopipe.grab_frames_bgr", side_effect=[frames_q, frames_t]), \
             mock.patch("core.image_fingerprint.verify_image_features",
                        return_value=("passed", 0.80, "", borderline_metrics)), \
             mock.patch.object(video_refine, "_audio_envelope_similarity", return_value=0.15):
            st, _sc, _note = video_refine._geometry_check("a.mp4", (0.0, 20.0), "b.mp4", (0.0, 20.0))
            self.assertEqual(st, "rejected")

        with mock.patch("core.videopipe.grab_frames_bgr", side_effect=[frames_q, frames_t]), \
             mock.patch("core.image_fingerprint.verify_image_features",
                        return_value=("passed", 0.80, "", borderline_metrics)), \
             mock.patch.object(video_refine, "_audio_envelope_similarity", return_value=0.92):
            st, _sc, _note = video_refine._geometry_check("a.mp4", (0.0, 20.0), "b.mp4", (0.0, 20.0))
            self.assertEqual(st, "passed")


class ImagePrecisionRegressionTests(unittest.TestCase):
    def test_same_gradient_different_texture_hash_collision_is_not_grouped(self):
        y, x = np.mgrid[0:240, 0:320]
        background = (45 + .16 * x + .07 * y).clip(0, 255).astype(np.float32)
        with tempfile.TemporaryDirectory() as td:
            paths = []
            for seed in (0, 31):
                rng = np.random.default_rng(seed)
                noise = cv2.GaussianBlur(rng.integers(0, 256, (240, 320), dtype=np.uint8),
                                         (0, 0), .6)
                image = np.clip(background + ((noise.astype(np.float32) - 128) * .7),
                                0, 255).astype(np.uint8)
                path = os.path.join(td, f"{seed}.jpg")
                cv2.imwrite(path, image, [cv2.IMWRITE_JPEG_QUALITY, 60])
                paths.append(path)
            pa, da = compute_image_hash(paths[0], 1, 1)
            pb, db = compute_image_hash(paths[1], 1, 1)
            self.assertLessEqual((pa ^ pb).bit_count(), 18)
            self.assertLessEqual((da ^ db).bit_count(), 12)
            images = [MediaFile(p, os.path.getsize(p), 1, media_type="image") for p in paths]
            with mock.patch("core.image_fingerprint.cache_dir", lambda: td):
                groups, failed = group_images_by_perceptual_hash(images)
            self.assertEqual(failed, 0)
            self.assertEqual(groups, [])

    def test_image_scaled_jpeg_and_transformed_copy_have_geometry_evidence(self):
        rng = np.random.default_rng(7)
        base = rng.integers(0, 256, (240, 320), dtype=np.uint8)
        small = cv2.resize(base, (160, 120), interpolation=cv2.INTER_AREA)
        state, score, detail = verify_image_similarity(base, small)
        self.assertEqual(state, "passed", detail)
        self.assertGreater(score, .4)
        # 镜像会改变局部方向，本策略刻意不据此归为相似副本。
        self.assertEqual(verify_image_similarity(base, cv2.flip(base, 1))[0], "rejected")
        # 重度 JPEG 压缩与亮度/Gamma 调整的真副本仍应通过核验。
        scene = _scene(_background(41), 3.0)
        _, buf = cv2.imencode(".jpg", scene, [cv2.IMWRITE_JPEG_QUALITY, 35])
        jpeg_heavy = cv2.imdecode(buf, cv2.IMREAD_COLOR)
        gamma_shift = np.clip((scene.astype(np.float32) / 255.0) ** 0.75 * 255 + 15,
                              0, 255).astype(np.uint8)
        self.assertEqual(verify_image_similarity(scene, jpeg_heavy)[0], "passed")
        self.assertEqual(verify_image_similarity(scene, gamma_shift)[0], "passed")

    def test_same_background_different_foreground_burst_photo_is_rejected(self):
        bg = _background(19)
        shot_a = _scene(bg, 1.0, label="A")
        shot_b = _scene(bg, 1.0, label="A", different=True)
        # 确保是同色系差异（不依赖色相否决，真正考验前景局部残差/NCC）
        shot_b_same_hue = _scene(bg, 6.0, label="A")
        self.assertEqual(verify_image_similarity(shot_a, shot_b)[0], "rejected")
        self.assertEqual(verify_image_similarity(shot_a, shot_b_same_hue)[0], "rejected")

    def test_image_verification_uses_pair_cache_and_skips_ignored_pairs(self):
        from core import image_fingerprint as imfp
        from core.feedback import canonical_pair
        scene = _scene(_background(51), 2.0)
        with tempfile.TemporaryDirectory() as td:
            p1, p2, p3 = [os.path.join(td, n) for n in ("a.png", "b.jpg", "c.jpg")]
            cv2.imwrite(p1, scene)
            small = cv2.resize(scene, (160, 90), interpolation=cv2.INTER_AREA)
            cv2.imwrite(p2, small, [cv2.IMWRITE_JPEG_QUALITY, 75])
            cv2.imwrite(p3, small, [cv2.IMWRITE_JPEG_QUALITY, 60])
            images = [MediaFile(p, os.path.getsize(p), 1.0, media_type="image")
                      for p in (p1, p2, p3)]
            cache_td = os.path.join(td, "cache")
            with mock.patch.object(imfp, "cache_dir", lambda: cache_td), \
                 mock.patch.object(imfp, "_DISABLED", False):
                # 1) 首次扫描：3 张图成团最多 3 对，绝不再重复自比较
                with mock.patch.object(imfp, "verify_image_features",
                                       wraps=imfp.verify_image_features) as spy:
                    g1, f1 = imfp.group_images_by_perceptual_hash(images)
                    self.assertEqual(f1, 0)
                    self.assertEqual(len(g1), 1)
                    self.assertEqual(len(g1[0].files), 3)
                    self.assertLessEqual(spy.call_count, 3)
                # 2) 二次重扫：全量命中持久化 verify-v2 缓存，0 次 SIFT
                with mock.patch.object(imfp, "verify_image_features",
                                       wraps=imfp.verify_image_features) as spy2:
                    g2, _ = imfp.group_images_by_perceptual_hash(images)
                    self.assertEqual(len(g2), 1)
                    self.assertEqual(spy2.call_count, 0)
                # 3) 传入 ignored_pairs 提前跳过：0 次 SIFT 且不分组
                ignored = {canonical_pair(p1, p2), canonical_pair(p1, p3), canonical_pair(p2, p3)}
                with mock.patch.object(imfp, "verify_image_features",
                                       wraps=imfp.verify_image_features) as spy3:
                    g3, _ = imfp.group_images_by_perceptual_hash(images, ignored_pairs=ignored)
                    self.assertEqual(g3, [])
                    self.assertEqual(spy3.call_count, 0)

    def test_low_information_frame_never_authorizes_delete_without_geometry(self):
        from core.deduplicator import _effective_match_kind
        value = 0x123456789ABCDEF0
        times = list(range(30))
        a = SegmentSignature("a", times, [value] * 30, [value] * 30,
                             duration=30, full_duration=30)
        b = SegmentSignature("b", times, [value] * 30, [value] * 30,
                             duration=30, full_duration=30)
        result = match_pair(a, b)
        self.assertTrue(result.low_information)
        self.assertEqual(_effective_match_kind(result, .8), TAG_VIDEO_REVIEW)

    def test_shared_ad_is_segment_but_not_merge_suggestion(self):
        from core.deduplicator import _effective_match_kind, _merge_advice
        ad = SegmentMatch(score=.3, shared_sec=18, run_sec=18, matched=18, total=60,
                          q_range=(10, 28), t_range=(5, 23), q_dur=60, t_dur=60,
                          q_full_dur=60, t_full_dur=60, alignment_coverage=.3,
                          temporal_consistency=1.0, geometry_state="passed")
        self.assertEqual(_effective_match_kind(ad, .8), "segment")
        # 广告共享之外还有大量独有内容：不是建议合并的互补扩展。
        advice = _merge_advice(ad, "a.mp4", "b.mp4", 60, 60)
        self.assertIn("不会自动删除", advice)


if __name__ == "__main__":
    unittest.main()
