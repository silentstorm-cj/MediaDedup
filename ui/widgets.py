"""通用界面组件：内联横条、空态引导视图、删除预演确认面板。

采用统一校准深色审片台视觉语言（ui.theme + ui.icons），不依赖系统原生弹窗，
确保在 macOS 浅色/深色系统设置下都保持一致的高对比度与清晰层级。
"""
from __future__ import annotations

from PyQt5.QtCore import QSize, Qt, pyqtSignal
from PyQt5.QtGui import QFont
from PyQt5.QtWidgets import (
    QCheckBox, QDialog, QFrame, QHBoxLayout, QLabel, QPlainTextEdit,
    QPushButton, QSizePolicy, QVBoxLayout, QWidget,
)

from core.scanner import format_size
from ui.icons import make_empty_art, make_icon, make_icon_pixmap
from ui.theme import (
    ACCENT_BLUE_TEXT, BG_CHROME, BG_ELEVATED, BG_PANEL, BG_STAGE,
    BORDER_CONTROL, BORDER_HAIRLINE, SEM_AMBER, SEM_AMBER_BG, SEM_AMBER_BORDER,
    SEM_GREEN, SEM_GREEN_BG, SEM_GREEN_BORDER, SEM_ROSE, SEM_ROSE_BG,
    SEM_ROSE_BORDER, TEXT_MUTED, TEXT_PRIMARY, TEXT_SECONDARY,
)

# 兼容导出语义色常量
C_INFO = ACCENT_BLUE_TEXT
C_INFO_BG = "#152540"
C_WARN = SEM_AMBER
C_WARN_BG = SEM_AMBER_BG
C_ERROR = SEM_ROSE
C_ERROR_BG = SEM_ROSE_BG
C_OK = SEM_GREEN
C_OK_BG = SEM_GREEN_BG


class Banner(QFrame):
    """内联横条：错误 / 参数已变更 / 删除回执。可关闭，可带一个动作按钮。"""

    actionClicked = pyqtSignal()

    def __init__(self, parent=None, kind="info", closable=True):
        super().__init__(parent)
        self.kind = kind
        palettes = {
            "info": (C_INFO, C_INFO_BG, "#254B82"),
            "warn": (C_WARN, C_WARN_BG, SEM_AMBER_BORDER),
            "error": (C_ERROR, C_ERROR_BG, SEM_ROSE_BORDER),
            "ok": (C_OK, C_OK_BG, SEM_GREEN_BORDER),
        }
        accent, bg, border = palettes.get(kind, palettes["info"])
        self.setObjectName("Banner")
        self.setStyleSheet(
            f"QFrame#Banner {{ background:{bg}; border:1px solid {border};"
            f" border-radius:8px; }}"
            f" QLabel {{ color:{accent}; background:transparent; border:none; }}"
            f" QPushButton {{ background:transparent; color:{accent};"
            f" border:1px solid {border}; padding:3px 10px; border-radius:5px;"
            f" font-size:12px; }}"
            f" QPushButton:hover {{ background:rgba(255,255,255,0.08); }}")
        self.setMinimumHeight(38)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(12, 5, 8, 5)
        lay.setSpacing(10)
        self.label = QLabel("")
        self.label.setWordWrap(True)
        self.label.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        lay.addWidget(self.label, stretch=1)
        self.action_btn = QPushButton("")
        self.action_btn.setVisible(False)
        self.action_btn.clicked.connect(self.actionClicked.emit)
        lay.addWidget(self.action_btn)
        self.close_btn = QPushButton("")
        self.close_btn.setIcon(make_icon("clear", accent, 12))
        self.close_btn.setIconSize(QSize(12, 12))
        self.close_btn.setToolTip("关闭提示")
        self.close_btn.setFixedSize(26, 26)
        self.close_btn.setVisible(closable)
        self.close_btn.clicked.connect(self.hide)
        lay.addWidget(self.close_btn)

    def show_message(self, text, action_text="", closable=True):
        self.label.setText(text)
        self.label.setToolTip(text)
        self.action_btn.setText(action_text)
        self.action_btn.setVisible(bool(action_text))
        self.close_btn.setVisible(closable)
        self.show()


class EmptyState(QWidget):
    """列表区的空态引导视图：区分「尚未扫描 / 未发现重复 / 筛选无结果 / 出错」。"""

    primaryClicked = pyqtSignal()
    secondaryClicked = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("EmptyState")
        self.setStyleSheet(
            f"QWidget#EmptyState {{ background:{BG_PANEL}; border:none; }}"
            f" QLabel {{ background:transparent; border:none; }}")
        lay = QVBoxLayout(self)
        lay.setAlignment(Qt.AlignCenter)
        lay.setContentsMargins(32, 32, 32, 32)
        lay.setSpacing(12)

        self.icon = QLabel()
        self.icon.setAlignment(Qt.AlignCenter)
        self.icon.setFixedSize(56, 56)
        lay.addWidget(self.icon, 0, Qt.AlignCenter)

        self.title = QLabel("")
        self.title.setAlignment(Qt.AlignCenter)
        f = QFont()
        f.setPointSize(15)
        f.setWeight(QFont.DemiBold)
        self.title.setFont(f)
        self.title.setStyleSheet(f"color:{TEXT_PRIMARY};")
        lay.addWidget(self.title)

        self.desc = QLabel("")
        self.desc.setAlignment(Qt.AlignCenter)
        self.desc.setWordWrap(True)
        self.desc.setMaximumWidth(380)
        self.desc.setStyleSheet(f"color:{TEXT_SECONDARY}; font-size:12px; line-height:1.5;")
        lay.addWidget(self.desc, 0, Qt.AlignCenter)

        lay.addSpacing(4)
        row = QHBoxLayout()
        row.setAlignment(Qt.AlignCenter)
        row.setSpacing(10)
        self.primary = QPushButton("")
        self.primary.setObjectName("primaryBtn")
        self.primary.setMinimumWidth(116)
        self.primary.clicked.connect(self.primaryClicked.emit)
        self.secondary = QPushButton("")
        self.secondary.setObjectName("ghostBtn")
        self.secondary.clicked.connect(self.secondaryClicked.emit)
        row.addWidget(self.primary)
        row.addWidget(self.secondary)
        lay.addLayout(row)
        self.set_icon("info")

    def set_icon(self, kind):
        self.icon.setPixmap(make_empty_art(kind, 56))

    def configure(self, title, desc, primary="", secondary="", kind="info",
                  primary_enabled=True, secondary_enabled=True):
        self.set_icon(kind)
        self.title.setText(title)
        self.desc.setText(desc)
        self.primary.setText(primary)
        self.primary.setVisible(bool(primary))
        self.primary.setEnabled(primary_enabled)
        self.secondary.setText(secondary)
        self.secondary.setVisible(bool(secondary))
        self.secondary.setEnabled(secondary_enabled)


class DeleteConfirmDialog(QDialog):
    """删除确认面板：暗房语义分层预演「删几个 / 释放多少 / 保留什么」，默认移入废纸篓。"""

    def __init__(self, parent, paths, sizes, keep_names, root_dir,
                 trash_available=True):
        super().__init__(parent)
        self.setObjectName("DeleteConfirmDialog")
        self.setWindowTitle("确认清理副本")
        self.setModal(True)
        self.setMinimumWidth(540)
        self.setMaximumWidth(640)
        self.setAttribute(Qt.WA_StyledBackground, True)
        self._permanent = False
        self._confirmed = False
        self._count = len(paths)
        self._trash_available = bool(trash_available)
        freed = sum(sizes)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(22, 20, 22, 18)
        lay.setSpacing(14)

        # ---- Header ----
        head_row = QHBoxLayout()
        head_row.setSpacing(12)
        self._badge_lbl = QLabel()
        self._badge_lbl.setObjectName("deleteBadge")
        self._badge_lbl.setFixedSize(40, 40)
        self._badge_lbl.setAlignment(Qt.AlignCenter)
        head_row.addWidget(self._badge_lbl, 0, Qt.AlignTop)

        title_col = QVBoxLayout()
        title_col.setSpacing(3)
        self.title = QLabel(f"移入废纸篓（{len(paths)} 个副本）")
        self.title.setObjectName("deleteTitle")
        title_col.addWidget(self.title)

        self._subtitle = QLabel("文件将移入 macOS 废纸篓，随时可恢复 · 每组至少保留 1 份原件")
        self._subtitle.setObjectName("deleteSubtitle")
        self._subtitle.setWordWrap(True)
        title_col.addWidget(self._subtitle)
        head_row.addLayout(title_col, 1)
        lay.addLayout(head_row)

        # ---- Structured Summary Card ----
        summary = QFrame()
        summary.setObjectName("deleteSummaryCard")
        slay = QVBoxLayout(summary)
        slay.setContentsMargins(16, 13, 16, 13)
        slay.setSpacing(10)

        metrics_row = QHBoxLayout()
        metrics_row.setSpacing(16)

        left_m = QVBoxLayout()
        left_m.setSpacing(2)
        m1_k = QLabel("待清理副本")
        m1_k.setObjectName("deleteMetricLabel")
        m1_v = QLabel(f"{len(paths)} 个文件")
        m1_v.setObjectName("deleteMetricValue")
        left_m.addWidget(m1_k)
        left_m.addWidget(m1_v)

        right_m = QVBoxLayout()
        right_m.setSpacing(2)
        m2_k = QLabel("预计释放空间")
        m2_k.setObjectName("deleteMetricLabel")
        m2_k.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        m2_v = QLabel(format_size(freed))
        m2_v.setObjectName("deleteMetricValueGreen")
        m2_v.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        right_m.addWidget(m2_k)
        right_m.addWidget(m2_v)

        metrics_row.addLayout(left_m, 1)
        metrics_row.addLayout(right_m, 1)
        slay.addLayout(metrics_row)

        card_div = QFrame()
        card_div.setObjectName("deleteCardDivider")
        slay.addWidget(card_div)

        keep_txt = "、".join(keep_names[:3]) + (
            f" 等 {len(keep_names)} 组" if len(keep_names) > 3 else "")
        keep_row = QHBoxLayout()
        keep_row.setSpacing(8)
        k_key = QLabel("已保留原件")
        k_key.setObjectName("deleteMetaKey")
        k_key.setFixedWidth(68)
        k_val = QLabel(keep_txt or "（见完整清单）")
        k_val.setObjectName("deleteMetaVal")
        k_val.setWordWrap(True)
        keep_row.addWidget(k_key, 0, Qt.AlignTop)
        keep_row.addWidget(k_val, 1)
        slay.addLayout(keep_row)

        dir_row = QHBoxLayout()
        dir_row.setSpacing(8)
        d_key = QLabel("扫描目录")
        d_key.setObjectName("deleteMetaKey")
        d_key.setFixedWidth(68)
        root_text = root_dir or "当前目录"
        d_val = QLabel(root_text)
        d_val.setObjectName("deleteMetaVal")
        d_val.setToolTip(root_text)
        d_val.setWordWrap(True)
        dir_row.addWidget(d_key, 0, Qt.AlignTop)
        dir_row.addWidget(d_val, 1)
        slay.addLayout(dir_row)
        lay.addWidget(summary)

        # ---- Disclosure Toggle (ABOVE list so it expands downward cleanly) ----
        toggle_row = QHBoxLayout()
        toggle_row.setContentsMargins(0, 0, 0, 0)
        self._toggle_btn = QPushButton(f"查看待清理文件清单（{len(paths)} 项）")
        self._toggle_btn.setObjectName("disclosureBtn")
        self._toggle_btn.setIcon(make_icon("chevron_right", TEXT_SECONDARY, 12))
        self._toggle_btn.setIconSize(QSize(12, 12))
        toggle_row.addWidget(self._toggle_btn)
        toggle_row.addStretch(1)
        lay.addLayout(toggle_row)

        import os
        lines = []
        norm_root = os.path.normpath(root_dir) if root_dir else ""
        for p, sz in zip(paths, sizes):
            name = os.path.basename(p)
            folder = os.path.dirname(p)
            rel_dir = folder
            if norm_root:
                try:
                    cand = os.path.relpath(folder, norm_root)
                    if not cand.startswith(".."):
                        rel_dir = "" if cand == "." else cand + "/"
                except ValueError:
                    pass
            sz_txt = format_size(sz) if sz else "—"
            if rel_dir:
                lines.append(f"{name}  ({sz_txt})  ·  {rel_dir}")
            else:
                lines.append(f"{name}  ({sz_txt})")

        self.detail = QPlainTextEdit("\n".join(lines))
        self.detail.setObjectName("deleteFileList")
        self.detail.setReadOnly(True)
        self.detail.setLineWrapMode(QPlainTextEdit.NoWrap)
        self.detail.setMinimumHeight(130)
        self.detail.setMaximumHeight(210)
        self.detail.setVisible(False)
        lay.addWidget(self.detail)

        def _toggle():
            v = not self.detail.isVisible()
            self.detail.setVisible(v)
            self._toggle_btn.setIcon(
                make_icon("chevron_down" if v else "chevron_right", TEXT_SECONDARY, 12))
            self._toggle_btn.setText(
                f"收起文件清单（{len(paths)} 项）" if v
                else f"查看待清理文件清单（{len(paths)} 项）")
            self.adjustSize()

        self._toggle_btn.clicked.connect(_toggle)

        # ---- Permanent Delete Escalation Card ----
        self._perm_card = QFrame()
        self._perm_card.setObjectName("permanentCard")
        p_lay = QVBoxLayout(self._perm_card)
        p_lay.setContentsMargins(12, 9, 12, 9)
        p_lay.setSpacing(3)

        self.perm = QCheckBox("永久删除，不移入废纸篓")
        self.perm.setObjectName("permanentOpt")
        self.perm.setChecked(False)
        self._perm_hint = QLabel("勾选后将直接从磁盘抹除，无法在废纸篓恢复，并需要再次确认。")
        self._perm_hint.setObjectName("permanentHint")
        self._perm_hint.setWordWrap(True)

        if not trash_available:
            self.perm.setChecked(True)
            self.perm.setEnabled(False)
            self.perm.setText("废纸篓不可用 — 本次将永久删除（不可恢复）")
            self._permanent = True

        self.perm.stateChanged.connect(self._on_perm)
        p_lay.addWidget(self.perm)
        p_lay.addWidget(self._perm_hint)
        lay.addWidget(self._perm_card)

        # ---- Footer Actions ----
        divider = QFrame()
        divider.setObjectName("deleteCardDivider")
        lay.addWidget(divider)

        btns = QHBoxLayout()
        btns.setSpacing(10)
        btns.addStretch(1)
        self.cancel = QPushButton("取消")
        self.cancel.setObjectName("ghostBtn")
        self.cancel.setMinimumWidth(84)
        self.cancel.setFixedHeight(34)
        self.cancel.setAutoDefault(True)
        self.cancel.setDefault(True)
        self.cancel.clicked.connect(self.reject)

        self.ok = QPushButton(f"移入废纸篓 {len(paths)} 个")
        self.ok.setObjectName("confirmDeleteBtn")
        self.ok.setIcon(make_icon("trash", "#FFFFFF", 13))
        self.ok.setIconSize(QSize(13, 13))
        self.ok.setMinimumWidth(136)
        self.ok.setFixedHeight(34)
        self.ok.setAutoDefault(False)
        self.ok.clicked.connect(self._accept)
        btns.addWidget(self.cancel)
        btns.addWidget(self.ok)
        lay.addLayout(btns)

        self.cancel.setFocus()
        self._apply_permanent_style(self._permanent)

    @staticmethod
    def _repolish(widget):
        widget.style().unpolish(widget)
        widget.style().polish(widget)

    def _on_perm(self, _state):
        self._permanent = self.perm.isChecked()
        self._apply_permanent_style(self._permanent)

    def _apply_permanent_style(self, on: bool):
        action = "永久删除" if on else "移入废纸篓"
        self.title.setText(f"{action}（{self._count} 个副本）")
        self._subtitle.setText(
            "警告：文件将直接从磁盘永久抹除，跳过废纸篓且不可恢复"
            if on else
            "文件将移入 macOS 废纸篓，随时可恢复 · 每组至少保留 1 份原件"
        )
        self.ok.setText(f"{action} {self._count} 个")
        self.ok.setIcon(make_icon("alert" if on else "trash", "#FFFFFF", 13))
        self.ok.setProperty("permanentAction", on)

        for w in (self._badge_lbl, self._subtitle, self._perm_card,
                  self.perm, self._perm_hint):
            w.setProperty("dangerActive", on)
            self._repolish(w)
        self._repolish(self.ok)

        if on:
            self._badge_lbl.setPixmap(make_icon_pixmap("alert", "#FFFFFF", 20))
        else:
            self._badge_lbl.setPixmap(make_icon_pixmap("trash", SEM_ROSE, 19))

    def _accept(self):
        # 永久删除需要第二次确认；移入废纸篓一次即可
        if self._permanent and not self._confirmed:
            from PyQt5.QtWidgets import QMessageBox
            box = QMessageBox(self)
            box.setWindowTitle("再次确认永久删除")
            box.setIconPixmap(make_empty_art("error", 40))
            box.setText(f"确定永久删除这 {self._count} 个文件吗？")
            box.setInformativeText("此操作不可逆，文件不会进入废纸篓。")
            yes = box.addButton("确定永久删除", QMessageBox.AcceptRole)
            yes.setObjectName("confirmDeleteBtn")
            self._repolish(yes)
            no = box.addButton("返回", QMessageBox.RejectRole)
            no.setObjectName("ghostBtn")
            self._repolish(no)
            box.setDefaultButton(no)
            box.exec_()
            if box.clickedButton() is not yes:
                return
            self._confirmed = True
        self.accept()

    def permanent(self):
        return self._permanent
