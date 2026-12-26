"""Calibrated Darkroom design tokens and master Qt stylesheet for MediaDedup.

Uses an achromatic neutral charcoal/obsidian tonal ramp so photos and videos
retain accurate perceived color while interface chrome recedes cleanly.
"""
from __future__ import annotations

import sys

from PyQt5.QtGui import QColor, QIcon, QPalette
from PyQt5.QtWidgets import QProxyStyle, QStyle, QStyleFactory

# ---------------------------------------------------------------------------
# Calibrated neutral tonal ramp (11-step darkroom discipline)
# ---------------------------------------------------------------------------
BG_STAGE = "#08090C"       # Media viewport / video frame backdrop
BG_GROUND = "#0D0F13"      # Root window & recessed strips
BG_CHROME = "#12141A"      # Top bar, bottom bar, tab header
BG_PANEL = "#151820"       # Main workspace list / inspector plane
BG_ELEVATED = "#1B1F29"    # Group headers, inputs, pills
BG_HOVER = "#222733"       # Hover states
BG_ACTIVE = "#2A3040"      # Pressed states

BORDER_HAIRLINE = "#222631"  # Structural 1px dividers (replaces heavy card boxes)
BORDER_CONTROL = "#2E3442"   # Interactive control outlines
BORDER_STRONG = "#414A5E"    # Hover / focused neutral outlines

TEXT_PRIMARY = "#F2F4F8"     # Primary copy & active labels
TEXT_SECONDARY = "#A9B3C4"   # Secondary labels & metadata
TEXT_MUTED = "#8C96A8"       # Captions, paths, hints (WCAG AA >= 5.2:1 on dark grounds)
TEXT_DISABLED = "#646D7F"

# ---------------------------------------------------------------------------
# Disciplined semantic accents
# ---------------------------------------------------------------------------
ACCENT_BLUE = "#2563EB"
ACCENT_BLUE_HOVER = "#3B82F6"
ACCENT_BLUE_PRESSED = "#1D4ED8"
ACCENT_BLUE_SOFT = "#152540"
ACCENT_BLUE_TEXT = "#7CB3FF"

SEM_GREEN = "#34D399"
SEM_GREEN_BG = "#0F2921"
SEM_GREEN_BORDER = "#1D5944"

SEM_CYAN = "#38BDF8"
SEM_CYAN_BG = "#0D2433"
SEM_CYAN_BORDER = "#1C4F6E"

SEM_AMBER = "#FBBF24"
SEM_AMBER_BG = "#2A200E"
SEM_AMBER_BORDER = "#664C1A"

SEM_ORANGE = "#FB923C"
SEM_ORANGE_BG = "#2C1B10"
SEM_ORANGE_BORDER = "#6E3F1C"

SEM_VIOLET = "#A78BFA"
SEM_VIOLET_BG = "#1F1933"
SEM_VIOLET_BORDER = "#4C3B80"

SEM_TEAL = "#2DD4BF"
SEM_TEAL_BG = "#0E2927"
SEM_TEAL_BORDER = "#1C5C56"

SEM_ROSE = "#F87171"
SEM_ROSE_BG = "#2C1618"
SEM_ROSE_BORDER = "#6E2E33"
SEM_DANGER_FILL = "#DC2626"
SEM_DANGER_HOVER = "#EF4444"
SEM_DANGER_PRESSED = "#B91C1C"

# ---------------------------------------------------------------------------
# Tag visual grammar: (foreground, pill_bg, pill_border, short_badge)
# ---------------------------------------------------------------------------
TAG_STYLE = {
    "image_exact":           (SEM_GREEN,  SEM_GREEN_BG,  SEM_GREEN_BORDER,  "完全相同图片"),
    "image_similar":         (SEM_VIOLET, SEM_VIOLET_BG, SEM_VIOLET_BORDER, "相似图片"),
    "video_exact":           (ACCENT_BLUE_TEXT, ACCENT_BLUE_SOFT, "#254B82", "完全重复视频"),
    "video_same":            (SEM_CYAN,   SEM_CYAN_BG,   SEM_CYAN_BORDER,   "同一内容视频"),
    "video_contained":       (SEM_ORANGE, SEM_ORANGE_BG, SEM_ORANGE_BORDER, "被长片包含"),
    "video_segment":         (SEM_AMBER,  SEM_AMBER_BG,  SEM_AMBER_BORDER,  "含相同片段"),
    "video_ocr":             (SEM_VIOLET, SEM_VIOLET_BG, SEM_VIOLET_BORDER, "字幕相似"),
    "video_review":          (SEM_AMBER,  SEM_AMBER_BG,  SEM_AMBER_BORDER,  "疑似相似"),
    "video_merge_suggested": (SEM_TEAL,   SEM_TEAL_BG,   SEM_TEAL_BORDER,   "中段重叠"),
}

TAG_COLORS = {k: QColor(v[0]) for k, v in TAG_STYLE.items()}

LOG_COLORS = {
    "info": "#B6C0D1",
    "warn": SEM_AMBER,
    "error": SEM_ROSE,
    "ocr": SEM_CYAN,
}


class _DarkroomProxyStyle(QProxyStyle):
    """Fusion-based darkroom style with crisp Retina vector message-box icons."""

    def standardIcon(self, standardIcon, option=None, widget=None):
        mapping = {
            QStyle.SP_MessageBoxInformation: "info",
            QStyle.SP_MessageBoxQuestion: "info",
            QStyle.SP_MessageBoxWarning: "warn",
            QStyle.SP_MessageBoxCritical: "error",
        }
        kind = mapping.get(standardIcon)
        if kind is not None:
            from ui.icons import make_empty_art
            return QIcon(make_empty_art(kind, 38))
        return super().standardIcon(standardIcon, option, widget)


def build_dark_palette() -> QPalette:
    """Calibrated Darkroom QPalette preventing macOS Light-Mode white bleed on dialogs."""
    pal = QPalette()
    pal.setColor(QPalette.Window, QColor(BG_GROUND))
    pal.setColor(QPalette.WindowText, QColor(TEXT_PRIMARY))
    pal.setColor(QPalette.Base, QColor(BG_STAGE))
    pal.setColor(QPalette.AlternateBase, QColor(BG_PANEL))
    pal.setColor(QPalette.ToolTipBase, QColor(BG_ELEVATED))
    pal.setColor(QPalette.ToolTipText, QColor(TEXT_PRIMARY))
    pal.setColor(QPalette.Text, QColor(TEXT_PRIMARY))
    pal.setColor(QPalette.Button, QColor(BG_ELEVATED))
    pal.setColor(QPalette.ButtonText, QColor(TEXT_PRIMARY))
    pal.setColor(QPalette.BrightText, QColor("#FFFFFF"))
    pal.setColor(QPalette.Link, QColor(ACCENT_BLUE_TEXT))
    pal.setColor(QPalette.Highlight, QColor(ACCENT_BLUE))
    pal.setColor(QPalette.HighlightedText, QColor("#FFFFFF"))
    if hasattr(QPalette, "PlaceholderText"):
        pal.setColor(QPalette.PlaceholderText, QColor(TEXT_MUTED))
    for role in (QPalette.WindowText, QPalette.Text, QPalette.ButtonText):
        pal.setColor(QPalette.Disabled, role, QColor(TEXT_DISABLED))
    return pal


def apply_darkroom_theme(app, assets: dict[str, str] | None = None) -> str:
    """Apply Fusion darkroom style, macOS DarkAqua chrome, calibrated QPalette, and QSS."""
    if assets is None:
        from ui.icons import ensure_qss_indicator_assets
        assets = ensure_qss_indicator_assets()
    qss = build_stylesheet(assets)
    if app is None:
        return qss

    # 强制 macOS 窗口标题栏、原生文件对话框与阴影使用 DarkAqua，杜绝浅色系统下顶栏/弹窗漏白
    if sys.platform == "darwin" and not app.property("_md_dark_aqua_applied"):
        try:
            from AppKit import NSApp, NSAppearance
            if NSApp is not None:
                dark = NSAppearance.appearanceNamed_("NSAppearanceNameDarkAqua")
                if dark is not None:
                    NSApp.setAppearance_(dark)
        except Exception:
            pass
        app.setProperty("_md_dark_aqua_applied", True)

    if not app.property("_md_fusion_applied"):
        try:
            base = QStyleFactory.create("Fusion")
            app.setStyle(_DarkroomProxyStyle(base) if base is not None else "Fusion")
        except Exception:
            pass
        app.setProperty("_md_fusion_applied", True)

    app.setPalette(build_dark_palette())
    app.setStyleSheet(qss)
    return qss


def build_stylesheet(assets: dict[str, str]) -> str:
    """Build the unified macOS darkroom QSS using verified ASCII asset URLs."""
    chk_off = assets["check_off"]
    chk_on = assets["check_on"]
    chk_danger_on = assets.get("check_danger_on", chk_on)
    chk_dis = assets["check_disabled"]
    t_off = assets["tree_check_off"]
    t_on = assets["tree_check_on"]
    chev_down = assets["chevron_down"]
    br_closed = assets["branch_closed"]
    br_open = assets["branch_open"]

    return f"""
    * {{
        font-family: ".AppleSystemUIFont", "PingFang SC", "SF Pro Text", "Helvetica Neue", Arial;
        font-size: 13px;
    }}
    QWidget {{
        background: transparent;
        color: {TEXT_PRIMARY};
    }}
    QLabel {{
        color: {TEXT_PRIMARY};
        background: transparent;
    }}
    QMainWindow, QWidget#centralRoot {{
        background: {BG_GROUND};
        color: {TEXT_PRIMARY};
    }}
    QDialog, QMessageBox {{
        background: {BG_CHROME};
        background-color: {BG_CHROME};
        color: {TEXT_PRIMARY};
    }}
    QMessageBox QLabel {{
        color: {TEXT_PRIMARY};
        background: transparent;
    }}
    QMessageBox QLabel#qt_msgbox_label {{
        color: {TEXT_PRIMARY};
        font-size: 13px;
        font-weight: 600;
    }}
    QMessageBox QLabel#qt_msgbox_informativelabel {{
        color: {TEXT_SECONDARY};
        font-size: 12px;
        font-weight: 400;
    }}
    QMessageBox QDialogButtonBox {{
        background: transparent;
    }}
    QMessageBox QPushButton {{
        min-width: 72px;
        min-height: 24px;
        padding: 5px 14px;
    }}

    /* ---------- Top Studio Header & Parameter Ribbon ---------- */
    QFrame#topHeader {{
        background: {BG_CHROME};
        border: none;
        border-bottom: 1px solid {BORDER_HAIRLINE};
    }}
    QLabel#brandTitle {{
        color: {TEXT_PRIMARY};
        font-size: 14px;
        font-weight: 700;
        letter-spacing: -0.2px;
    }}
    QLabel#brandSubtitle {{
        color: {TEXT_MUTED};
        font-size: 11px;
        background: {BG_ELEVATED};
        border: 1px solid {BORDER_HAIRLINE};
        border-radius: 4px;
        padding: 1px 6px;
    }}
    QFrame#paramRibbon {{
        background: {BG_GROUND};
        border: none;
        border-bottom: 1px solid {BORDER_HAIRLINE};
    }}
    QFrame#ribbonDivider {{
        background: {BORDER_HAIRLINE};
        max-width: 1px;
        min-width: 1px;
        margin: 6px 2px;
    }}
    QLabel#fieldLabel {{
        color: {TEXT_SECONDARY};
        font-size: 12px;
    }}
    QLabel#monoValue {{
        color: {TEXT_PRIMARY};
        font-family: "Menlo", Monaco;
        font-size: 12px;
        font-weight: 600;
    }}
    QLabel#decodeLabel {{
        color: {TEXT_MUTED};
        font-size: 11px;
    }}
    QLabel#decodeBadge {{
        color: {TEXT_SECONDARY};
        background: {BG_ELEVATED};
        border: 1px solid {BORDER_HAIRLINE};
        border-radius: 5px;
        padding: 2px 8px;
        font-size: 11px;
    }}

    /* ---------- Path Command Pill ---------- */
    QFrame#pathPill {{
        background: {BG_STAGE};
        border: 1px solid {BORDER_CONTROL};
        border-radius: 8px;
    }}
    QFrame#pathPill:hover {{
        border-color: {BORDER_STRONG};
    }}
    QLineEdit#pathInput {{
        background: transparent;
        border: none;
        color: {TEXT_PRIMARY};
        padding: 5px 4px;
        selection-background-color: {ACCENT_BLUE};
    }}
    QLineEdit#pathInput::placeholder {{
        color: {TEXT_MUTED};
    }}
    QPushButton#pathPickBtn {{
        background: {BG_ELEVATED};
        color: {TEXT_PRIMARY};
        border: none;
        border-left: 1px solid {BORDER_HAIRLINE};
        border-top-right-radius: 7px;
        border-bottom-right-radius: 7px;
        border-top-left-radius: 0px;
        border-bottom-left-radius: 0px;
        padding: 5px 12px;
        min-height: 22px;
        font-size: 12px;
        font-weight: 500;
    }}
    QPushButton#pathPickBtn:hover {{
        background: {BG_HOVER};
        color: #FFFFFF;
    }}
    QPushButton#pathPickBtn:pressed {{
        background: {BG_ACTIVE};
    }}

    /* ---------- General Inputs & Combos ---------- */
    QLineEdit {{
        background: {BG_STAGE};
        color: {TEXT_PRIMARY};
        border: 1px solid {BORDER_CONTROL};
        border-radius: 7px;
        padding: 5px 9px;
        selection-background-color: {ACCENT_BLUE};
    }}
    QLineEdit:hover {{
        border-color: {BORDER_STRONG};
    }}
    QLineEdit:focus {{
        border-color: {ACCENT_BLUE_HOVER};
        background: #07080A;
    }}
    QLineEdit::placeholder {{
        color: {TEXT_MUTED};
    }}
    QLineEdit#compactInput {{
        background: {BG_STAGE};
        color: {TEXT_PRIMARY};
        border: 1px solid {BORDER_CONTROL};
        border-radius: 6px;
        padding: 2px 6px;
        font-family: "Menlo", Monaco;
        font-size: 12px;
    }}
    QLineEdit#compactInput:focus {{
        border-color: {ACCENT_BLUE_HOVER};
    }}

    QComboBox {{
        background: {BG_ELEVATED};
        color: {TEXT_PRIMARY};
        border: 1px solid {BORDER_CONTROL};
        border-radius: 7px;
        padding: 4px 26px 4px 10px;
        min-height: 20px;
        font-size: 12px;
    }}
    QComboBox:hover {{
        background: {BG_HOVER};
        border-color: {BORDER_STRONG};
    }}
    QComboBox:focus {{
        border-color: {ACCENT_BLUE_HOVER};
    }}
    QComboBox::drop-down {{
        subcontrol-origin: padding;
        subcontrol-position: top right;
        width: 24px;
        border: none;
        background: transparent;
    }}
    QComboBox::down-arrow {{
        image: url("{chev_down}");
        width: 12px;
        height: 12px;
    }}
    QComboBox QAbstractItemView {{
        background: {BG_ELEVATED};
        color: {TEXT_PRIMARY};
        border: 1px solid {BORDER_STRONG};
        border-radius: 7px;
        padding: 4px;
        selection-background-color: {ACCENT_BLUE_SOFT};
        selection-color: #FFFFFF;
        outline: none;
    }}
    QComboBox QAbstractItemView::item {{
        min-height: 28px;
        padding: 2px 8px;
        border-radius: 5px;
    }}

    /* ---------- Buttons ---------- */
    QPushButton {{
        background: {BG_ELEVATED};
        color: {TEXT_PRIMARY};
        border: 1px solid {BORDER_CONTROL};
        border-radius: 7px;
        padding: 5px 12px;
        min-height: 20px;
        font-size: 12px;
        font-weight: 500;
    }}
    QPushButton:hover {{
        background: {BG_HOVER};
        border-color: {BORDER_STRONG};
        color: #FFFFFF;
    }}
    QPushButton:pressed {{
        background: {BG_ACTIVE};
    }}
    QPushButton:disabled {{
        background: #16181F;
        color: {TEXT_DISABLED};
        border-color: #20242E;
    }}

    QPushButton#primaryBtn {{
        background: {ACCENT_BLUE};
        color: #FFFFFF;
        border: 1px solid #3B82F6;
        padding: 6px 16px;
        min-height: 20px;
        font-weight: 600;
    }}
    QPushButton#primaryBtn:hover {{
        background: {ACCENT_BLUE_HOVER};
        border-color: #60A5FA;
    }}
    QPushButton#primaryBtn:pressed {{
        background: {ACCENT_BLUE_PRESSED};
    }}
    QPushButton#primaryBtn:disabled {{
        background: #1A2842;
        color: #6E88B5;
        border-color: #223456;
    }}
    QPushButton#primaryBtn[permanentAction="true"] {{
        background: {SEM_DANGER_FILL};
        border-color: {SEM_DANGER_HOVER};
        color: #FFFFFF;
    }}
    QPushButton#primaryBtn[permanentAction="true"]:hover {{
        background: {SEM_DANGER_HOVER};
    }}

    QPushButton#dangerBtn {{
        background: transparent;
        color: {TEXT_SECONDARY};
        border: 1px solid {BORDER_CONTROL};
        font-weight: 500;
    }}
    QPushButton#dangerBtn:hover {{
        background: {SEM_ROSE_BG};
        color: {SEM_ROSE};
        border-color: {SEM_ROSE_BORDER};
    }}
    QPushButton#dangerBtn:pressed {{
        background: {SEM_DANGER_PRESSED};
        color: #FFFFFF;
        border-color: {SEM_DANGER_FILL};
    }}
    QPushButton#dangerBtn:disabled {{
        background: transparent;
        color: {TEXT_DISABLED};
        border-color: #232834;
    }}
    QPushButton#dangerBtn[hasSelection="true"] {{
        background: {SEM_DANGER_FILL};
        color: #FFFFFF;
        border-color: {SEM_DANGER_HOVER};
        font-weight: 600;
    }}
    QPushButton#dangerBtn[hasSelection="true"]:hover {{
        background: {SEM_DANGER_HOVER};
        color: #FFFFFF;
        border-color: #F87171;
    }}
    QPushButton#stopBtn {{
        background: {SEM_ROSE_BG};
        color: {SEM_ROSE};
        border: 1px solid {SEM_ROSE_BORDER};
        font-weight: 500;
    }}
    QPushButton#stopBtn:hover {{
        background: {SEM_DANGER_FILL};
        color: #FFFFFF;
        border-color: {SEM_DANGER_HOVER};
    }}
    QPushButton#stopBtn:disabled {{
        background: transparent;
        color: {TEXT_DISABLED};
        border-color: #232834;
    }}

    /* ---------- Delete Confirmation Dialog ---------- */
    QDialog#DeleteConfirmDialog {{
        background-color: {BG_CHROME};
        color: {TEXT_PRIMARY};
    }}
    QLabel#deleteBadge {{
        background: {SEM_ROSE_BG};
        border: 1px solid {SEM_ROSE_BORDER};
        border-radius: 10px;
    }}
    QLabel#deleteBadge[dangerActive="true"] {{
        background: {SEM_DANGER_FILL};
        border: 1px solid {SEM_DANGER_HOVER};
    }}
    QLabel#deleteTitle {{
        color: {TEXT_PRIMARY};
        font-size: 16px;
        font-weight: 600;
    }}
    QLabel#deleteSubtitle {{
        color: {TEXT_SECONDARY};
        font-size: 12px;
    }}
    QLabel#deleteSubtitle[dangerActive="true"] {{
        color: {SEM_ROSE};
        font-weight: 500;
    }}
    QFrame#deleteSummaryCard {{
        background: {BG_ELEVATED};
        border: 1px solid {BORDER_CONTROL};
        border-radius: 10px;
    }}
    QFrame#deleteCardDivider {{
        background: {BORDER_HAIRLINE};
        max-height: 1px;
        min-height: 1px;
    }}
    QLabel#deleteMetricLabel {{
        color: {TEXT_MUTED};
        font-size: 11px;
        font-weight: 500;
    }}
    QLabel#deleteMetricValue {{
        color: {TEXT_PRIMARY};
        font-family: "Menlo", Monaco;
        font-size: 16px;
        font-weight: 700;
    }}
    QLabel#deleteMetricValueGreen {{
        color: {SEM_GREEN};
        font-family: "Menlo", Monaco;
        font-size: 16px;
        font-weight: 700;
    }}
    QLabel#deleteMetaKey {{
        color: {TEXT_MUTED};
        font-size: 12px;
    }}
    QLabel#deleteMetaVal {{
        color: {TEXT_SECONDARY};
        font-size: 12px;
    }}
    QPushButton#disclosureBtn {{
        background: transparent;
        color: {TEXT_SECONDARY};
        border: 1px solid {BORDER_HAIRLINE};
        border-radius: 6px;
        padding: 4px 10px;
        font-size: 12px;
        font-weight: 500;
        text-align: left;
    }}
    QPushButton#disclosureBtn:hover {{
        background: {BG_ELEVATED};
        color: {TEXT_PRIMARY};
        border-color: {BORDER_CONTROL};
    }}
    QPlainTextEdit#deleteFileList {{
        background: {BG_STAGE};
        color: {TEXT_SECONDARY};
        border: 1px solid {BORDER_HAIRLINE};
        border-radius: 8px;
        padding: 8px 10px;
        font-family: "Menlo", Monaco;
        font-size: 11px;
        selection-background-color: {ACCENT_BLUE};
    }}
    QFrame#permanentCard {{
        background: {BG_PANEL};
        border: 1px solid {BORDER_HAIRLINE};
        border-radius: 8px;
    }}
    QFrame#permanentCard[dangerActive="true"] {{
        background: {SEM_ROSE_BG};
        border: 1px solid {SEM_ROSE_BORDER};
    }}
    QLabel#permanentHint {{
        color: {TEXT_MUTED};
        font-size: 11px;
    }}
    QLabel#permanentHint[dangerActive="true"] {{
        color: #FCA5A5;
    }}
    QPushButton#confirmDeleteBtn {{
        background: {SEM_DANGER_FILL};
        color: #FFFFFF;
        border: 1px solid {SEM_DANGER_HOVER};
        border-radius: 7px;
        padding: 6px 18px;
        min-height: 22px;
        font-size: 12px;
        font-weight: 600;
    }}
    QPushButton#confirmDeleteBtn:hover {{
        background: {SEM_DANGER_HOVER};
        border-color: #F87171;
    }}
    QPushButton#confirmDeleteBtn:pressed {{
        background: {SEM_DANGER_PRESSED};
    }}
    QPushButton#confirmDeleteBtn[permanentAction="true"] {{
        background: {SEM_DANGER_PRESSED};
        border: 1px solid #F87171;
        color: #FFFFFF;
    }}
    QPushButton#confirmDeleteBtn[permanentAction="true"]:hover {{
        background: {SEM_DANGER_FILL};
    }}

    QPushButton#ghostBtn {{
        background: transparent;
        color: {TEXT_SECONDARY};
        border: 1px solid {BORDER_CONTROL};
    }}
    QPushButton#ghostBtn:hover {{
        background: {BG_HOVER};
        color: {TEXT_PRIMARY};
        border-color: {BORDER_STRONG};
    }}
    QPushButton#ghostBtn:pressed {{
        background: {BG_ACTIVE};
    }}
    QPushButton#ghostBtn:disabled {{
        background: transparent;
        color: {TEXT_DISABLED};
        border-color: #1E212B;
    }}

    QPushButton#subtleBtn {{
        background: transparent;
        color: {TEXT_SECONDARY};
        border: 1px solid transparent;
        padding: 4px 9px;
    }}
    QPushButton#subtleBtn:hover {{
        background: {BG_ELEVATED};
        color: {TEXT_PRIMARY};
        border-color: {BORDER_HAIRLINE};
    }}
    QPushButton#subtleBtn:disabled {{
        color: {TEXT_DISABLED};
    }}

    QPushButton#playBtn {{
        background: {BG_ELEVATED};
        border: 1px solid {BORDER_CONTROL};
        border-radius: 15px;
        padding: 0px;
        min-height: 0px;
    }}
    QPushButton#playBtn:hover {{
        background: {ACCENT_BLUE};
        border-color: {ACCENT_BLUE_HOVER};
    }}

    /* ---------- Checkboxes (Crisp Custom Retina Indicators) ---------- */
    QCheckBox {{
        color: {TEXT_SECONDARY};
        spacing: 7px;
        font-size: 12px;
    }}
    QCheckBox:hover {{
        color: {TEXT_PRIMARY};
    }}
    QCheckBox#permanentOpt {{
        color: {TEXT_SECONDARY};
        font-weight: 500;
    }}
    QCheckBox#permanentOpt:hover {{
        color: {TEXT_PRIMARY};
    }}
    QCheckBox#permanentOpt[dangerActive="true"] {{
        color: #FCA5A5;
        font-weight: 600;
    }}
    QCheckBox::indicator {{
        width: 15px;
        height: 15px;
        image: url("{chk_off}");
    }}
    QCheckBox::indicator:checked {{
        image: url("{chk_on}");
    }}
    QCheckBox#permanentOpt::indicator:checked {{
        image: url("{chk_danger_on}");
    }}
    QCheckBox::indicator:disabled {{
        image: url("{chk_dis}");
    }}

    /* ---------- Sliders ---------- */
    QSlider::groove:horizontal {{
        height: 4px;
        border-radius: 2px;
        background: {BORDER_CONTROL};
    }}
    QSlider::sub-page:horizontal {{
        background: {ACCENT_BLUE_HOVER};
        border-radius: 2px;
    }}
    QSlider::add-page:horizontal {{
        background: {BORDER_CONTROL};
        border-radius: 2px;
    }}
    QSlider::handle:horizontal {{
        width: 14px;
        height: 14px;
        margin: -5px 0;
        border-radius: 7px;
        background: #F8FAFC;
        border: 2px solid {ACCENT_BLUE};
    }}
    QSlider::handle:horizontal:hover {{
        background: #FFFFFF;
        border-color: {ACCENT_BLUE_TEXT};
    }}

    QSlider#videoTimeline::groove:horizontal {{
        height: 5px;
        background: #252A36;
        border-radius: 2px;
    }}
    QSlider#videoTimeline::sub-page:horizontal {{
        background: {ACCENT_BLUE_HOVER};
        border-radius: 2px;
    }}
    QSlider#videoTimeline::handle:horizontal {{
        width: 12px;
        height: 12px;
        margin: -4px 0;
        border-radius: 6px;
        background: #FFFFFF;
        border: 2px solid {ACCENT_BLUE};
    }}

    /* ---------- Left Workspace: Flush Metrics Strip & Tree ---------- */
    QFrame#resultPanel {{
        background: {BG_PANEL};
        border: none;
        border-right: 1px solid {BORDER_HAIRLINE};
    }}
    QFrame#statsStrip {{
        background: {BG_CHROME};
        border: none;
        border-bottom: 1px solid {BORDER_HAIRLINE};
    }}
    QFrame#statCard {{
        background: transparent;
        border: none;
        border-right: 1px solid {BORDER_HAIRLINE};
    }}
    QFrame#statCard[last="true"] {{
        border-right: none;
    }}
    QLabel#statTitle {{
        color: {TEXT_MUTED};
        font-size: 11px;
        font-weight: 500;
    }}
    QLabel#statValue {{
        font-family: "Menlo", Monaco, ".AppleSystemUIFont";
        font-size: 16px;
        font-weight: 700;
    }}
    QFrame#filterBar {{
        background: {BG_PANEL};
        border: none;
        border-bottom: 1px solid {BORDER_HAIRLINE};
    }}
    QFrame#feedbackStrip {{
        background: #12151C;
        border: none;
        border-bottom: 1px solid {BORDER_HAIRLINE};
    }}
    QLabel#panelTitle {{
        color: {TEXT_PRIMARY};
        font-size: 13px;
        font-weight: 600;
    }}
    QLabel#resultCount {{
        color: {TEXT_MUTED};
        font-family: "Menlo", Monaco;
        font-size: 11px;
    }}

    QTreeWidget {{
        background: {BG_PANEL};
        color: {TEXT_PRIMARY};
        border: none;
        outline: none;
        alternate-background-color: {BG_PANEL};
        selection-background-color: transparent;
        show-decoration-selected: 1;
    }}
    QTreeWidget::item {{
        height: 34px;
        padding: 0px;
        border: none;
    }}
    QTreeWidget::indicator {{
        width: 15px;
        height: 15px;
    }}
    QTreeWidget::indicator:unchecked {{
        image: url("{t_off}");
    }}
    QTreeWidget::indicator:checked {{
        image: url("{t_on}");
    }}
    QTreeWidget::branch {{
        background: transparent;
    }}
    QTreeWidget::branch:has-children:!has-siblings:closed,
    QTreeWidget::branch:closed:has-children:has-siblings {{
        image: url("{br_closed}");
    }}
    QTreeWidget::branch:open:has-children:!has-siblings,
    QTreeWidget::branch:open:has-children:has-siblings {{
        image: url("{br_open}");
    }}
    QHeaderView {{
        background: {BG_CHROME};
        border: none;
    }}
    QHeaderView::section {{
        background: {BG_CHROME};
        color: {TEXT_MUTED};
        border: none;
        border-bottom: 1px solid {BORDER_HAIRLINE};
        padding: 7px 10px;
        font-size: 11px;
        font-weight: 600;
    }}

    /* ---------- Right Workspace: Darkroom Screening Stage ---------- */
    QTabWidget#detailTabs::pane {{
        border: none;
        background: {BG_STAGE};
    }}
    QTabWidget#detailTabs::tab-bar {{
        alignment: left;
    }}
    QTabBar {{
        background: {BG_CHROME};
        border-bottom: 1px solid {BORDER_HAIRLINE};
    }}
    QTabBar::tab {{
        background: transparent;
        color: {TEXT_MUTED};
        border: none;
        border-bottom: 2px solid transparent;
        padding: 11px 18px;
        margin-right: 2px;
        font-size: 12px;
        font-weight: 600;
    }}
    QTabBar::tab:selected {{
        color: {TEXT_PRIMARY};
        border-bottom-color: {ACCENT_BLUE_HOVER};
    }}
    QTabBar::tab:hover:!selected {{
        color: {TEXT_PRIMARY};
        background: #181B23;
    }}

    QFrame#previewPanel {{
        background: {BG_STAGE};
        border: none;
    }}
    QLabel#previewArea {{
        background: {BG_STAGE};
        border: none;
        color: {TEXT_MUTED};
        font-size: 13px;
    }}
    QFrame#videoPaneCard {{
        background: #101217;
        border: 1px solid {BORDER_HAIRLINE};
        border-radius: 8px;
    }}
    QLabel#videoFrame {{
        background: #050608;
        color: {TEXT_MUTED};
        border: none;
        border-radius: 5px;
        min-height: 120px;
    }}
    QLabel#videoName {{
        color: {TEXT_PRIMARY};
        font-size: 12px;
        font-weight: 600;
        background: transparent;
        padding: 1px 2px;
    }}
    QLabel#videoMetaBadge {{
        color: {TEXT_SECONDARY};
        background: {BG_ELEVATED};
        border: 1px solid {BORDER_HAIRLINE};
        border-radius: 4px;
        padding: 1px 5px;
        font-family: "Menlo", Monaco;
        font-size: 10px;
    }}
    QFrame#compareStageBar {{
        background: {BG_CHROME};
        border: 1px solid {BORDER_HAIRLINE};
        border-radius: 7px;
    }}
    QPushButton#segBtn {{
        background: transparent;
        color: {TEXT_SECONDARY};
        border: 1px solid transparent;
        border-radius: 5px;
        padding: 2px 7px;
        min-height: 18px;
        font-size: 11px;
        font-weight: 500;
    }}
    QPushButton#segBtn:hover {{
        background: {BG_HOVER};
        color: {TEXT_PRIMARY};
    }}
    QPushButton#segBtn:checked {{
        background: {ACCENT_BLUE_SOFT};
        color: {ACCENT_BLUE_TEXT};
        border-color: #254B82;
        font-weight: 600;
    }}
    QLabel#layoutHint {{
        color: {TEXT_MUTED};
        font-size: 11px;
    }}
    QLabel#videoTime {{
        color: {TEXT_SECONDARY};
        font-family: "Menlo", Monaco;
        font-size: 11px;
    }}
    QLabel#matchRangeLabel {{
        color: {SEM_GREEN};
        background: {SEM_GREEN_BG};
        border: 1px solid {SEM_GREEN_BORDER};
        border-radius: 7px;
        padding: 7px 10px;
        font-size: 12px;
    }}
    QFrame#inspectorFooter {{
        background: {BG_CHROME};
        border: none;
        border-top: 1px solid {BORDER_HAIRLINE};
    }}
    QLabel#previewInfo {{
        color: {TEXT_SECONDARY};
        font-size: 11px;
    }}

    QFrame#logPanel {{
        background: {BG_STAGE};
        border: none;
    }}
    QTextEdit#logView {{
        background: {BG_STAGE};
        color: {TEXT_SECONDARY};
        border: none;
        padding: 8px;
        font-family: "Menlo", Monaco;
        font-size: 12px;
    }}

    /* ---------- Bottom Action & Status Bar ---------- */
    QFrame#actionBar {{
        background: {BG_CHROME};
        border: none;
        border-top: 1px solid {BORDER_HAIRLINE};
    }}
    QLabel#phaseLabel {{
        color: {TEXT_PRIMARY};
        font-size: 12px;
        font-weight: 600;
    }}
    QLabel#scanCount {{
        color: {TEXT_MUTED};
        font-family: "Menlo", Monaco;
        font-size: 11px;
    }}
    QProgressBar {{
        border: none;
        background: {BORDER_HAIRLINE};
        border-radius: 2px;
    }}
    QProgressBar::chunk {{
        background: {ACCENT_BLUE_HOVER};
        border-radius: 2px;
    }}
    QLabel#selectionSummary {{
        color: {SEM_GREEN};
        background: {SEM_GREEN_BG};
        border: 1px solid {SEM_GREEN_BORDER};
        border-radius: 6px;
        padding: 6px 12px;
        font-size: 12px;
        font-weight: 500;
    }}

    /* ---------- Splitters, Scrollbars, Menus, Tooltips ---------- */
    QSplitter::handle {{
        background: {BORDER_HAIRLINE};
    }}
    QSplitter::handle:horizontal {{
        width: 1px;
    }}
    QSplitter::handle:vertical {{
        height: 1px;
    }}
    QSplitter#videoPairSplitter::handle:horizontal,
    QSplitter#videoStackSplitter::handle:vertical,
    QSplitter#compareSplitter::handle:horizontal,
    QSplitter#compareSplitter::handle:vertical {{
        background: transparent;
    }}
    QSplitter#compareSplitter::handle:horizontal:hover,
    QSplitter#compareSplitter::handle:vertical:hover {{
        background: {BORDER_STRONG};
        border-radius: 2px;
    }}

    QScrollBar:vertical {{
        background: transparent;
        width: 8px;
        margin: 2px 1px 2px 1px;
    }}
    QScrollBar::handle:vertical {{
        background: #2C313E;
        border-radius: 4px;
        min-height: 28px;
    }}
    QScrollBar::handle:vertical:hover {{
        background: #42495C;
    }}
    QScrollBar:horizontal {{
        background: transparent;
        height: 8px;
        margin: 1px 2px 1px 2px;
    }}
    QScrollBar::handle:horizontal {{
        background: #2C313E;
        border-radius: 4px;
        min-width: 28px;
    }}
    QScrollBar::handle:horizontal:hover {{
        background: #42495C;
    }}
    QScrollBar::add-line, QScrollBar::sub-line,
    QScrollBar::add-page, QScrollBar::sub-page {{
        background: transparent;
        width: 0px;
        height: 0px;
    }}

    QToolTip {{
        background: {BG_ELEVATED};
        color: {TEXT_PRIMARY};
        border: 1px solid {BORDER_STRONG};
        border-radius: 6px;
        padding: 6px 9px;
        font-size: 12px;
    }}
    QMenu {{
        background: {BG_ELEVATED};
        color: {TEXT_PRIMARY};
        border: 1px solid {BORDER_STRONG};
        border-radius: 8px;
        padding: 5px;
    }}
    QMenu::item {{
        padding: 6px 16px;
        border-radius: 5px;
        font-size: 12px;
    }}
    QMenu::item:selected {{
        background: {ACCENT_BLUE};
        color: #FFFFFF;
    }}
    QMenu::separator {{
        height: 1px;
        background: {BORDER_HAIRLINE};
        margin: 4px 8px;
    }}
    QTreeWidget:focus, QCheckBox:focus, QSlider:focus {{
        outline: none;
    }}
    QPushButton:focus {{
        outline: none;
        border-color: {ACCENT_BLUE_HOVER};
    }}
    QComboBox:focus, QLineEdit:focus {{
        outline: none;
    }}
    """
