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
    """删除确认面板：预演「删几个 / 释放多少 / 保留什么」，默认移入废纸篓。"""

    def __init__(self, parent, paths, sizes, keep_names, root_dir,
                 trash_available=True):
        super().__init__(parent)
        self.setObjectName("DeleteConfirmDialog")
        self.setWindowTitle("确认清理副本")
        self.setModal(True)
        self.setMinimumWidth(540)
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.setStyleSheet(
            f"QDialog#DeleteConfirmDialog {{ background:{BG_CHROME}; color:{TEXT_PRIMARY}; }}"
            f" QDialog#DeleteConfirmDialog QLabel {{ color:{TEXT_PRIMARY}; background:transparent; }}")
        self._permanent = False
        self._confirmed = False
        self._count = len(paths)
        freed = sum(sizes)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(24, 22, 24, 20)
        lay.setSpacing(14)

        # ---- Header ----
        head_row = QHBoxLayout()
        head_row.setSpacing(12)
        self._badge_lbl = QLabel()
        self._badge_lbl.setFixedSize(36, 36)
        self._badge_lbl.setAlignment(Qt.AlignCenter)
        head_row.addWidget(self._badge_lbl)

        title_col = QVBoxLayout()
        title_col.setSpacing(2)
        title = QLabel(f"移入废纸篓 {len(paths)} 个文件")
        self.title = title
        f = QFont()
        f.setPointSize(16)
        f.setWeight(QFont.DemiBold)
        title.setFont(f)
        title.setStyleSheet(f"color:{TEXT_PRIMARY};")
        title_col.addWidget(title)

        root_lbl = QLabel(f"扫描目录：{root_dir or '当前目录'}")
        root_lbl.setStyleSheet(f"color:{TEXT_MUTED}; font-size:11px;")
        root_lbl.setWordWrap(True)
        title_col.addWidget(root_lbl)
        head_row.addLayout(title_col, 1)
        lay.addLayout(head_row)

        # ---- Summary Panel ----
        summary = QFrame()
        summary.setStyleSheet(
            f"QFrame {{ background:{BG_PANEL}; border:1px solid {BORDER_HAIRLINE};"
            f" border-radius:8px; }}"
            f" QLabel {{ border:none; background:transparent; }}")
        slay = QVBoxLayout(summary)
        slay.setContentsMargins(14, 12, 14, 12)
        slay.setSpacing(6)

        top_metric = QHBoxLayout()
        m_cap = QLabel("预计释放磁盘空间")
        m_cap.setStyleSheet(f"color:{TEXT_SECONDARY}; font-size:12px;")
        freed_lbl = QLabel(format_size(freed))
        freed_lbl.setStyleSheet(
            f"color:{SEM_GREEN}; font-family:'Menlo',Monaco;"
            f" font-size:16px; font-weight:700;")
        top_metric.addWidget(m_cap)
        top_metric.addStretch(1)
        top_metric.addWidget(freed_lbl)
        slay.addLayout(top_metric)

        keep_txt = "、".join(keep_names[:3]) + ("…" if len(keep_names) > 3 else "")
        keep_lbl = QLabel(
            f"涉及 {len(keep_names)} 个分组，每组至少保留 1 份：{keep_txt or '（见清单）'}")
        keep_lbl.setWordWrap(True)
        keep_lbl.setStyleSheet(f"color:{TEXT_SECONDARY}; font-size:12px;")
        slay.addWidget(keep_lbl)
        lay.addWidget(summary)

        # ---- Expandable File List ----
        self.detail = QPlainTextEdit("\n".join(paths))
        self.detail.setReadOnly(True)
        self.detail.setMinimumHeight(140)
        self.detail.setMaximumHeight(220)
        self.detail.setStyleSheet(
            f"QPlainTextEdit {{ background:{BG_STAGE}; color:{TEXT_SECONDARY};"
            f" border:1px solid {BORDER_HAIRLINE}; border-radius:7px;"
            f" padding:8px; font-family:'Menlo',Monaco; font-size:11px; }}")
        self.detail.setVisible(False)
        lay.addWidget(self.detail)

        toggle_row = QHBoxLayout()
        toggle = QPushButton(f"查看完整文件清单（{len(paths)} 项）")
        toggle.setObjectName("subtleBtn")

        def _toggle():
            v = not self.detail.isVisible()
            self.detail.setVisible(v)
            toggle.setText("收起清单" if v else f"查看完整文件清单（{len(paths)} 项）")
            self.adjustSize()

        toggle.clicked.connect(_toggle)
        toggle_row.addWidget(toggle)
        toggle_row.addStretch(1)
        lay.addLayout(toggle_row)

        # ---- Permanent Option ----
        self.perm = QCheckBox("永久删除，不移入废纸篓（不可恢复）")
        self.perm.setObjectName("permanentOpt")
        self.perm.setChecked(False)
        if not trash_available:
            self.perm.setChecked(True)
            self.perm.setEnabled(False)
            self.perm.setText("废纸篓不可用 — 本次将永久删除（不可恢复）")
            self._permanent = True
        self.perm.stateChanged.connect(self._on_perm)
        lay.addWidget(self.perm)

        # ---- Footer Actions ----
        divider = QFrame()
        divider.setFixedHeight(1)
        divider.setStyleSheet(f"background:{BORDER_HAIRLINE};")
        lay.addWidget(divider)

        btns = QHBoxLayout()
        btns.setSpacing(10)
        btns.addStretch(1)
        self.cancel = QPushButton("取消")
        self.cancel.setObjectName("ghostBtn")
        self.cancel.setDefault(True)
        self.cancel.clicked.connect(self.reject)
        self.ok = QPushButton(f"移入废纸篓 {len(paths)} 个")
        self.ok.setObjectName("primaryBtn")
        self.ok.clicked.connect(self._accept)
        btns.addWidget(self.cancel)
        btns.addWidget(self.ok)
        lay.addLayout(btns)
        self.cancel.setFocus()
        self._apply_permanent_style(self._permanent)

    def _on_perm(self, _state):
        self._permanent = self.perm.isChecked()
        self._apply_permanent_style(self._permanent)

    def _apply_permanent_style(self, on):
        action = "永久删除" if on else "移入废纸篓"
        self.title.setText(f"{action} {self._count} 个文件")
        self.ok.setText(f"{action} {self._count} 个")
        self.ok.setProperty("permanentAction", on)
        self.ok.style().unpolish(self.ok)
        self.ok.style().polish(self.ok)
        if on:
            self._badge_lbl.setStyleSheet(
                f"background:{SEM_ROSE_BG}; border:1px solid {SEM_ROSE_BORDER}; border-radius:9px;")
            self._badge_lbl.setPixmap(make_icon_pixmap("trash", SEM_ROSE, 18))
            self.perm.setStyleSheet(
                f"QCheckBox {{ color:{SEM_ROSE}; background:{SEM_ROSE_BG};"
                f" border:1px solid {SEM_ROSE_BORDER}; border-radius:6px; padding:7px 10px; }}")
        else:
            self._badge_lbl.setStyleSheet(
                f"background:{BG_ELEVATED}; border:1px solid {BORDER_CONTROL}; border-radius:9px;")
            self._badge_lbl.setPixmap(make_icon_pixmap("trash", TEXT_SECONDARY, 18))
            self.perm.setStyleSheet("")

    def _accept(self):
        # 永久删除需要第二次确认；移入废纸篓一次即可
        if self._permanent and not self._confirmed:
            from PyQt5.QtWidgets import QMessageBox
            box = QMessageBox(self)
            box.setWindowTitle("再次确认")
            box.setText("这是不可逆操作，文件不会进入废纸篓。确定继续吗？")
            yes = box.addButton("确定永久删除", QMessageBox.AcceptRole)
            no = box.addButton("返回", QMessageBox.RejectRole)
            box.setDefaultButton(no)
            box.exec_()
            if box.clickedButton() is not yes:
                return
            self._confirmed = True
        self.accept()

    def permanent(self):
        return self._permanent
