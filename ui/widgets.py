"""通用界面组件：内联横条、空态卡片、删除确认面板。

把原来散落在 QMessageBox / 空白树区的状态表达收敛成可复用控件。
所有文案为中文，不走系统原生弹窗，避免浅色系统下与深色主界面割裂。
"""
from __future__ import annotations

from PyQt5.QtCore import Qt, pyqtSignal
from PyQt5.QtGui import QColor, QFont, QPainter, QPixmap
from PyQt5.QtWidgets import (
    QCheckBox, QDialog, QFrame, QHBoxLayout, QLabel, QPushButton,
    QSizePolicy, QVBoxLayout, QWidget, QPlainTextEdit,
)

from core.scanner import format_size

# 语义色（与 _apply_style 中的 token 一致）
C_INFO = "#7DC5FF"
C_INFO_BG = "#163044"
C_WARN = "#F5BE72"
C_WARN_BG = "#382D1B"
C_ERROR = "#FFA69B"
C_ERROR_BG = "#3B2522"
C_OK = "#85DBA8"
C_OK_BG = "#183A29"


class Banner(QFrame):
    """内联横条：错误 / 参数已变更 / 删除回执。可关闭，可带一个动作按钮。"""

    actionClicked = pyqtSignal()

    def __init__(self, parent=None, kind="info", closable=True):
        super().__init__(parent)
        self.kind = kind
        palettes = {
            "info": (C_INFO, C_INFO_BG, "#1E4A5E"),
            "warn": (C_WARN, C_WARN_BG, "#7A5A24"),
            "error": (C_ERROR, C_ERROR_BG, "#B4342A"),
            "ok": (C_OK, C_OK_BG, "#1E7A52"),
        }
        accent, bg, border = palettes.get(kind, palettes["info"])
        self.setStyleSheet(
            f"QFrame#Banner {{ background:{bg}; border:1px solid {border};"
            f" border-radius:8px; }}"
            f" QLabel {{ color:{accent}; background:transparent; border:none; }}"
            f" QPushButton {{ background:transparent; color:{accent};"
            f" border:1px solid {border}; padding:3px 10px; border-radius:5px; }}"
            f" QPushButton:hover {{ background:#1B3A5B; }}")
        self.setObjectName("Banner")
        self.setMinimumHeight(38)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(12, 4, 8, 4)
        lay.setSpacing(10)
        self.label = QLabel("")
        self.label.setWordWrap(True)
        self.label.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        lay.addWidget(self.label, stretch=1)
        self.action_btn = QPushButton("")
        self.action_btn.setVisible(False)
        self.action_btn.clicked.connect(self.actionClicked.emit)
        lay.addWidget(self.action_btn)
        self.close_btn = QPushButton("关闭")
        self.close_btn.setFixedWidth(26)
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
    """树区的空态占位卡片：区分「还没扫描 / 扫完没重复 / 已取消 / 出错」。"""

    primaryClicked = pyqtSignal()
    secondaryClicked = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("EmptyState")
        self.setStyleSheet(
            "QWidget#EmptyState { background:#14222C; border:1px dashed #3B5464;"
            " border-radius:10px; }"
            " QLabel { background:transparent; border:none; }")
        lay = QVBoxLayout(self)
        lay.setAlignment(Qt.AlignCenter)
        lay.setSpacing(10)
        self.icon = QLabel()
        self.icon.setAlignment(Qt.AlignCenter)
        self.icon.setFixedSize(48, 48)
        lay.addWidget(self.icon)
        self.title = QLabel("")
        self.title.setAlignment(Qt.AlignCenter)
        f = QFont()
        f.setPointSize(16)
        f.setBold(True)
        self.title.setFont(f)
        self.title.setStyleSheet("color:#F1F6FA;")
        lay.addWidget(self.title)
        self.desc = QLabel("")
        self.desc.setAlignment(Qt.AlignCenter)
        self.desc.setWordWrap(True)
        self.desc.setMaximumWidth(440)
        self.desc.setStyleSheet("color:#AFC2CF; font-size:12px;")
        lay.addWidget(self.desc)
        row = QHBoxLayout()
        row.setAlignment(Qt.AlignCenter)
        row.setSpacing(10)
        self.primary = QPushButton("")
        self.primary.setObjectName("primaryBtn")
        self.primary.clicked.connect(self.primaryClicked.emit)
        self.secondary = QPushButton("")
        self.secondary.setObjectName("ghostBtn")
        self.secondary.clicked.connect(self.secondaryClicked.emit)
        row.addWidget(self.primary)
        row.addWidget(self.secondary)
        lay.addLayout(row)
        self.set_icon("info")

    def set_icon(self, kind):
        colors = {"info": "#5DAEF8", "ok": C_OK, "warn": C_WARN, "error": C_ERROR}
        c = QColor(colors.get(kind, colors["info"]))
        pm = QPixmap(48, 48)
        pm.fill(Qt.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(c.red(), c.green(), c.blue(), 38))
        p.drawEllipse(3, 3, 42, 42)
        p.setBrush(c)
        if kind == "ok":
            p.drawEllipse(19, 19, 10, 10)
        elif kind in ("warn", "error"):
            p.drawRoundedRect(21, 12, 6, 22, 3, 3)
            p.drawEllipse(21, 37, 6, 6)
        else:
            p.drawEllipse(21, 12, 6, 6)
            p.drawRoundedRect(21, 22, 6, 20, 3, 3)
        p.end()
        self.icon.setPixmap(pm)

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
        self.setWindowTitle("确认删除")
        self.setModal(True)
        self.setMinimumWidth(560)
        self._permanent = False
        self._confirmed = False
        freed = sum(sizes)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(24, 22, 24, 20)
        lay.setSpacing(12)

        title = QLabel(f"移入废纸篓 {len(paths)} 个文件")
        self.title = title
        f = QFont()
        f.setPointSize(17)
        f.setBold(True)
        title.setFont(f)
        title.setStyleSheet("color:#F1F6FA;")
        lay.addWidget(title)

        freed_lbl = QLabel(f"释放 {format_size(freed)}")
        freed_lbl.setStyleSheet(f"color:{C_OK}; font-size:15px; font-weight:bold;")
        lay.addWidget(freed_lbl)

        keep_txt = "、".join(keep_names[:3]) + ("…" if len(keep_names) > 3 else "")
        keep_lbl = QLabel(
            f"涉及 {len(keep_names)} 个分组，每组保留 1 份：{keep_txt or '（见清单）'}")
        keep_lbl.setWordWrap(True)
        lay.addWidget(keep_lbl)
        root_lbl = QLabel(f"位置：{root_dir}")
        root_lbl.setStyleSheet("color:#AFC2CF; font-size:11px;")
        root_lbl.setWordWrap(True)
        lay.addWidget(root_lbl)

        self.detail = QPlainTextEdit("\n".join(paths))
        self.detail.setReadOnly(True)
        self.detail.setMinimumHeight(150)
        self.detail.setVisible(False)
        lay.addWidget(self.detail)
        toggle = QPushButton("查看完整清单")
        toggle.setObjectName("ghostBtn")

        def _toggle():
            v = not self.detail.isVisible()
            self.detail.setVisible(v)
            toggle.setText("收起清单" if v else "查看完整清单")
            self.adjustSize()
        toggle.clicked.connect(_toggle)
        lay.addWidget(toggle)

        self.perm = QCheckBox("永久删除，不进废纸篓（不可恢复）")
        self.perm.setObjectName("permanentOpt")
        self.perm.setChecked(False)
        if not trash_available:
            self.perm.setChecked(True)
            self.perm.setEnabled(False)
            self.perm.setText("废纸篓不可用 — 本次将永久删除（不可恢复）")
            self._permanent = True
        self.perm.stateChanged.connect(self._on_perm)
        lay.addWidget(self.perm)

        btns = QHBoxLayout()
        btns.addStretch(1)
        self.cancel = QPushButton("取消")
        self.cancel.setObjectName("ghostBtn")
        self.cancel.setDefault(True)
        self.cancel.clicked.connect(self.reject)
        self.ok = QPushButton(f"移入废纸篓 {len(paths)} 个")
        self._count = len(paths)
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
        self.perm.setStyleSheet(
            "QCheckBox { color:#FFA69B; padding:6px; }"
            if on else "")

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
