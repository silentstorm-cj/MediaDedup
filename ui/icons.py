"""HiDPI vector iconography and QSS indicator asset generator.

Draws every icon via antialiased QPainter / QPainterPath at 2x Retina scale
so there is zero QtSvg packaging risk in PyInstaller and zero fallback to
Unicode glyphs or broken macOS dark-mode checkbox/arrow indicators.
"""
from __future__ import annotations

import os
import tempfile
from functools import lru_cache

from PyQt5.QtCore import QPointF, QRectF, Qt
from PyQt5.QtGui import (
    QBrush, QColor, QIcon, QLinearGradient, QPainter, QPainterPath, QPen,
    QPixmap, QPolygonF,
)

from ui.theme import (
    ACCENT_BLUE, ACCENT_BLUE_HOVER, BG_STAGE, BORDER_STRONG, SEM_GREEN,
    TEXT_MUTED, TEXT_PRIMARY, TEXT_SECONDARY,
)

_ASSET_VERSION = "v3"


def _canvas(size: int, dpr: float = 2.0) -> tuple[QPixmap, QPainter]:
    px = int(round(size * dpr))
    pm = QPixmap(px, px)
    pm.setDevicePixelRatio(dpr)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing, True)
    p.setRenderHint(QPainter.SmoothPixmapTransform, True)
    return pm, p


def _stroke_pen(color: str, width: float = 1.6) -> QPen:
    pen = QPen(QColor(color), width, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
    return pen


def make_brand_pixmap(size: int = 26) -> QPixmap:
    """Draw the MediaDedup studio mark: overlapping frames resolving into one."""
    pm, p = _canvas(size)
    s = float(size)
    # Dark obsidian squircle plate
    bg = QLinearGradient(0, 0, s, s)
    bg.setColorAt(0.0, QColor("#1F2636"))
    bg.setColorAt(1.0, QColor("#11141C"))
    p.setPen(QPen(QColor("#333D52"), 1.0))
    p.setBrush(QBrush(bg))
    p.drawRoundedRect(QRectF(0.8, 0.8, s - 1.6, s - 1.6), s * 0.24, s * 0.24)

    # Back ghost duplicate frame (muted slate)
    p.setPen(QPen(QColor("#5C6C87"), max(1.1, s * 0.055)))
    p.setBrush(QColor(92, 108, 135, 36))
    p.drawRoundedRect(QRectF(s * 0.20, s * 0.19, s * 0.44, s * 0.44), s * 0.10, s * 0.10)

    # Front verified primary frame (luminous studio blue gradient)
    fg = QLinearGradient(s * 0.36, s * 0.34, s * 0.82, s * 0.82)
    fg.setColorAt(0.0, QColor("#3B82F6"))
    fg.setColorAt(1.0, QColor("#1D4ED8"))
    p.setPen(QPen(QColor("#93C5FD"), max(1.0, s * 0.04)))
    p.setBrush(QBrush(fg))
    p.drawRoundedRect(QRectF(s * 0.36, s * 0.36, s * 0.45, s * 0.45), s * 0.10, s * 0.10)

    # Crisp emerald check inside front frame
    p.setPen(QPen(QColor("#ECFDF5"), max(1.3, s * 0.075), Qt.SolidLine,
                  Qt.RoundCap, Qt.RoundJoin))
    p.drawLine(QPointF(s * 0.48, s * 0.59), QPointF(s * 0.56, s * 0.67))
    p.drawLine(QPointF(s * 0.56, s * 0.67), QPointF(s * 0.70, s * 0.51))
    p.end()
    return pm


@lru_cache(maxsize=128)
def make_icon_pixmap(name: str, color: str = TEXT_SECONDARY, size: int = 16) -> QPixmap:
    """Render a crisp 2x vector icon onto a QPixmap."""
    pm, p = _canvas(size)
    s = float(size)
    p.setPen(_stroke_pen(color, max(1.4, s * 0.10)))
    p.setBrush(Qt.NoBrush)

    if name == "folder":
        path = QPainterPath()
        path.moveTo(s * 0.14, s * 0.28)
        path.lineTo(s * 0.38, s * 0.28)
        path.lineTo(s * 0.47, s * 0.38)
        path.lineTo(s * 0.86, s * 0.38)
        path.lineTo(s * 0.86, s * 0.78)
        path.lineTo(s * 0.14, s * 0.78)
        path.closeSubpath()
        p.drawPath(path)

    elif name == "scan":
        # Viewfinder corners + center focus
        m, ln = s * 0.16, s * 0.22
        for (x0, y0, dx, dy) in (
            (m, m, ln, ln), (s - m, m, -ln, ln),
            (m, s - m, ln, -ln), (s - m, s - m, -ln, -ln),
        ):
            p.drawLine(QPointF(x0, y0), QPointF(x0 + dx, y0))
            p.drawLine(QPointF(x0, y0), QPointF(x0, y0 + dy))
        p.drawLine(QPointF(s * 0.26, s * 0.50), QPointF(s * 0.74, s * 0.50))

    elif name == "stop":
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(color))
        p.drawRoundedRect(QRectF(s * 0.25, s * 0.25, s * 0.50, s * 0.50), s * 0.10, s * 0.10)

    elif name == "clear":
        # Crisp X inside subtle circle or clean broom/x
        p.drawLine(QPointF(s * 0.24, s * 0.24), QPointF(s * 0.76, s * 0.76))
        p.drawLine(QPointF(s * 0.76, s * 0.24), QPointF(s * 0.24, s * 0.76))

    elif name == "play":
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(color))
        poly = QPolygonF([
            QPointF(s * 0.32, s * 0.20),
            QPointF(s * 0.80, s * 0.50),
            QPointF(s * 0.32, s * 0.80),
        ])
        p.drawPolygon(poly)

    elif name == "pause":
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(color))
        p.drawRoundedRect(QRectF(s * 0.26, s * 0.22, s * 0.17, s * 0.56), s * 0.05, s * 0.05)
        p.drawRoundedRect(QRectF(s * 0.57, s * 0.22, s * 0.17, s * 0.56), s * 0.05, s * 0.05)

    elif name == "trash":
        p.drawLine(QPointF(s * 0.18, s * 0.28), QPointF(s * 0.82, s * 0.28))
        p.drawLine(QPointF(s * 0.38, s * 0.18), QPointF(s * 0.62, s * 0.18))
        p.drawRoundedRect(QRectF(s * 0.26, s * 0.28, s * 0.48, s * 0.56), s * 0.07, s * 0.07)
        p.drawLine(QPointF(s * 0.42, s * 0.42), QPointF(s * 0.42, s * 0.70))
        p.drawLine(QPointF(s * 0.58, s * 0.42), QPointF(s * 0.58, s * 0.70))

    elif name == "checklist":
        p.drawRoundedRect(QRectF(s * 0.16, s * 0.18, s * 0.68, s * 0.64), s * 0.10, s * 0.10)
        p.drawLine(QPointF(s * 0.32, s * 0.50), QPointF(s * 0.45, s * 0.63))
        p.drawLine(QPointF(s * 0.45, s * 0.63), QPointF(s * 0.69, s * 0.38))

    elif name == "export":
        p.drawLine(QPointF(s * 0.50, s * 0.18), QPointF(s * 0.50, s * 0.62))
        p.drawLine(QPointF(s * 0.33, s * 0.35), QPointF(s * 0.50, s * 0.18))
        p.drawLine(QPointF(s * 0.67, s * 0.35), QPointF(s * 0.50, s * 0.18))
        path = QPainterPath()
        path.moveTo(s * 0.20, s * 0.58)
        path.lineTo(s * 0.20, s * 0.80)
        path.lineTo(s * 0.80, s * 0.80)
        path.lineTo(s * 0.80, s * 0.58)
        p.drawPath(path)

    elif name == "unlink":
        # Two separated frames / split mark
        p.drawRoundedRect(QRectF(s * 0.14, s * 0.28, s * 0.30, s * 0.44), s * 0.08, s * 0.08)
        p.drawRoundedRect(QRectF(s * 0.56, s * 0.28, s * 0.30, s * 0.44), s * 0.08, s * 0.08)
        p.drawLine(QPointF(s * 0.42, s * 0.80), QPointF(s * 0.58, s * 0.20))

    elif name == "search":
        p.drawEllipse(QRectF(s * 0.18, s * 0.18, s * 0.46, s * 0.46))
        p.drawLine(QPointF(s * 0.58, s * 0.58), QPointF(s * 0.82, s * 0.82))

    elif name == "external":
        path = QPainterPath()
        path.moveTo(s * 0.56, s * 0.20)
        path.lineTo(s * 0.82, s * 0.20)
        path.lineTo(s * 0.82, s * 0.46)
        p.drawPath(path)
        p.drawLine(QPointF(s * 0.46, s * 0.54), QPointF(s * 0.80, s * 0.20))
        box = QPainterPath()
        box.moveTo(s * 0.46, s * 0.24)
        box.lineTo(s * 0.20, s * 0.24)
        box.lineTo(s * 0.20, s * 0.80)
        box.lineTo(s * 0.76, s * 0.80)
        box.lineTo(s * 0.76, s * 0.56)
        p.drawPath(box)

    elif name == "image":
        p.drawRoundedRect(QRectF(s * 0.15, s * 0.20, s * 0.70, s * 0.60), s * 0.09, s * 0.09)
        p.drawEllipse(QRectF(s * 0.30, s * 0.33, s * 0.12, s * 0.12))
        path = QPainterPath()
        path.moveTo(s * 0.20, s * 0.74)
        path.lineTo(s * 0.44, s * 0.52)
        path.lineTo(s * 0.58, s * 0.64)
        path.lineTo(s * 0.72, s * 0.48)
        path.lineTo(s * 0.83, s * 0.66)
        p.drawPath(path)

    elif name == "video":
        p.drawRoundedRect(QRectF(s * 0.14, s * 0.24, s * 0.52, s * 0.52), s * 0.09, s * 0.09)
        poly = QPolygonF([
            QPointF(s * 0.66, s * 0.42),
            QPointF(s * 0.87, s * 0.30),
            QPointF(s * 0.87, s * 0.70),
            QPointF(s * 0.66, s * 0.58),
        ])
        p.drawPolygon(poly)

    elif name == "terminal":
        p.drawRoundedRect(QRectF(s * 0.14, s * 0.20, s * 0.72, s * 0.60), s * 0.09, s * 0.09)
        p.drawLine(QPointF(s * 0.28, s * 0.40), QPointF(s * 0.42, s * 0.50))
        p.drawLine(QPointF(s * 0.42, s * 0.50), QPointF(s * 0.28, s * 0.60))
        p.drawLine(QPointF(s * 0.49, s * 0.60), QPointF(s * 0.70, s * 0.60))

    elif name == "preview":
        p.drawRoundedRect(QRectF(s * 0.14, s * 0.20, s * 0.72, s * 0.60), s * 0.09, s * 0.09)
        p.drawLine(QPointF(s * 0.50, s * 0.22), QPointF(s * 0.50, s * 0.78))

    elif name == "layout_h":
        p.drawRoundedRect(QRectF(s * 0.14, s * 0.20, s * 0.72, s * 0.60), s * 0.09, s * 0.09)
        p.drawLine(QPointF(s * 0.50, s * 0.22), QPointF(s * 0.50, s * 0.78))

    elif name == "layout_v":
        p.drawRoundedRect(QRectF(s * 0.14, s * 0.20, s * 0.72, s * 0.60), s * 0.09, s * 0.09)
        p.drawLine(QPointF(s * 0.16, s * 0.50), QPointF(s * 0.84, s * 0.50))

    elif name == "jump_match":
        p.drawLine(QPointF(s * 0.22, s * 0.24), QPointF(s * 0.22, s * 0.76))
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(color))
        poly = QPolygonF([
            QPointF(s * 0.34, s * 0.24),
            QPointF(s * 0.82, s * 0.50),
            QPointF(s * 0.34, s * 0.76),
        ])
        p.drawPolygon(poly)

    elif name == "alert":
        path = QPainterPath()
        path.moveTo(s * 0.50, s * 0.16)
        path.lineTo(s * 0.86, s * 0.80)
        path.lineTo(s * 0.14, s * 0.80)
        path.closeSubpath()
        p.drawPath(path)
        p.drawLine(QPointF(s * 0.50, s * 0.38), QPointF(s * 0.50, s * 0.58))
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(color))
        p.drawEllipse(QRectF(s * 0.455, s * 0.65, s * 0.09, s * 0.09))

    elif name == "chevron_right":
        p.drawLine(QPointF(s * 0.36, s * 0.24), QPointF(s * 0.66, s * 0.50))
        p.drawLine(QPointF(s * 0.66, s * 0.50), QPointF(s * 0.36, s * 0.76))

    elif name == "chevron_down":
        p.drawLine(QPointF(s * 0.24, s * 0.36), QPointF(s * 0.50, s * 0.66))
        p.drawLine(QPointF(s * 0.50, s * 0.66), QPointF(s * 0.76, s * 0.36))

    p.end()
    return pm


def make_icon(name: str, color: str = TEXT_SECONDARY, size: int = 16) -> QIcon:
    return QIcon(make_icon_pixmap(name, color, size))


def make_empty_art(kind: str = "info", size: int = 56) -> QPixmap:
    """Geometric studio vector mark for EmptyState cards."""
    pm, p = _canvas(size)
    s = float(size)
    palettes = {
        "info": ("#3B82F6", "#16243B", "#263D63"),
        "ok": (SEM_GREEN, "#0F2921", "#1F5743"),
        "warn": ("#FBBF24", "#2B210F", "#5E4618"),
        "error": ("#F87171", "#2D1618", "#692D32"),
    }
    fg, bg, ring = palettes.get(kind, palettes["info"])

    # Soft studio rounded square badge
    p.setPen(QPen(QColor(ring), 1.2))
    p.setBrush(QColor(bg))
    p.drawRoundedRect(QRectF(2.0, 2.0, s - 4.0, s - 4.0), s * 0.26, s * 0.26)

    p.setPen(QPen(QColor(fg), 2.0, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
    p.setBrush(Qt.NoBrush)
    if kind == "info":
        # Two crisp overlapping media frames
        p.drawRoundedRect(QRectF(s * 0.22, s * 0.24, s * 0.36, s * 0.36), 5, 5)
        p.setBrush(QColor(bg))
        p.drawRoundedRect(QRectF(s * 0.42, s * 0.40, s * 0.36, s * 0.36), 5, 5)
    elif kind == "ok":
        # Crisp verified check inside shield/circle
        p.drawEllipse(QRectF(s * 0.24, s * 0.24, s * 0.52, s * 0.52))
        p.drawLine(QPointF(s * 0.38, s * 0.51), QPointF(s * 0.47, s * 0.60))
        p.drawLine(QPointF(s * 0.47, s * 0.60), QPointF(s * 0.64, s * 0.41))
    elif kind == "warn":
        # Filter funnel with slash
        path = QPainterPath()
        path.moveTo(s * 0.24, s * 0.30)
        path.lineTo(s * 0.76, s * 0.30)
        path.lineTo(s * 0.57, s * 0.54)
        path.lineTo(s * 0.57, s * 0.72)
        path.lineTo(s * 0.43, s * 0.66)
        path.lineTo(s * 0.43, s * 0.54)
        path.closeSubpath()
        p.drawPath(path)
    else:
        # Clean alert diamond/line
        p.drawLine(QPointF(s * 0.50, s * 0.30), QPointF(s * 0.50, s * 0.56))
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(fg))
        p.drawEllipse(QRectF(s * 0.46, s * 0.64, s * 0.08, s * 0.08))
    p.end()
    return pm


def ensure_qss_indicator_assets() -> dict[str, str]:
    """Generate HiDPI PNG indicator assets in a pure-ASCII temp directory.

    Qt5 on macOS fails to resolve QSS url(...) paths containing non-ASCII
    segments (e.g. iCloud folders with Chinese names). Writing tiny Retina PNGs
    into a deterministic pure-ASCII temp directory guarantees crisp rendering
    in both dev and PyInstaller frozen builds.
    """
    out_dir = os.path.join(tempfile.gettempdir(), f"mediadedup_qss_{_ASSET_VERSION}")
    os.makedirs(out_dir, exist_ok=True)
    paths = {
        "check_off": os.path.join(out_dir, "check_off.png"),
        "check_on": os.path.join(out_dir, "check_on.png"),
        "check_danger_on": os.path.join(out_dir, "check_danger_on.png"),
        "check_disabled": os.path.join(out_dir, "check_disabled.png"),
        "tree_check_off": os.path.join(out_dir, "tree_check_off.png"),
        "tree_check_on": os.path.join(out_dir, "tree_check_on.png"),
        "chevron_down": os.path.join(out_dir, "chevron_down.png"),
        "branch_closed": os.path.join(out_dir, "branch_closed.png"),
        "branch_open": os.path.join(out_dir, "branch_open.png"),
    }

    def _save_checkbox(path: str, checked: bool, disabled: bool = False,
                       accent: str = ACCENT_BLUE):
        pm, p = _canvas(16, 2.0)
        rect = QRectF(1.2, 1.2, 13.6, 13.6)
        if disabled:
            p.setPen(QPen(QColor("#282D3A"), 1.2))
            p.setBrush(QColor("#14171F"))
            p.drawRoundedRect(rect, 3.8, 3.8)
        elif checked:
            p.setPen(QPen(QColor(accent), 1.0))
            p.setBrush(QColor(accent))
            p.drawRoundedRect(rect, 3.8, 3.8)
            p.setPen(QPen(QColor("#FFFFFF"), 1.85, Qt.SolidLine,
                          Qt.RoundCap, Qt.RoundJoin))
            p.drawLine(QPointF(4.2, 8.2), QPointF(6.8, 10.8))
            p.drawLine(QPointF(6.8, 10.8), QPointF(11.8, 5.2))
        else:
            p.setPen(QPen(QColor(BORDER_STRONG), 1.35))
            p.setBrush(QColor(BG_STAGE))
            p.drawRoundedRect(rect, 3.8, 3.8)
        p.end()
        pm.save(path, "PNG")

    def _save_chevron(path: str, direction: str, color: str = TEXT_MUTED):
        pm, p = _canvas(14, 2.0)
        p.setPen(QPen(QColor(color), 1.65, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        if direction == "down":
            p.drawLine(QPointF(3.5, 5.2), QPointF(7.0, 9.0))
            p.drawLine(QPointF(7.0, 9.0), QPointF(10.5, 5.2))
        elif direction == "right":
            p.drawLine(QPointF(5.2, 3.5), QPointF(9.0, 7.0))
            p.drawLine(QPointF(9.0, 7.0), QPointF(5.2, 10.5))
        p.end()
        pm.save(path, "PNG")

    _save_checkbox(paths["check_off"], checked=False)
    _save_checkbox(paths["check_on"], checked=True, accent=ACCENT_BLUE_HOVER)
    _save_checkbox(paths["check_danger_on"], checked=True, accent="#DC2626")
    _save_checkbox(paths["check_disabled"], checked=False, disabled=True)
    _save_checkbox(paths["tree_check_off"], checked=False)
    _save_checkbox(paths["tree_check_on"], checked=True, accent="#DC2626")
    _save_chevron(paths["chevron_down"], "down", TEXT_SECONDARY)
    _save_chevron(paths["branch_closed"], "right", TEXT_MUTED)
    _save_chevron(paths["branch_open"], "down", TEXT_SECONDARY)

    return {k: v.replace("\\", "/") for k, v in paths.items()}
