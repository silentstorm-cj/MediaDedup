"""UI 审片预览与横/竖屏多路对照布局回归测试（离屏 Qt）。

覆盖所有关键场景，防止回退到「只显示一个视频」「一大一小」「横竖混排压扁」等问题：
1. 双横屏（含 80 字超长文件名 + 不同分辨率）→ 自动上下等高堆叠，两路面积接近 1:1；
2. 双竖屏 → 自动左右等宽并排，两路面积接近 1:1；
3. 横屏 + 竖屏混排 → 自动等面积均衡布局，两侧均清晰可见且无极端大小悬殊；
4. 单视频 → 双视频切换 → 不会沿用单视频遗留尺寸把第二个视频挤小或隐藏；
5. 无 match_ranges 的「完全重复视频」与「相似图片」分组 → 同样展示多路对照；
6. 3 路视频分组 → 2×2 网格三路全部可见且画布非空；
7. 手动切换「左右 / 上下 / 自动」→ 零 reparent 隐藏缺陷，全部窗格可见均衡。
"""
from __future__ import annotations

import os
from pathlib import Path
import sys
import tempfile

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
if sys.platform == "darwin":
    local_plugins = Path("/tmp/md_build/.venv/lib/python3.13/site-packages/PyQt5/Qt5/plugins")
    if (local_plugins / "platforms/libqoffscreen.dylib").exists():
        os.environ.setdefault("QT_PLUGIN_PATH", str(local_plugins))
sys.path.insert(0, str(ROOT))

from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import QApplication

from core.deduplicator import (
    DedupResult, DuplicateGroup, TAG_IMAGE_SIMILAR, TAG_VIDEO_EXACT,
    TAG_VIDEO_SAME, TAG_VIDEO_SEGMENT,
)
from core.scanner import MediaFile
from ui.main_window import MainWindow, choose_pair_layout


def _make_video(path: str, width: int, height: int, color_bgr, label: str, frames: int = 36, fps: int = 12):
    writer = cv2.VideoWriter(path, cv2.VideoWriter_fourcc(*"mp4v"), fps, (width, height))
    assert writer.isOpened(), path
    try:
        for i in range(frames):
            img = np.zeros((height, width, 3), dtype=np.uint8)
            img[:] = color_bgr
            cv2.rectangle(img, (12, 12), (width - 12, height - 12), (240, 240, 240), 3)
            cx = int(20 + (width - 60) * (i / max(1, frames - 1)))
            cv2.circle(img, (cx, height // 2), min(width, height) // 10, (255, 255, 255), -1)
            cv2.putText(img, f"{label} #{i}", (22, height // 3),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.7, (255, 255, 255), 2, cv2.LINE_AA)
            writer.write(img)
    finally:
        writer.release()


def _make_image(path: str, width: int, height: int, color_bgr, label: str):
    img = np.zeros((height, width, 3), dtype=np.uint8)
    img[:] = color_bgr
    cv2.rectangle(img, (14, 14), (width - 14, height - 14), (245, 245, 245), 4)
    cv2.putText(img, label, (28, height // 2),
                cv2.FONT_HERSHEY_SIMPLEX, 0.9, (255, 255, 255), 2, cv2.LINE_AA)
    cv2.imwrite(path, img)


def _settle(app: QApplication, win: MainWindow, rounds: int = 8):
    win._adapt_video_pair_layout(force_equalize=True)
    for _ in range(rounds):
        app.processEvents()
    win.grab()
    app.processEvents()


def _drawn_area(canvas) -> int:
    r = canvas._last_drawn_rect
    return max(0, r.width()) * max(0, r.height())


def run():
    # 1. Pure algorithm unit checks for choose_pair_layout
    o_land, w_land, _ = choose_pair_layout([(1920, 1080), (640, 360)], 580, 620, "auto")
    assert o_land == Qt.Vertical and w_land == (500, 500), (o_land, w_land)

    # Wide preview stage: two landscape videos automatically switch to side-by-side for larger view
    o_land_wide, w_land_wide, _ = choose_pair_layout([(1920, 1080), (640, 360)], 960, 440, "auto")
    assert o_land_wide == Qt.Horizontal and w_land_wide == (500, 500), (o_land_wide, w_land_wide)

    o_port, w_port, _ = choose_pair_layout([(1080, 1920), (540, 960)], 580, 620, "auto")
    assert o_port == Qt.Horizontal and w_port == (500, 500), (o_port, w_port)

    o_mix, w_mix, _ = choose_pair_layout([(1920, 1080), (1080, 1920)], 580, 620, "auto")
    assert o_mix in (Qt.Horizontal, Qt.Vertical)
    assert 380 <= w_mix[0] <= 620 and w_mix[0] + w_mix[1] == 1000, w_mix

    o_mh, w_mh, _ = choose_pair_layout([(1920, 1080), (1920, 1080)], 580, 620, "horizontal")
    assert o_mh == Qt.Horizontal and w_mh == (500, 500)

    o_mv, w_mv, _ = choose_pair_layout([(1080, 1920), (1080, 1920)], 580, 620, "vertical")
    assert o_mv == Qt.Vertical and w_mv == (500, 500)

    app = QApplication.instance() or QApplication([])
    shots_dir = os.environ.get("MEDIADEDUP_SAVE_SHOTS_DIR", "")
    if shots_dir:
        os.makedirs(shots_dir, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix="md-preview-ui-") as td:
        v_land_hi = os.path.join(td, "clip_short.mp4")
        v_land_lo = os.path.join(
            td,
            "twitter_超长测试文件名_用来验证长标题绝对不会把对比窗格撑成一大一小_20261225_1920x1080_copy.mp4")
        v_port_hi = os.path.join(td, "portrait_hd.mp4")
        v_port_lo = os.path.join(td, "portrait_small.mp4")
        v_land_3 = os.path.join(td, "clip_third.mp4")
        img_p1 = os.path.join(td, "photo_a.png")
        img_p2 = os.path.join(td, "photo_b.png")

        _make_video(v_land_hi, 640, 360, (160, 80, 30), "LAND-HD")
        _make_video(v_land_lo, 320, 180, (30, 110, 170), "LAND-SD")
        _make_video(v_port_hi, 360, 640, (120, 50, 150), "PORT-HD")
        _make_video(v_port_lo, 180, 320, (50, 140, 100), "PORT-SD")
        _make_video(v_land_3, 480, 270, (40, 120, 120), "LAND-3")
        _make_image(img_p1, 400, 600, (130, 70, 40), "IMG A")
        _make_image(img_p2, 300, 450, (40, 130, 90), "IMG B")

        def mf(p, kind="video"):
            return MediaFile(p, os.path.getsize(p), 100.0, kind)

        g_land_same = DuplicateGroup(
            kind=TAG_VIDEO_SAME,
            files=[mf(v_land_hi), mf(v_land_lo)],
            detail="共享 2.5s｜00:00–00:03",
            match_ranges={v_land_hi: (0.4, 2.8), v_land_lo: (0.2, 2.6)},
            match_offset=-0.2, match_shared_sec=2.4)
        g_port_same = DuplicateGroup(
            kind=TAG_VIDEO_SEGMENT,
            files=[mf(v_port_hi), mf(v_port_lo)],
            detail="共享 2.0s｜00:00–00:02",
            match_ranges={v_port_hi: (0.5, 2.5), v_port_lo: (0.3, 2.3)},
            match_offset=-0.2, match_shared_sec=2.0)
        g_mixed = DuplicateGroup(
            kind=TAG_VIDEO_SEGMENT,
            files=[mf(v_land_hi), mf(v_port_hi)],
            detail="共享 2.0s｜横竖屏混排",
            match_ranges={v_land_hi: (0.5, 2.5), v_port_hi: (0.5, 2.5)},
            match_offset=0.0, match_shared_sec=2.0)
        g_exact_no_range = DuplicateGroup(
            kind=TAG_VIDEO_EXACT,
            files=[mf(v_land_hi), mf(v_land_3)],
            detail="完全相同 MD5")
        g_three = DuplicateGroup(
            kind=TAG_VIDEO_SAME,
            files=[mf(v_land_hi), mf(v_land_lo), mf(v_land_3)],
            detail="3 路同源",
            match_ranges={v_land_hi: (0.4, 2.4), v_land_lo: (0.4, 2.4)},
            match_offset=0.0, match_shared_sec=2.0)
        g_images = DuplicateGroup(
            kind=TAG_IMAGE_SIMILAR,
            files=[mf(img_p1, "image"), mf(img_p2, "image")],
            detail="相似图片")

        groups = [g_land_same, g_port_same, g_mixed, g_exact_no_range, g_three, g_images]
        res = DedupResult(groups=groups, total_media=13, total_size=100000)

        win = MainWindow()
        win.resize(1320, 840)
        win.show()
        win.result = res
        win._all_detected_groups = list(groups)
        win._unfiltered_groups = list(groups)
        win._populate_tree(res)
        win._set_compare_layout_mode("auto", persist=False)
        app.processEvents()

        try:
            # First view a single video (reproduces the classic old bug: single -> pair!)
            child0 = win.tree.topLevelItem(0).child(0)
            win.on_item_clicked(child0, 0)
            _settle(app, win)
            assert win.video_panes[0].isVisibleTo(win)
            assert not win.video_panes[1].isVisibleTo(win)
            assert not win.video_widgets[0].pixmap().isNull()

            # Case 1: Double Landscape (with 80-char filename & half-res copy) -> Vertical 50/50
            top_land = win.tree.topLevelItem(0)
            win.on_item_clicked(top_land, 0)
            _settle(app, win)
            assert win.compare_row0.orientation() == Qt.Vertical
            assert win.video_panes[0].isVisibleTo(win) and win.video_panes[1].isVisibleTo(win)
            assert not win.video_widgets[0].pixmap().isNull()
            assert not win.video_widgets[1].pixmap().isNull()
            h0, h1 = win.video_panes[0].height(), win.video_panes[1].height()
            assert min(h0, h1) / max(h0, h1) >= 0.90, f"Double landscape unequal panes: {h0} vs {h1}"
            a0, a1 = _drawn_area(win.video_widgets[0]), _drawn_area(win.video_widgets[1])
            assert a0 > 15000 and a1 > 15000 and min(a0, a1) / max(a0, a1) >= 0.90, (a0, a1)
            if shots_dir:
                win.grab().save(os.path.join(shots_dir, "01_double_landscape.png"))

            # Case 2: Double Portrait -> Horizontal 50/50
            top_port = win.tree.topLevelItem(1)
            win.on_item_clicked(top_port, 0)
            _settle(app, win)
            assert win.compare_row0.orientation() == Qt.Horizontal
            assert win.video_panes[0].isVisibleTo(win) and win.video_panes[1].isVisibleTo(win)
            w0, w1 = win.video_panes[0].width(), win.video_panes[1].width()
            assert min(w0, w1) / max(w0, w1) >= 0.90, f"Double portrait unequal panes: {w0} vs {w1}"
            a0, a1 = _drawn_area(win.video_widgets[0]), _drawn_area(win.video_widgets[1])
            assert a0 > 15000 and a1 > 15000 and min(a0, a1) / max(a0, a1) >= 0.90, (a0, a1)
            if shots_dir:
                win.grab().save(os.path.join(shots_dir, "02_double_portrait.png"))

            # Case 3: Mixed Landscape + Portrait -> Balanced area (NOT 3:1 crushed!)
            top_mix = win.tree.topLevelItem(2)
            win.on_item_clicked(top_mix, 0)
            _settle(app, win)
            assert win.video_panes[0].isVisibleTo(win) and win.video_panes[1].isVisibleTo(win)
            a0, a1 = _drawn_area(win.video_widgets[0]), _drawn_area(win.video_widgets[1])
            assert a0 > 15000 and a1 > 15000, (a0, a1)
            assert min(a0, a1) / max(a0, a1) >= 0.65, f"Mixed orientation imbalanced areas: {a0} vs {a1}"
            if shots_dir:
                win.grab().save(os.path.join(shots_dir, "03_mixed_land_port.png"))

            # Manual toggles on mixed pair must keep BOTH panes visible
            win.btn_layout_v.click()
            _settle(app, win)
            assert win.compare_row0.orientation() == Qt.Vertical
            assert win.video_panes[0].isVisibleTo(win) and win.video_panes[1].isVisibleTo(win)
            win.btn_layout_h.click()
            _settle(app, win)
            assert win.compare_row0.orientation() == Qt.Horizontal
            assert win.video_panes[0].isVisibleTo(win) and win.video_panes[1].isVisibleTo(win)
            win.btn_layout_auto.click()
            _settle(app, win)

            # Case 4: video_exact (NO match_ranges) -> STILL shows BOTH videos!
            top_exact = win.tree.topLevelItem(3)
            win.on_item_clicked(top_exact, 0)
            _settle(app, win)
            assert win.video_panes[0].isVisibleTo(win) and win.video_panes[1].isVisibleTo(win)
            assert not win.video_widgets[0].pixmap().isNull()
            assert not win.video_widgets[1].pixmap().isNull()

            # Case 5: 3-video group -> 2x2 grid, ALL 3 visible with rendered frames!
            top_three = win.tree.topLevelItem(4)
            win.on_item_clicked(top_three, 0)
            _settle(app, win)
            assert win.compare_row0.isVisibleTo(win) and win.compare_row1.isVisibleTo(win)
            for idx in range(3):
                assert win.video_panes[idx].isVisibleTo(win), f"pane {idx} hidden!"
                assert not win.video_widgets[idx].pixmap().isNull(), f"pane {idx} blank!"
            assert not win.video_panes[3].isVisibleTo(win)
            if shots_dir:
                win.grab().save(os.path.join(shots_dir, "04_three_video_grid.png"))

            # Case 6: Image group -> Side-by-side multi-image comparison (video controls hidden)
            top_img = win.tree.topLevelItem(5)
            win.on_item_clicked(top_img, 0)
            _settle(app, win)
            assert win.video_panes[0].isVisibleTo(win) and win.video_panes[1].isVisibleTo(win)
            assert not win.video_control_bars[0].isVisibleTo(win)
            assert not win.video_control_bars[1].isVisibleTo(win)
            assert win.compare_row0.orientation() == Qt.Horizontal
            a0, a1 = _drawn_area(win.video_widgets[0]), _drawn_area(win.video_widgets[1])
            assert a0 > 15000 and a1 > 15000 and min(a0, a1) / max(a0, a1) >= 0.90, (a0, a1)
            if shots_dir:
                win.grab().save(os.path.join(shots_dir, "05_portrait_images.png"))

            # Case 7: Darkroom dialog & QMessageBox tone guard (no white-on-white bleed!)
            from PyQt5.QtGui import QPalette
            from PyQt5.QtWidgets import QMessageBox
            from ui.widgets import DeleteConfirmDialog

            assert app.palette().color(QPalette.Window).lightness() < 30

            dlg = DeleteConfirmDialog(
                win, paths=[v_land_lo], sizes=[42_000],
                keep_names=["clip_short.mp4"], root_dir=td, trash_available=True)
            dlg.show()
            app.processEvents()
            pm_dlg = dlg.grab()
            assert pm_dlg.toImage().pixelColor(6, 6).lightness() < 40, "Delete dialog not dark!"
            assert dlg.ok.objectName() == "confirmDeleteBtn"
            assert not dlg.perm.isChecked()
            dlg._toggle_btn.click()
            dlg.perm.setChecked(True)
            app.processEvents()
            assert dlg.detail.isVisible()
            assert dlg.permanent() is True
            assert bool(dlg.ok.property("permanentAction")) is True
            dlg.close()

            mb = QMessageBox(QMessageBox.Information, "完成", "已移入废纸篓 1 个。", QMessageBox.Ok, win)
            mb.show()
            app.processEvents()
            pm_mb = mb.grab()
            assert pm_mb.toImage().pixelColor(4, 4).lightness() < 40, "QMessageBox background bled white!"
            mb.close()

            print("PREVIEW LAYOUT UI REGRESSION OK (all 7 scenarios verified)")
        finally:
            win.close()


if __name__ == "__main__":
    run()
