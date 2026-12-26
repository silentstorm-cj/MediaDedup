"""Custom item delegate for the MediaDedup duplicate group tree.

Paints calibrated group header bands with semantic pill badges, crisp inline
'保留' badges on kept items (without modifying underlying item text so tests
and data contracts stay intact), media-type micro-icons, and middle-elided
paths.
"""
from __future__ import annotations

from PyQt5.QtCore import QRect, QRectF, QSize, Qt
from PyQt5.QtGui import QColor, QFont, QFontMetrics, QPainter, QPen
from PyQt5.QtWidgets import QStyle, QStyledItemDelegate

from ui.icons import make_icon_pixmap
from ui.theme import (
    ACCENT_BLUE_HOVER, BG_ELEVATED, BG_HOVER, BG_PANEL, BORDER_HAIRLINE,
    SEM_AMBER, SEM_AMBER_BG, SEM_AMBER_BORDER, SEM_GREEN, SEM_GREEN_BG,
    SEM_GREEN_BORDER, SEM_ROSE, TAG_STYLE, TEXT_MUTED, TEXT_PRIMARY,
    TEXT_SECONDARY,
)

KEEP_PREFIX = "◆ 保留 · "


class DuplicateTreeDelegate(QStyledItemDelegate):
    """High-craft darkroom renderer for group headers and media rows."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._mono_font = QFont("Menlo")
        self._mono_font.setPointSize(10)
        self._pill_font = QFont(".AppleSystemUIFont")
        self._pill_font.setPointSize(11)
        self._pill_font.setWeight(QFont.DemiBold)

    def sizeHint(self, option, index):
        sh = super().sizeHint(option, index)
        is_group = not index.parent().isValid()
        return QSize(sh.width(), 38 if is_group else 34)

    def paint(self, painter: QPainter, option, index):
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing, True)
        painter.setRenderHint(QPainter.TextAntialiasing, True)

        is_group = not index.parent().isValid()
        col = index.column()
        rect = option.rect
        selected = bool(option.state & QStyle.State_Selected)
        hovered = bool(option.state & QStyle.State_MouseOver)

        # ---- Row background ----
        if is_group:
            bg = "#1D2638" if selected else ("#1E222C" if hovered else "#181B23")
            painter.fillRect(rect, QColor(bg))
            # Top structural hairline separating groups
            painter.setPen(QPen(QColor(BORDER_HAIRLINE), 1))
            painter.drawLine(rect.left(), rect.top(), rect.right(), rect.top())
        else:
            checked = index.sibling(index.row(), 0).data(Qt.CheckStateRole) == Qt.Checked
            if selected:
                bg = "#1A2B45"
            elif checked:
                bg = "#201619"
            elif hovered:
                bg = "#1B1F29"
            else:
                bg = BG_PANEL
            painter.fillRect(rect, QColor(bg))
            # Crisp 2px active accent indicator on selected child row (col 0 only)
            if selected and col == 0:
                painter.fillRect(QRect(0, rect.top() + 3, 2, rect.height() - 6),
                                 QColor(ACCENT_BLUE_HOVER))

        # ---- Column rendering ----
        if is_group:
            self._paint_group_cell(painter, option, index, col, rect)
        else:
            self._paint_child_cell(painter, option, index, col, rect, selected)

        painter.restore()

    def _paint_group_cell(self, painter: QPainter, option, index, col: int, rect: QRect):
        idx0 = index.sibling(index.row(), 0)
        kind = str(idx0.data(Qt.UserRole + 2) or "")
        deletable = bool(idx0.data(Qt.UserRole + 3))
        fg, pbg, pborder, short_label = TAG_STYLE.get(
            kind, (TEXT_PRIMARY, BG_ELEVATED, BORDER_HAIRLINE, "重复分组"))

        if col == 0:
            x = rect.left() + 4
            cy = rect.center().y()
            # Colored type pill
            painter.setFont(self._pill_font)
            fm_pill = QFontMetrics(self._pill_font)
            pill_w = fm_pill.horizontalAdvance(short_label) + 16
            pill_h = 20
            pill_rect = QRectF(x, cy - pill_h / 2, pill_w, pill_h)
            painter.setPen(QPen(QColor(pborder), 1.0))
            painter.setBrush(QColor(pbg))
            painter.drawRoundedRect(pill_rect, 5.0, 5.0)
            painter.setPen(QColor(fg))
            painter.drawText(pill_rect, Qt.AlignCenter, short_label)
            x += int(pill_w) + 8

            # Member count (clamped cleanly inside column 0 rect)
            model = index.model()
            n_children = model.rowCount(idx0) if model else 0
            count_txt = f"{n_children} 个文件"
            f = QFont(option.font)
            f.setWeight(QFont.DemiBold)
            f.setPointSize(12)
            painter.setFont(f)
            painter.setPen(QColor(TEXT_PRIMARY))
            fm_cnt = QFontMetrics(f)
            avail_cnt = rect.right() - x - 6
            if avail_cnt > 24:
                shown_cnt = fm_cnt.elidedText(count_txt, Qt.ElideRight, avail_cnt)
                cnt_w = fm_cnt.horizontalAdvance(shown_cnt)
                painter.drawText(QRect(x, rect.top(), min(cnt_w + 4, avail_cnt), rect.height()),
                                 Qt.AlignVCenter | Qt.AlignLeft, shown_cnt)
                x += cnt_w + 8

            # Protection pill for non-deletable groups
            if not deletable:
                raw = str(idx0.data(Qt.DisplayRole) or "")
                badge = "人工复核" if "人工处理" in raw else "勿自动删"
                painter.setFont(self._pill_font)
                bw = fm_pill.horizontalAdvance(badge) + 12
                if x + bw + 4 <= rect.right():
                    brect = QRectF(x, cy - 9, bw, 18)
                    painter.setPen(QPen(QColor(SEM_AMBER_BORDER), 1.0))
                    painter.setBrush(QColor(SEM_AMBER_BG))
                    painter.drawRoundedRect(brect, 4.0, 4.0)
                    painter.setPen(QColor(SEM_AMBER))
                    painter.drawText(brect, Qt.AlignCenter, badge)

        elif col == 1:
            txt = str(index.data(Qt.DisplayRole) or "")
            painter.setFont(self._mono_font)
            painter.setPen(QColor(SEM_GREEN if deletable and txt != "—" else TEXT_MUTED))
            painter.drawText(rect.adjusted(6, 0, -10, 0),
                             Qt.AlignVCenter | Qt.AlignRight, txt)

        elif col == 3:
            txt = str(index.data(Qt.DisplayRole) or "")
            if txt:
                f = QFont(option.font)
                f.setPointSize(11)
                painter.setFont(f)
                painter.setPen(QColor(TEXT_MUTED))
                elided = QFontMetrics(f).elidedText(txt, Qt.ElideRight,
                                                    max(10, rect.width() - 14))
                painter.drawText(rect.adjusted(6, 0, -8, 0),
                                 Qt.AlignVCenter | Qt.AlignLeft, elided)

    def _paint_child_cell(self, painter: QPainter, option, index, col: int,
                          rect: QRect, selected: bool):
        idx0 = index.sibling(index.row(), 0)
        checked = idx0.data(Qt.CheckStateRole) == Qt.Checked

        if col == 0:
            x = rect.left() + 4
            cy = rect.center().y()

            # Only render checkbox for deletable groups (UserRole+3 on parent)
            parent_deletable = bool(index.parent().data(Qt.UserRole + 3))
            check_data = idx0.data(Qt.CheckStateRole)
            if parent_deletable and check_data is not None:
                style = option.widget.style() if option.widget else None
                check_rect = QRect(x, cy - 8, 16, 16)
                if style is not None:
                    opt = type(option)(option)
                    opt.rect = check_rect
                    opt.state &= ~(QStyle.State_On | QStyle.State_Off | QStyle.State_NoChange)
                    opt.state |= QStyle.State_On if checked else QStyle.State_Off
                    style.drawPrimitive(QStyle.PE_IndicatorItemViewItemCheck, opt,
                                        painter, option.widget)
                x += 22
            else:
                # Subtle indent alignment for protected (non-deletable) rows
                x += 6

            # Media type micro-icon
            media_type = str(idx0.data(Qt.UserRole + 8) or "")
            icon_name = "image" if media_type == "image" else "video"
            icon_color = SEM_ROSE if checked else (TEXT_PRIMARY if selected else TEXT_MUTED)
            pm = make_icon_pixmap(icon_name, icon_color, 14)
            painter.drawPixmap(x, cy - 7, pm)
            x += 20

            raw = str(index.data(Qt.DisplayRole) or "")
            is_kept = raw.startswith(KEEP_PREFIX)
            display_name = raw[len(KEEP_PREFIX):] if is_kept else raw

            if is_kept:
                painter.setFont(self._pill_font)
                fm_pill = QFontMetrics(self._pill_font)
                tag_txt = "保留"
                tw = fm_pill.horizontalAdvance(tag_txt) + 12
                trect = QRectF(x, cy - 9, tw, 18)
                painter.setPen(QPen(QColor(SEM_GREEN_BORDER), 1.0))
                painter.setBrush(QColor(SEM_GREEN_BG))
                painter.drawRoundedRect(trect, 4.0, 4.0)
                painter.setPen(QColor(SEM_GREEN))
                painter.drawText(trect, Qt.AlignCenter, tag_txt)
                x += int(tw) + 7

            f = QFont(option.font)
            f.setPointSize(12)
            if is_kept or selected:
                f.setWeight(QFont.Medium)
            painter.setFont(f)
            text_color = (
                "#FCA5A5" if checked else
                ("#FFFFFF" if selected else
                 (TEXT_PRIMARY if is_kept else "#D1D6E0"))
            )
            painter.setPen(QColor(text_color))
            avail = max(20, rect.right() - x - 8)
            elided = QFontMetrics(f).elidedText(display_name, Qt.ElideMiddle, avail)
            painter.drawText(QRect(x, rect.top(), avail, rect.height()),
                             Qt.AlignVCenter | Qt.AlignLeft, elided)

        elif col == 1:
            txt = str(index.data(Qt.DisplayRole) or "")
            painter.setFont(self._mono_font)
            painter.setPen(QColor(TEXT_SECONDARY if not checked else "#FCA5A5"))
            painter.drawText(rect.adjusted(6, 0, -10, 0),
                             Qt.AlignVCenter | Qt.AlignRight, txt)

        elif col == 2:
            txt = str(index.data(Qt.DisplayRole) or "")
            # Compact YYYY-MM-DD HH:MM fits cleanly without clipping seconds
            if len(txt) == 19 and txt[10] == " " and txt[16] == ":":
                txt = txt[:16]
            painter.setFont(self._mono_font)
            meta_color = (
                "#C7A3A8" if checked else
                ("#B2C5E0" if selected else TEXT_MUTED)
            )
            painter.setPen(QColor(meta_color))
            painter.drawText(rect.adjusted(6, 0, -6, 0),
                             Qt.AlignVCenter | Qt.AlignLeft, txt)

        elif col == 3:
            txt = str(index.data(Qt.DisplayRole) or "")
            f = QFont(option.font)
            f.setPointSize(11)
            painter.setFont(f)
            meta_color = (
                "#C7A3A8" if checked else
                ("#B2C5E0" if selected else TEXT_MUTED)
            )
            painter.setPen(QColor(meta_color))
            elided = QFontMetrics(f).elidedText(txt, Qt.ElideMiddle,
                                                max(16, rect.width() - 14))
            painter.drawText(rect.adjusted(6, 0, -8, 0),
                             Qt.AlignVCenter | Qt.AlignLeft, elided)

    def editorEvent(self, event, model, option, index):
        # Ensure checkbox click aligns with our painted checkbox rect on col 0
        if (index.column() == 0 and index.parent().isValid()
                and bool(index.parent().data(Qt.UserRole + 3))
                and index.data(Qt.CheckStateRole) is not None):
            from PyQt5.QtCore import QEvent
            if event.type() == QEvent.MouseButtonRelease and event.button() == Qt.LeftButton:
                cy = option.rect.center().y()
                hit = QRect(option.rect.left() + 2, cy - 10, 20, 20)
                if hit.contains(event.pos()):
                    cur = index.data(Qt.CheckStateRole)
                    nxt = Qt.Unchecked if cur == Qt.Checked else Qt.Checked
                    return model.setData(index, nxt, Qt.CheckStateRole)
        return super().editorEvent(event, model, option, index)
