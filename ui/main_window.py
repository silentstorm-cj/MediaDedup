"""界面层：MediaDedup 深色专业审片台主窗口（PyQt5）。

布局结构（无边框分层、1px 校准分割线，杜绝套盒感）：
    顶部主工具栏 —— 品牌标识、一体化路径命令栏、主扫描控制
    参数微条     —— 同源占比滑块、最小体积过滤、GPU 硬解与字幕 OCR 开关、解码通道徽标
    主体分栏     —— 左：内联统计带 + 筛选搜索 + 非重复反馈条 + 自定义绘制分组树/空态
                    右：深色审片台（大图/多路同步视频对照 + 匹配区间时间轴 + 元数据检视 / 运行日志）
    底部操作栏   —— 保留策略、选中副本、移入废纸篓、访达定位、导出清单、实时进度状态
"""
from __future__ import annotations

import os
import re
import sqlite3
import subprocess
import sys

from PyQt5.QtCore import QRectF, QSize, Qt, QSettings, QTimer
from PyQt5.QtGui import (
    QColor, QFont, QIcon, QImage, QKeySequence, QPainter, QPixmap,
)
from PyQt5.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QDialog, QFileDialog, QFrame,
    QHBoxLayout, QHeaderView, QLabel, QLineEdit, QMainWindow, QMenu,
    QMessageBox, QProgressBar, QPushButton, QShortcut, QSizePolicy, QSlider,
    QSplitter, QStackedWidget, QTabWidget, QTextEdit, QTreeWidget,
    QTreeWidgetItem, QVBoxLayout, QWidget,
)

from core.deduplicator import (
    DuplicateGroup, LABELS, POLICY_MANUAL, RETAIN_POLICIES, TAG_IMAGE_EXACT,
    TAG_IMAGE_SIMILAR, TAG_VIDEO_CONTAINED, TAG_VIDEO_EXACT, TAG_VIDEO_MERGE,
    TAG_VIDEO_OCR, TAG_VIDEO_REVIEW, TAG_VIDEO_SAME, TAG_VIDEO_SEGMENT,
    keep_reason, keep_strategy_index,
)
from core.feedback import canonical_pair, get_ignored_pairs
from core.group_feedback import split_group_by_ignored_pairs
from core.scanner import format_size
from ui import exporter
from ui.delegates import DuplicateTreeDelegate
from ui.icons import (
    ensure_qss_indicator_assets, make_brand_pixmap, make_icon,
    make_icon_pixmap,
)
from ui.theme import (
    LOG_COLORS, SEM_AMBER, SEM_CYAN, SEM_GREEN, SEM_ROSE, TAG_COLORS,
    TEXT_MUTED, TEXT_PRIMARY, TEXT_SECONDARY, build_stylesheet,
)
from ui.widgets import DeleteConfirmDialog, EmptyState
from ui.worker import ScanWorker


class MatchTimeline(QSlider):
    """审片时间轴：精准标出当前播放进度与指纹确认的共享匹配区间。"""

    def __init__(self, parent=None):
        super().__init__(Qt.Horizontal, parent)
        self.range_start = None
        self.range_end = None
        self._duration = 0
        self.setObjectName("videoTimeline")

    def set_match_range(self, start, end, duration):
        self.range_start, self.range_end = start, end
        self._duration = max(0, int(duration))
        self.update()

    def paintEvent(self, event):
        super().paintEvent(event)
        if not self._duration or self.range_start is None or self.range_end is None:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        groove = self.rect().adjusted(6, 0, -6, 0)
        cy = groove.center().y()
        width = max(1, groove.width())
        f0 = max(0.0, min(1.0, self.range_start / self._duration))
        f1 = max(0.0, min(1.0, self.range_end / self._duration))
        x0 = groove.left() + width * f0
        x1 = groove.left() + width * f1
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor(52, 211, 153, 185))
        painter.drawRoundedRect(QRectF(x0, cy - 2.5, max(4.0, x1 - x0), 5.0), 2.5, 2.5)
        # Re-paint the playhead thumb cleanly on top of the emerald match bar
        span = max(1, self.maximum() - self.minimum())
        pos_frac = max(0.0, min(1.0, (self.value() - self.minimum()) / span))
        hx = groove.left() + width * pos_frac
        painter.setBrush(QColor("#FFFFFF"))
        painter.setPen(QColor("#2563EB"))
        from PyQt5.QtGui import QPen
        painter.setPen(QPen(QColor("#2563EB"), 2.0))
        painter.drawEllipse(QRectF(hx - 6.0, cy - 6.0, 12.0, 12.0))
        painter.end()


def _v_divider():
    line = QFrame()
    line.setObjectName("ribbonDivider")
    line.setFixedWidth(1)
    line.setFixedHeight(16)
    return line


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("MediaDedup — 本地媒体查重工具")
        self.setWindowIcon(QIcon(make_brand_pixmap(64)))
        self.setMinimumSize(1024, 700)
        self.resize(1320, 840)
        self.setAcceptDrops(True)

        self.worker = None
        self._preview_source_pixmap = QPixmap()
        self._ocr_log_count = 0
        self.result = None
        self._unfiltered_groups = []
        self._all_detected_groups = []
        self._item_media = {}

        self._build_ui()
        self._apply_style()
        self._update_decode_label()
        self.hw_check.toggled.connect(lambda _checked=False: self._update_decode_label())

        # 记住上次扫描的根目录与高级开关
        self.settings = QSettings("local", "MediaDedup")
        last_root = self.settings.value("last_root", "", type=str)
        if last_root and os.path.isdir(last_root) and not self.path_edit.text():
            self.path_edit.setText(last_root)
            self.append_log(
                f"已载入上次扫描目录：{last_root}（指纹与比对结果会从索引复用）",
                "info")
        self.ocr_check.setChecked(self.settings.value("enable_ocr", False, type=bool))

        # 初始空态
        self.empty_state.configure(
            "尚未开始扫描",
            "选择或拖入素材文件夹后点击「开始扫描」（Ctrl+R），重复与相似分组将在此清晰呈现。",
            primary="开始扫描", kind="info")
        self.result_stack.setCurrentWidget(self.empty_state)

    # ================= 拖拽目录支持 =================
    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls():
            for url in event.mimeData().urls():
                if url.isLocalFile() and os.path.isdir(url.toLocalFile()):
                    event.acceptProposedAction()
                    return
        super().dragEnterEvent(event)

    def dropEvent(self, event):
        for url in event.mimeData().urls():
            if url.isLocalFile():
                local = url.toLocalFile()
                if os.path.isdir(local):
                    self.path_edit.setText(local)
                    self.append_log(f"已拖入扫描目录：{local}", "info")
                    event.acceptProposedAction()
                    return
        super().dropEvent(event)

    def _update_decode_label(self):
        """在参数微条右侧提示当前视频解码通道。"""
        try:
            from core.videopipe import available, toolbox_supported
            if not available():
                txt = "OpenCV 软解"
            elif self.hw_check.isChecked() and toolbox_supported():
                txt = "VideoToolbox GPU 硬解"
            else:
                txt = "ffmpeg 多线程软解"
        except Exception:
            txt = ""
        self.decode_label.setText(txt)

    # ================= UI 构建 =================
    def _build_ui(self):
        central = QWidget()
        central.setObjectName("centralRoot")
        self.setCentralWidget(central)
        root_layout = QVBoxLayout(central)
        root_layout.setContentsMargins(0, 0, 0, 0)
        root_layout.setSpacing(0)

        root_layout.addWidget(self._build_operation_area())
        root_layout.addWidget(self._build_param_ribbon())
        root_layout.addWidget(self._build_main_splitter(), stretch=1)
        root_layout.addWidget(self._build_bottom_area())

    def _build_operation_area(self):
        """顶栏（54px）：品牌标识、一体化路径命令栏、主扫描控制。"""
        header = QFrame()
        header.setObjectName("topHeader")
        header.setFixedHeight(56)
        layout = QHBoxLayout(header)
        layout.setContentsMargins(16, 8, 16, 8)
        layout.setSpacing(12)

        # ---- Brand Identity ----
        brand_row = QHBoxLayout()
        brand_row.setSpacing(8)
        logo = QLabel()
        logo.setPixmap(make_brand_pixmap(28))
        logo.setFixedSize(28, 28)
        brand_title = QLabel("MediaDedup")
        brand_title.setObjectName("brandTitle")
        brand_tag = QLabel("离线")
        brand_tag.setObjectName("brandSubtitle")
        brand_row.addWidget(logo)
        brand_row.addWidget(brand_title)
        brand_row.addWidget(brand_tag)
        layout.addLayout(brand_row)

        layout.addSpacing(4)

        # ---- Unified Path Command Pill ----
        path_pill = QFrame()
        path_pill.setObjectName("pathPill")
        path_pill.setFixedHeight(36)
        pill_lay = QHBoxLayout(path_pill)
        pill_lay.setContentsMargins(10, 0, 0, 0)
        pill_lay.setSpacing(6)

        folder_ico = QLabel()
        folder_ico.setPixmap(make_icon_pixmap("folder", TEXT_MUTED, 15))
        folder_ico.setFixedSize(16, 16)
        self.path_edit = QLineEdit()
        self.path_edit.setObjectName("pathInput")
        self.path_edit.setAccessibleName("扫描根目录")
        self.path_edit.setPlaceholderText("拖入、粘贴或选择要查重的媒体文件夹…")
        btn_choose = QPushButton("选择目录…")
        btn_choose.setObjectName("pathPickBtn")
        btn_choose.setFixedHeight(34)
        btn_choose.clicked.connect(self.on_choose_folder)

        pill_lay.addWidget(folder_ico)
        pill_lay.addWidget(self.path_edit, 1)
        pill_lay.addWidget(btn_choose)
        layout.addWidget(path_pill, 1)

        # ---- Primary Actions ----
        self.btn_start = QPushButton("开始扫描")
        self.btn_start.setObjectName("primaryBtn")
        self.btn_start.setIcon(make_icon("scan", "#FFFFFF", 14))
        self.btn_start.setIconSize(QSize(14, 14))
        self.btn_start.setFixedHeight(34)
        self.btn_start.setMinimumWidth(108)
        self.btn_start.setToolTip("开始扫描（Ctrl+R）")
        self.btn_start.setDefault(True)
        self.btn_start.clicked.connect(self.on_start)

        self.btn_stop = QPushButton("停止")
        self.btn_stop.setObjectName("dangerBtn")
        self.btn_stop.setIcon(make_icon("stop", SEM_ROSE, 12))
        self.btn_stop.setIconSize(QSize(12, 12))
        self.btn_stop.setFixedHeight(34)
        self.btn_stop.setToolTip("停止当前扫描（Esc）")
        self.btn_stop.clicked.connect(self.on_stop)
        self.btn_stop.setEnabled(False)

        self.btn_clear = QPushButton("清空")
        self.btn_clear.setObjectName("ghostBtn")
        self.btn_clear.setIcon(make_icon("clear", TEXT_SECONDARY, 12))
        self.btn_clear.setIconSize(QSize(12, 12))
        self.btn_clear.setFixedHeight(34)
        self.btn_clear.setToolTip("清空当前结果列表与预览")
        self.btn_clear.clicked.connect(self.on_clear)

        layout.addWidget(self.btn_start)
        layout.addWidget(self.btn_stop)
        layout.addWidget(self.btn_clear)

        # 独立快捷键，按钮文案动态变更时不失效
        self._sc_start = QShortcut(QKeySequence("Ctrl+R"), self, self.on_start)
        self._sc_stop = QShortcut(QKeySequence("Esc"), self, self.on_stop)
        return header

    def _build_param_ribbon(self):
        """紧凑参数微条（38px）：阈值、过滤体积、GPU/OCR 开关与解码通道。"""
        ribbon = QFrame()
        ribbon.setObjectName("paramRibbon")
        ribbon.setFixedHeight(38)
        lay = QHBoxLayout(ribbon)
        lay.setContentsMargins(16, 0, 16, 0)
        lay.setSpacing(10)

        self.sim_label = QLabel("同源占比")
        self.sim_label.setObjectName("fieldLabel")
        self.sim_value_label = QLabel("0.80")
        self.sim_value_label.setObjectName("monoValue")
        self.sim_value_label.setFixedWidth(34)
        self.sim_slider = QSlider(Qt.Horizontal)
        self.sim_slider.setRange(50, 100)
        self.sim_slider.setValue(80)
        self.sim_slider.setFixedWidth(132)
        self.sim_slider.setAccessibleName("视频同源占比阈值")
        self.sim_slider.setToolTip(
            "视频「同源占比」阈值 = 共享时长 / 较短视频时长。\n"
            "从整片里截出的碎片会被整片完整包含，占比为 1.00；\n"
            "同一影片的不同压制/裁剪版本通常 0.90 以上。\n\n"
            "占比达到该值→判定「同一内容」（可删）；\n"
            "低于该值但共享时长够长→判定「含相同片段」（不可删）。\n"
            "调低可以把只重合一部分的视频也算作同一内容（误报会增多）。")
        self.sim_slider.valueChanged.connect(self._on_sim_changed)

        lay.addWidget(self.sim_label)
        lay.addWidget(self.sim_value_label)
        lay.addWidget(self.sim_slider)
        lay.addWidget(_v_divider())

        min_label = QLabel("忽略小于")
        min_label.setObjectName("fieldLabel")
        self.min_size_edit = QLineEdit("0")
        self.min_size_edit.setObjectName("compactInput")
        self.min_size_edit.setFixedSize(56, 24)
        self.min_size_edit.setAlignment(Qt.AlignCenter)
        self.min_size_edit.setAccessibleName("忽略小于多少 KB")
        self.min_size_edit.setToolTip("忽略小于该大小（KB）的媒体文件，0 表示不过滤")
        min_unit = QLabel("KB")
        min_unit.setObjectName("fieldLabel")
        lay.addWidget(min_label)
        lay.addWidget(self.min_size_edit)
        lay.addWidget(min_unit)
        lay.addWidget(_v_divider())

        self.hw_check = QCheckBox("GPU 硬解 (VideoToolbox)")
        self.hw_check.setChecked(False)
        self.hw_check.setToolTip(
            "开启后视频解码交由 macOS 的 VideoToolbox（GPU / 媒体引擎）完成。\n\n"
            "实测（M4 Pro，10 个 60s 1080p 任务）：\n"
            "· 软解单路 ≈ 86× 实时，硬解单路 ≈ 17× 实时；\n"
            "· 仅在 8K 素材、多路并发或 CPU 已被占满时开启才可能有收益。")
        lay.addWidget(self.hw_check)

        self.ocr_check = QCheckBox("字幕 OCR 查重")
        self.ocr_check.setChecked(False)
        self.ocr_check.setToolTip(
            "默认关闭以显著提速（跳过每个新视频的额外抽帧与 Apple Vision 冷启动）。\n\n"
            "仅在需要识别「画面完全不同、仅靠硬字幕相同」的视频时勾选开启\n"
            "（视觉查重未命中的视频 ≤ 300 个时生效）。")
        lay.addWidget(self.ocr_check)

        lay.addStretch(1)
        self.decode_label = QLabel("")
        self.decode_label.setObjectName("decodeBadge")
        lay.addWidget(self.decode_label)
        return ribbon

    def _build_stats_area(self):
        """内联校准统计带：嵌入左侧结果栏顶部，无多余圆角套盒。"""
        box = QFrame()
        box.setObjectName("statsStrip")
        box.setFixedHeight(52)
        layout = QHBoxLayout(box)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        self.stat_total = self._make_stat_card("总媒体文件", "0", TEXT_PRIMARY)
        self.stat_exact = self._make_stat_card("可删副本", "0", SEM_AMBER)
        self.stat_similar = self._make_stat_card("相似视频", "0", SEM_CYAN)
        self.stat_wasted = self._make_stat_card("可释放空间", "0 B", SEM_GREEN)

        cards = (self.stat_total, self.stat_exact, self.stat_similar, self.stat_wasted)
        for i, card in enumerate(cards):
            card["frame"].setProperty("last", i == len(cards) - 1)
            layout.addWidget(card["frame"], 1)
        return box

    def _make_stat_card(self, title, value, accent=TEXT_PRIMARY):
        frame = QFrame()
        frame.setObjectName("statCard")
        v = QVBoxLayout(frame)
        v.setContentsMargins(14, 7, 12, 7)
        v.setSpacing(1)
        t = QLabel(title)
        t.setObjectName("statTitle")
        val = QLabel(value)
        val.setObjectName("statValue")
        val.setStyleSheet(f"color:{accent}; background:transparent; border:none;")
        v.addWidget(t)
        v.addWidget(val)
        return {"frame": frame, "value_label": val}

    def _build_main_splitter(self):
        """主体左右分栏：左结果决策区 + 右深色审片台。"""
        splitter = QSplitter(Qt.Horizontal)
        splitter.setHandleWidth(1)

        # ---- Left Pane: Metrics + Filter + Feedback + Duplicate Tree ----
        left = QFrame()
        left.setObjectName("resultPanel")
        left_layout = QVBoxLayout(left)
        left_layout.setContentsMargins(0, 0, 0, 0)
        left_layout.setSpacing(0)

        left_layout.addWidget(self._build_stats_area())

        # Filter & search bar
        filter_bar = QFrame()
        filter_bar.setObjectName("filterBar")
        tool_row = QHBoxLayout(filter_bar)
        tool_row.setContentsMargins(12, 8, 12, 8)
        tool_row.setSpacing(8)

        self.search_edit = QLineEdit()
        self.search_edit.setAccessibleName("搜索文件名或路径")
        self.search_edit.setPlaceholderText("搜索文件名或路径…")
        self.search_edit.setClearButtonEnabled(True)
        self.search_edit.addAction(
            make_icon("search", TEXT_MUTED, 14), QLineEdit.LeadingPosition)
        self.search_edit.setToolTip("仅保留任一成员文件名或路径包含关键字的分组。")
        self.search_edit.textChanged.connect(
            lambda _t: self._refresh_result_groups())

        self.filter_combo = QComboBox()
        self.filter_combo.setAccessibleName("按重复类型筛选")
        self.filter_combo.setToolTip("按重复类型过滤分组；过滤只影响展示与导出口径，\n不改变判定结果。")
        self.filter_combo.addItem("全部类型", "all")
        for kind in (TAG_IMAGE_EXACT, TAG_IMAGE_SIMILAR, TAG_VIDEO_EXACT,
                     TAG_VIDEO_SAME, TAG_VIDEO_CONTAINED, TAG_VIDEO_SEGMENT,
                     TAG_VIDEO_OCR, TAG_VIDEO_REVIEW, TAG_VIDEO_MERGE):
            self.filter_combo.addItem(LABELS.get(kind, kind), kind)
        self.filter_combo.setMinimumWidth(116)
        self.filter_combo.currentIndexChanged.connect(
            lambda _i: self._refresh_result_groups())

        self.sort_combo = QComboBox()
        self.sort_combo.setAccessibleName("结果排序")
        self.sort_combo.addItem("默认排序", "default")
        self.sort_combo.addItem("可释放空间降序", "wasted")
        self.sort_combo.addItem("组内文件数降序", "count")
        self.sort_combo.addItem("共享时长降序", "shared")
        self.sort_combo.setMinimumWidth(104)
        self.sort_combo.currentIndexChanged.connect(
            lambda _i: self._refresh_result_groups())

        tool_row.addWidget(self.search_edit, 1)
        tool_row.addWidget(self.filter_combo)
        tool_row.addWidget(self.sort_combo)
        left_layout.addWidget(filter_bar)

        # Feedback & group count micro-bar
        feedback_bar = QFrame()
        feedback_bar.setObjectName("feedbackStrip")
        feedback_bar.setFixedHeight(36)
        feedback_row = QHBoxLayout(feedback_bar)
        feedback_row.setContentsMargins(12, 4, 12, 4)
        feedback_row.setSpacing(8)

        self.btn_feedback = QPushButton("标记为非重复")
        self.btn_feedback.setObjectName("ghostBtn")
        self.btn_feedback.setIcon(make_icon("unlink", TEXT_SECONDARY, 13))
        self.btn_feedback.setIconSize(QSize(13, 13))
        self.btn_feedback.setFixedHeight(26)
        self.btn_feedback.setAccessibleName("标记选中文件为非重复")
        self.btn_feedback.setToolTip(
            "选中 2 个及以上文件后点击：2 个直接标记；3 个以上可选两两都不同，\n"
            "或以当前文件为基准，与其余文件都不同。可用 Ctrl/⌘ 或 Shift 多选。")
        self.btn_feedback.clicked.connect(self._on_feedback_button)

        self.feedback_hint = QLabel("Ctrl/⌘ 或 Shift 多选文件，再标记它们的关系")
        self.feedback_hint.setObjectName("decodeLabel")
        self.result_count_label = QLabel("")
        self.result_count_label.setObjectName("resultCount")

        feedback_row.addWidget(self.btn_feedback)
        feedback_row.addWidget(self.feedback_hint, 1)
        feedback_row.addWidget(self.result_count_label)
        left_layout.addWidget(feedback_bar)

        # Duplicate Tree + Empty State
        self.tree = QTreeWidget()
        self.tree.setColumnCount(4)
        self.tree.setHeaderLabels(["文件 / 分组", "大小 / 可释放", "修改时间", "路径 / 建议"])
        self.tree.setItemDelegate(DuplicateTreeDelegate(self.tree))
        self.tree.setIndentation(18)
        self.tree.setUniformRowHeights(False)
        self.tree.setMouseTracking(True)
        self.tree.setAnimated(True)
        self.tree.header().setDefaultAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        self.tree.header().setStretchLastSection(False)
        self.tree.header().setMinimumSectionSize(72)
        self.tree.header().setSectionResizeMode(0, QHeaderView.Stretch)
        self.tree.header().setSectionResizeMode(1, QHeaderView.Fixed)
        self.tree.header().setSectionResizeMode(2, QHeaderView.Fixed)
        self.tree.header().setSectionResizeMode(3, QHeaderView.Interactive)
        self.tree.setColumnWidth(1, 102)
        self.tree.setColumnWidth(2, 144)
        self.tree.setColumnWidth(3, 140)
        self.tree.itemClicked.connect(self.on_item_clicked)
        self.tree.currentItemChanged.connect(self.on_tree_current_changed)
        self.tree.itemDoubleClicked.connect(self.on_item_double_clicked)
        self.tree.itemChanged.connect(self._update_selection_summary)
        self.tree.itemSelectionChanged.connect(self._update_feedback_button)
        self.tree.setSelectionMode(QTreeWidget.ExtendedSelection)
        self.tree.setContextMenuPolicy(Qt.CustomContextMenu)
        self.tree.customContextMenuRequested.connect(self._show_feedback_menu)
        self.tree.setAccessibleName("重复媒体分组与文件列表")
        self.tree.setTabKeyNavigation(False)

        self.result_stack = QStackedWidget()
        self.result_stack.addWidget(self.tree)
        self.empty_state = EmptyState()
        self.empty_state.primaryClicked.connect(self.on_start)
        self.empty_state.secondaryClicked.connect(self._reset_filters)
        self.result_stack.addWidget(self.empty_state)
        left_layout.addWidget(self.result_stack, 1)
        left.setMinimumWidth(470)
        splitter.addWidget(left)

        # ---- Right Pane: Darkroom Screening Stage & Log Console ----
        self.detail_tabs = QTabWidget()
        self.detail_tabs.setObjectName("detailTabs")
        self.detail_tabs.setDocumentMode(True)
        self.detail_tabs.setAccessibleName("媒体预览与运行日志")

        preview_box = QFrame()
        preview_box.setObjectName("previewPanel")
        self.preview_box = preview_box
        pv = QVBoxLayout(preview_box)
        pv.setContentsMargins(0, 0, 0, 0)
        pv.setSpacing(0)

        stage_wrap = QWidget()
        stage_lay = QVBoxLayout(stage_wrap)
        stage_lay.setContentsMargins(14, 14, 14, 12)
        stage_lay.setSpacing(10)

        self.preview_stack = QStackedWidget()
        self.preview_image_label = QLabel("在左侧选择分组或文件\n图片与多路视频将在此处同步对照")
        self.preview_image_label.setAlignment(Qt.AlignCenter)
        self.preview_image_label.setMinimumHeight(180)
        self.preview_image_label.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Ignored)
        self.preview_image_label.setObjectName("previewArea")
        self.preview_stack.addWidget(self.preview_image_label)

        compare_widget = QWidget()
        compare_layout = QVBoxLayout(compare_widget)
        compare_layout.setContentsMargins(0, 0, 0, 0)
        compare_layout.setSpacing(10)

        self.video_pair_splitter = QSplitter(Qt.Horizontal)
        self.video_pair_splitter.setObjectName("videoPairSplitter")
        self.video_pair_splitter.setChildrenCollapsible(False)
        self.video_pair_splitter.setHandleWidth(10)
        self.video_pair_splitter.setMinimumSize(340, 220)

        self.video_stack_splitter = QSplitter(Qt.Vertical)
        self.video_stack_splitter.setObjectName("videoStackSplitter")
        self.video_stack_splitter.setChildrenCollapsible(False)
        self.video_stack_splitter.setHandleWidth(10)
        self.video_stack_splitter.setMinimumSize(340, 220)

        self._vertical_orientation_mode = False
        self._active_video_splitter = self.video_pair_splitter
        self.video_widgets = []
        self.video_dimensions = []
        self.video_panes = []
        self.video_caps = []
        MAX_COMPARE_PANES = 4
        self._max_compare_panes = MAX_COMPARE_PANES
        self.video_playing = [False] * MAX_COMPARE_PANES
        self.video_fps = [25.0] * MAX_COMPARE_PANES
        self.video_names = []
        self.video_time_labels = []
        self.video_sliders = []
        self.video_play_buttons = []
        self._pending_video_seek = [None] * MAX_COMPARE_PANES

        for i in range(MAX_COMPARE_PANES):
            pane = QFrame()
            pane.setObjectName("videoPaneCard")
            pane_layout = QVBoxLayout(pane)
            pane_layout.setContentsMargins(8, 7, 8, 8)
            pane_layout.setSpacing(6)

            name_row = QHBoxLayout()
            name_row.setSpacing(6)
            v_ico = QLabel()
            v_ico.setPixmap(make_icon_pixmap("video", TEXT_MUTED, 13))
            v_ico.setFixedSize(14, 14)
            name = QLabel(f"视频 {i + 1}")
            name.setObjectName("videoName")
            name_row.addWidget(v_ico)
            name_row.addWidget(name, 1)

            video = QLabel("选择视频后点击播放")
            video.setObjectName("videoFrame")
            video.setAlignment(Qt.AlignCenter)
            video.setMinimumSize(150, 110)
            video.setScaledContents(False)

            controls = QHBoxLayout()
            controls.setSpacing(8)
            play = QPushButton("")
            play.setObjectName("playBtn")
            play.setIcon(make_icon("play", TEXT_PRIMARY, 12))
            play.setIconSize(QSize(12, 12))
            play.setFixedSize(30, 30)
            play.setToolTip("播放 / 暂停")
            play.setAccessibleName(f"播放或暂停视频 {i + 1}")
            slider = MatchTimeline()
            slider.setRange(0, 0)
            time_label = QLabel("00:00 / 00:00")
            time_label.setMinimumWidth(88)
            time_label.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
            time_label.setObjectName("videoTime")
            controls.addWidget(play)
            controls.addWidget(slider, 1)
            controls.addWidget(time_label)

            pane_layout.addLayout(name_row)
            pane_layout.addWidget(video, 1)
            pane_layout.addLayout(controls)

            self.video_pair_splitter.addWidget(pane)
            self.video_panes.append(pane)
            self.video_dimensions.append((0, 0))
            self.video_widgets.append(video)
            self.video_names.append(name)
            self.video_time_labels.append(time_label)
            self.video_sliders.append(slider)
            self.video_play_buttons.append(play)
            play.clicked.connect(lambda _checked=False, idx=i: self._toggle_video(idx))
            slider.sliderMoved.connect(lambda pos, idx=i: self._seek_video(idx, pos))
            self.video_caps.append(None)
            if i >= 2:
                pane.setVisible(False)
                name.setVisible(False)

        self.video_layout_host = QWidget()
        self.video_layout_host_layout = QVBoxLayout(self.video_layout_host)
        self.video_layout_host_layout.setContentsMargins(0, 0, 0, 0)
        self.video_layout_host_layout.addWidget(self.video_pair_splitter)
        compare_layout.addWidget(self.video_layout_host, 1)

        self.match_range_label = QLabel("")
        self.match_range_label.setObjectName("matchRangeLabel")
        self.match_range_label.setWordWrap(True)
        self.match_range_label.setVisible(False)
        compare_layout.addWidget(self.match_range_label)

        self.compare_widget = compare_widget
        self.preview_stack.addWidget(compare_widget)
        stage_lay.addWidget(self.preview_stack, 1)
        pv.addWidget(stage_wrap, 1)

        # Inspector Metadata Footer
        inspector = QFrame()
        inspector.setObjectName("inspectorFooter")
        inspector.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        inspector.setFixedHeight(64)
        insp_lay = QVBoxLayout(inspector)
        insp_lay.setContentsMargins(14, 8, 14, 8)
        insp_lay.setSpacing(2)
        self.preview_info = QLabel("提示：单击分组可并排核对匹配区间，单击文件可单独审看，右键可手动指定保留项。")
        self.preview_info.setWordWrap(True)
        self.preview_info.setAlignment(Qt.AlignVCenter | Qt.AlignLeft)
        self.preview_info.setObjectName("previewInfo")
        insp_lay.addWidget(self.preview_info)
        pv.addWidget(inspector)

        self.detail_tabs.addTab(preview_box, make_icon("preview", TEXT_SECONDARY, 14), "媒体预览")

        log_box = QFrame()
        log_box.setObjectName("logPanel")
        self.log_box = log_box
        lv = QVBoxLayout(log_box)
        lv.setContentsMargins(10, 10, 10, 10)
        self.log_view = QTextEdit()
        self.log_view.setReadOnly(True)
        self.log_view.setObjectName("logView")
        self.log_view.setAccessibleName("运行日志")
        self.log_view.document().setMaximumBlockCount(2000)
        lv.addWidget(self.log_view)
        self.detail_tabs.addTab(log_box, make_icon("terminal", TEXT_SECONDARY, 14), "运行日志")

        self.current_match_ranges = {}
        self.current_group_files = []
        self.current_match_offset = None
        self.current_match_shared_sec = 0.0
        self._player_sync_busy = False
        self._sync_master_idx = 0
        self._frame_timer = QTimer(self)
        self._frame_timer.setInterval(33)
        self._frame_timer.timeout.connect(self._read_playing_frames)
        self._layout_timer = QTimer(self)
        self._layout_timer.setInterval(500)
        self._layout_timer.timeout.connect(self._adapt_video_pair_layout)
        self._layout_timer.start()
        self._flush_ocr_log_timer = QTimer(self)
        self._flush_ocr_log_timer.setInterval(1000)
        self._flush_ocr_log_timer.timeout.connect(self._flush_ocr_log)
        self._flush_ocr_log_timer.start()

        self.detail_tabs.currentChanged.connect(self._on_detail_tab_changed)
        self.left_pane = left
        splitter.addWidget(self.detail_tabs)
        self.detail_tabs.setMinimumWidth(400)
        splitter.setChildrenCollapsible(False)
        splitter.setStretchFactor(0, 56)
        splitter.setStretchFactor(1, 44)
        splitter.setSizes([740, 580])
        splitter.splitterMoved.connect(lambda *_: self._adapt_tree_columns())
        return splitter

    def _build_bottom_area(self):
        """底部一体化批处理与进度状态栏。"""
        container = QFrame()
        container.setObjectName("actionBar")
        outer = QVBoxLayout(container)
        outer.setContentsMargins(16, 8, 16, 9)
        outer.setSpacing(6)

        self.selection_summary = QLabel("")
        self.selection_summary.setObjectName("selectionSummary")
        self.selection_summary.setVisible(False)
        self.selection_summary.setWordWrap(True)
        outer.addWidget(self.selection_summary)

        layout = QHBoxLayout()
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)

        retain_label = QLabel("保留策略")
        retain_label.setObjectName("fieldLabel")
        self.retain_combo = QComboBox()
        self.retain_combo.setAccessibleName("每组保留策略")
        for pid, label in RETAIN_POLICIES:
            self.retain_combo.addItem(label, pid)
        self.retain_combo.setToolTip(
            "决定每组保留哪一份：「选中副本」勾选其余项，保留标记与\n"
            "删除确认、审计日志都会记录保留项与依据。选「手动指定」后\n"
            "可在文件行右键 → 设为保留项。")
        self.retain_combo.currentIndexChanged.connect(self.on_retain_policy_changed)
        layout.addWidget(retain_label)
        layout.addWidget(self.retain_combo)
        layout.addWidget(_v_divider())

        self.btn_feedback.setEnabled(False)

        self.btn_select_copies = QPushButton("选中副本")
        self.btn_select_copies.setObjectName("ghostBtn")
        self.btn_select_copies.setIcon(make_icon("checklist", TEXT_SECONDARY, 14))
        self.btn_select_copies.setIconSize(QSize(14, 14))
        self.btn_select_copies.setToolTip("按保留策略勾选各组副本；跳过片段关系等不可删分组")
        self.btn_select_copies.clicked.connect(self.on_select_copies)

        self.btn_delete = QPushButton("移入废纸篓")
        self.btn_delete.setObjectName("dangerBtn")
        self.btn_delete.setIcon(make_icon("trash", SEM_ROSE, 14))
        self.btn_delete.setIconSize(QSize(14, 14))
        self.btn_delete.setToolTip("删除勾选的副本文件，会先弹出预演确认（Ctrl+Shift+D）")
        self.btn_delete.clicked.connect(self.on_batch_delete)
        self._sc_delete = QShortcut(QKeySequence("Ctrl+Shift+D"), self, self.on_batch_delete)

        self.btn_open_dir = QPushButton("在访达中显示")
        self.btn_open_dir.setObjectName("ghostBtn")
        self.btn_open_dir.setIcon(make_icon("external", TEXT_SECONDARY, 13))
        self.btn_open_dir.setIconSize(QSize(13, 13))
        self.btn_open_dir.clicked.connect(self.on_open_dir)

        self.btn_export = QPushButton("导出清单")
        self.btn_export.setObjectName("ghostBtn")
        self.btn_export.setIcon(make_icon("export", TEXT_SECONDARY, 13))
        self.btn_export.setIconSize(QSize(13, 13))
        self.btn_export.setToolTip("导出为 Excel 或 TXT 文件")
        self.btn_export.clicked.connect(self.on_export)

        for button in (self.btn_select_copies, self.btn_delete,
                       self.btn_open_dir, self.btn_export):
            button.setFixedHeight(32)
            layout.addWidget(button)

        layout.addSpacing(8)
        status = QWidget()
        status.setObjectName("statusArea")
        status.setMinimumWidth(210)
        status_layout = QVBoxLayout(status)
        status_layout.setContentsMargins(0, 0, 0, 0)
        status_layout.setSpacing(4)
        status_top = QHBoxLayout()
        status_top.setSpacing(8)
        self.phase_label = QLabel("就绪")
        self.phase_label.setObjectName("phaseLabel")
        self.scan_count_label = QLabel("已扫描：0")
        self.scan_count_label.setObjectName("scanCount")
        status_top.addWidget(self.phase_label)
        status_top.addStretch(1)
        status_top.addWidget(self.scan_count_label)
        self.progress = QProgressBar()
        self.progress.setValue(0)
        self.progress.setTextVisible(False)
        self.progress.setFixedHeight(4)
        status_layout.addLayout(status_top)
        status_layout.addWidget(self.progress)
        layout.addWidget(status, 1)
        outer.addLayout(layout)
        return container

    def _apply_style(self):
        assets = ensure_qss_indicator_assets()
        qss = build_stylesheet(assets)
        self.setStyleSheet(qss)
        app = QApplication.instance()
        if app is not None:
            app.setStyleSheet(qss)

    def _adapt_tree_columns(self):
        """在较窄窗口下自动隐藏修改时间列，保证文件名列始终清晰可读。"""
        if not hasattr(self, "tree"):
            return
        w = self.tree.viewport().width()
        if w <= 0:
            return
        hide_mtime = w < 640
        self.tree.setColumnHidden(2, hide_mtime)
        if w < 520:
            self.tree.setColumnWidth(3, 108)
        else:
            self.tree.setColumnWidth(3, 140)

    def _set_match_range_text(self, text: str):
        self.match_range_label.setText(text)
        self.match_range_label.setVisible(bool(text))

    # ================= 事件处理 =================
    def _flush_ocr_log(self):
        if self._ocr_log_count:
            self.append_log(f"视频进度：本批已处理 {self._ocr_log_count} 个", "info")
            self._ocr_log_count = 0

    def _on_detail_tab_changed(self, index):
        if self.detail_tabs.widget(index) is self.preview_box:
            self._layout_timer.start()
        else:
            self._layout_timer.stop()

    def _on_sim_changed(self, val):
        self.sim_value_label.setText(f"{val / 100:.2f}")

    def on_choose_folder(self):
        d = QFileDialog.getExistingDirectory(self, "选择要扫描的根目录")
        if d:
            self.path_edit.setText(d)

    def _parse_min_size_bytes(self):
        """解析过滤阈值（KB -> 字节），非法输入回退 0。"""
        try:
            kb = float(self.min_size_edit.text().strip() or "0")
            return int(max(0, kb) * 1024)
        except ValueError:
            self.append_log("过滤大小输入无效，已按 0 处理。", "warn")
            return 0

    def _normalize_input_path(self, raw):
        """规范化用户输入的路径，容错处理常见粘贴情况。"""
        p = (raw or "").strip()
        if len(p) >= 2 and p[0] == p[-1] and p[0] in ("'", '"'):
            p = p[1:-1]

        candidates = []
        expanded = os.path.expanduser(p)
        candidates.append(expanded)
        deescaped = os.path.expanduser(re.sub(r"\\(.)", r"\1", p))
        candidates.append(deescaped)

        for c in candidates:
            if c and os.path.isdir(c):
                return c
        return deescaped or expanded

    def on_start(self):
        raw = self.path_edit.text()
        root = self._normalize_input_path(raw)
        if root != raw.strip():
            self.path_edit.setText(root)
        if not root or not os.path.isdir(root):
            QMessageBox.warning(
                self, "提示",
                "请输入有效的根目录。\n\n"
                "提示：可直接拖入文件夹、粘贴原始路径，或点击「选择目录…」选取。")
            return

        if self.worker and self.worker.isRunning():
            QMessageBox.information(self, "任务进行中", "当前扫描尚未结束，请先停止扫描。")
            return
        if self.result is not None:
            reply = QMessageBox.question(
                self, "开始新扫描",
                "开始新扫描会替换当前结果并清除所有勾选。是否继续？",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
            if reply != QMessageBox.Yes:
                return
        self.on_clear()
        min_size = self._parse_min_size_bytes()
        similarity = self.sim_slider.value() / 100.0
        self.settings.setValue("last_root", root)
        self.settings.setValue("enable_ocr", self.ocr_check.isChecked())

        self._ocr_log_count = 0
        self.worker = ScanWorker(root, min_size=min_size, similarity=similarity,
                                 hwaccel=self.hw_check.isChecked(),
                                 enable_ocr=self.ocr_check.isChecked())
        self.worker.sig_log.connect(self.append_log)
        self.worker.sig_scan_progress.connect(self.on_scan_progress)
        self.worker.sig_phase.connect(self.on_phase)
        self.worker.sig_hash_progress.connect(self.on_ratio_progress)
        self.worker.sig_ocr_progress.connect(self.on_ratio_progress)
        self.worker.sig_finished.connect(self.on_finished)
        self.worker.sig_error.connect(self.on_worker_error)

        self.btn_start.setEnabled(False)
        self.btn_start.setText("扫描中…")
        self.btn_stop.setEnabled(True)
        self.btn_clear.setEnabled(False)
        self.empty_state.primary.setEnabled(False)
        self.btn_delete.setEnabled(False)
        self.btn_select_copies.setEnabled(False)
        self.btn_feedback.setEnabled(False)
        self.feedback_hint.setText("扫描结束后可标记非重复关系")
        self.btn_export.setEnabled(False)
        self.btn_open_dir.setEnabled(False)
        self.progress.setRange(0, 0)
        self.append_log("=== 开始任务 ===", "info")
        self.detail_tabs.setCurrentWidget(self.preview_box)
        self.phase_label.setText("正在准备…")
        self.worker.start()

    def on_stop(self):
        if self.worker and self.worker.isRunning():
            self.worker.stop()
            self.append_log("已请求停止，正在结束当前操作…", "warn")
            self.btn_stop.setEnabled(False)

    def on_clear(self):
        self._flush_ocr_log()
        self._reset_buttons()
        self.tree.clear()
        self._item_media.clear()
        self._update_feedback_button()
        self.result = None
        self._unfiltered_groups = []
        self._all_detected_groups = []
        self._path_media = {}
        self.selection_summary.setVisible(False)
        self._set_delete_selection_state(0)
        for idx in range(len(self.video_caps)):
            self._close_video_capture(idx)
        self.preview_image_label.setPixmap(QPixmap())
        self._preview_source_pixmap = QPixmap()
        self.preview_image_label.setText("在左侧选择分组或文件\n图片与多路视频将在此处同步对照")
        self.preview_stack.setCurrentWidget(self.preview_image_label)
        self._set_match_range_text("")
        self.current_group_files = []
        self.current_match_ranges = {}
        self.preview_info.setText("提示：单击分组可并排核对匹配区间，单击文件可单独审看，右键可手动指定保留项。")
        self._update_stats(0, 0, 0, 0)
        self.result_count_label.setText("")
        self.scan_count_label.setText("已扫描：0")
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self.phase_label.setText("就绪")
        self.empty_state.configure(
            "尚未开始扫描",
            "选择或拖入素材文件夹后点击「开始扫描」（Ctrl+R），重复与相似分组将在此清晰呈现。",
            primary="开始扫描", kind="info")
        self.result_stack.setCurrentWidget(self.empty_state)

    # ---- 后台信号回调 ----
    def on_phase(self, name):
        self.phase_label.setText(name)
        if name == "计算 MD5 哈希":
            self.progress.setRange(0, 100)
            self.progress.setValue(0)
        else:
            self.progress.setRange(0, 0)

    def on_scan_progress(self, count, desc):
        self.scan_count_label.setText(f"已扫描：{count}")
        if count % 50 == 0:
            self.append_log(f"已扫描 {count} 个：{desc}", "info")

    def on_ratio_progress(self, done, total):
        if total > 0:
            self.progress.setRange(0, 100)
            self.progress.setValue(int(done * 100 / total))

    def on_worker_error(self, msg):
        self._flush_ocr_log()
        self.detail_tabs.setCurrentWidget(self.log_box)
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self.phase_label.setText("出错")
        self._reset_buttons()
        self.btn_clear.setEnabled(True)
        self.append_log(f"任务执行出错：{msg}", "error")
        QMessageBox.critical(self, "错误", f"任务执行出错：\n{msg}")

    def on_finished(self, result):
        self._flush_ocr_log()
        stopped = bool((self.worker and self.worker.should_stop())
                       or getattr(result, "cancelled", False))
        self._reset_buttons()
        self.btn_clear.setEnabled(True)

        if result is None:
            self.progress.setRange(0, 100)
            self.progress.setValue(0)
            self.phase_label.setText("已停止" if stopped else "无媒体文件")
            self.append_log(
                "扫描已停止。" if stopped else "扫描完成，该目录没有媒体文件。",
                "warn" if stopped else "info")
            if not stopped:
                self.tree.clear()
                self._item_media.clear()
                self._path_media = {}
                self._update_stats(0, 0, 0, 0)
                self.result_count_label.setText("")
                self.empty_state.configure(
                    "未发现重复",
                    "该目录没有可报告的重复分组；可调低同源占比阈值或切换其他目录再试。",
                    kind="ok")
                self.result_stack.setCurrentWidget(self.empty_state)
            return

        if getattr(result, "cancelled", False):
            self.progress.setRange(0, 100)
            self.progress.setValue(0)
            self.phase_label.setText(
                f"已停止（已扫描 {result.scanned_count or result.total_media} 个）")
            self.append_log("扫描已停止，未提交本次部分结果。", "warn")
            self.detail_tabs.setCurrentWidget(self.log_box)
            return

        self.progress.setRange(0, 100)
        self.progress.setValue(100)
        self.phase_label.setText("扫描完成")
        self.scan_count_label.setText(
            f"已扫描：{result.scanned_count or result.total_media}")

        self.result = result
        self._all_detected_groups = list(result.groups)
        self._unfiltered_groups = list(result.groups)
        if getattr(result, "failed_items", 0):
            self.append_log(
                f"注意：{result.failed_items} 个文件无法读取或解码（含不支持的格式如 HEIC），"
                "已跳过，未计入任何分组。", "warn")
        self._refresh_result_groups()
        self.append_log(
            f"=== 任务完成：{len(self.result.groups)} 组重复，"
            f"可释放 {format_size(self.result.wasted_bytes)}"
            + (f"，跳过 {result.failed_items} 个无法解码的文件"
               if getattr(result, "failed_items", 0) else "")
            + " ===", "info")

    def _reset_filters(self):
        self.filter_combo.setCurrentIndex(0)
        self.search_edit.clear()

    def _reset_buttons(self):
        self.empty_state.primary.setEnabled(True)
        self.btn_start.setText("开始扫描")
        self.btn_start.setEnabled(True)
        self.btn_stop.setEnabled(False)
        self.btn_clear.setEnabled(True)
        self.btn_delete.setEnabled(True)
        self.btn_select_copies.setEnabled(True)
        self.btn_feedback.setEnabled(True)
        self._update_feedback_button()
        self.btn_export.setEnabled(True)
        self.btn_open_dir.setEnabled(True)

    # ================= 结果展示 =================
    def retain_policy(self):
        data = self.retain_combo.currentData() if hasattr(self, "retain_combo") else None
        return data or "quality"

    def on_retain_policy_changed(self, _index):
        if getattr(self, "result", None):
            self._populate_tree(self.result)

    def _set_manual_keep(self, group, path):
        if group is None or not path:
            return
        group.manual_keep = path
        if self.result:
            self._populate_tree(self.result)
        self.append_log(f"已手动指定保留：{os.path.basename(path)}", "info")

    def _populate_tree(self, result):
        """将分组结果填充到树形控件（底层文本与 UserRole 契约与测试保持一致）。"""
        self.tree.clear()
        self._item_media.clear()

        policy = self.retain_policy()
        for gi, g in enumerate(result.groups, 1):
            keep_idx, keep_reason_text = 0, ""
            if g.deletable:
                keep_idx = keep_strategy_index(g.files, policy)
                if policy == POLICY_MANUAL and g.manual_keep:
                    paths = [f.path for f in g.files]
                    if g.manual_keep in paths:
                        keep_idx = paths.index(g.manual_keep)
                keep_reason_text = keep_reason(g.files, keep_idx, policy)

            if g.deletable:
                head = f"{gi}. [{g.label}] {len(g.files)} 个"
                cols = [head, format_size(g.wasted_bytes), "", ""]
            else:
                manual_kinds = (TAG_VIDEO_MERGE, TAG_VIDEO_REVIEW, TAG_VIDEO_CONTAINED)
                suffix = "（勿删）" if g.kind not in manual_kinds else "（人工处理）"
                head = f"{gi}. [{g.label}] {len(g.files)} 个{suffix}"
                advice = g.advice or g.detail
                if g.confidence < 0.999:
                    advice = f"置信提示 {g.confidence:.0%} · " + advice
                cols = [head, "—", "", advice]

            top = QTreeWidgetItem(cols)
            color = TAG_COLORS.get(g.kind)
            if color:
                top.setForeground(0, color)
            f = QFont()
            f.setBold(True)
            top.setFont(0, f)
            safe_tip = ("组内文件互为副本，可保留一份、删除其余。"
                        if g.deletable else
                        "该分组不是可自动删除的副本。请先逐段复核；不会自动删除。")
            warning = f"\n{g.warning}" if g.warning else ""
            advice_tip = f"\n{g.advice}" if g.advice and g.advice != g.detail else ""
            top.setToolTip(0, (g.detail + "\n" if g.detail else "") +
                           safe_tip + advice_tip + warning)
            top.setData(0, Qt.UserRole + 2, g.kind)
            top.setData(0, Qt.UserRole + 3, bool(g.deletable))
            top.setData(0, Qt.UserRole + 4, g.match_ranges)
            top.setData(0, Qt.UserRole + 5, g.detail)
            top.setData(0, Qt.UserRole + 6, g.match_offset)
            top.setData(0, Qt.UserRole + 7, g.match_shared_sec)
            top.setData(0, Qt.UserRole + 9, g.advice)
            top.setData(0, Qt.UserRole + 10, g.confidence)
            top.setData(0, Qt.UserRole + 11, g.warning)
            top.setData(0, Qt.UserRole + 12, g.manual_keep)
            top.setData(0, Qt.UserRole + 13, keep_idx)
            top.setData(0, Qt.UserRole + 14, keep_reason_text)
            top.setData(0, Qt.UserRole + 15, g)
            self.tree.addTopLevelItem(top)

            for i, media in enumerate(g.files):
                child = QTreeWidgetItem([
                    media.name, media.size_str, media.mtime_str, media.path,
                ])
                if g.deletable and i == keep_idx:
                    child.setText(0, f"◆ 保留 · {media.name}")
                    child.setToolTip(0, keep_reason_text or
                                     "默认保留项。自动选择副本时不会勾选此文件。")
                if g.deletable:
                    child.setFlags(child.flags() | Qt.ItemIsUserCheckable)
                    child.setCheckState(0, Qt.Unchecked)
                else:
                    child.setForeground(1, QColor(TEXT_MUTED))
                self._item_media[id(child)] = media
                child.setData(0, Qt.UserRole, media.path)
                child.setData(0, Qt.UserRole + 1, i)
                child.setData(0, Qt.UserRole + 8, media.media_type)
                top.addChild(child)

            top.setExpanded(True)

        self._path_media = {}
        for g in result.groups:
            for m in g.files:
                self._path_media[m.path] = m

        visible_files = sum(len(g.files) for g in result.groups)
        total_groups = len(getattr(self, "_all_detected_groups", []) or result.groups)
        self.result_count_label.setText(
            f"{visible_files} 文件 · {len(result.groups)}/{total_groups} 组"
            if total_groups > len(result.groups) else
            f"{visible_files} 文件 · {len(result.groups)} 组")

        if result.groups:
            self.result_stack.setCurrentWidget(self.tree)
        elif getattr(self, "_all_detected_groups", None):
            self.empty_state.configure(
                "没有匹配的分组",
                "当前筛选或搜索条件下没有命中分组；清空筛选即可查看全部结果。",
                secondary="清空筛选", kind="warn")
            self.result_stack.setCurrentWidget(self.empty_state)
        else:
            self.empty_state.configure(
                "未发现重复",
                f"本次扫描 {result.total_media or 0} 个媒体文件，未检测到重复分组。",
                secondary="清空结果", kind="ok")
            self.result_stack.setCurrentWidget(self.empty_state)

    def _update_stats(self, total, exact, similar, wasted):
        self.stat_total["value_label"].setText(str(total))
        self.stat_exact["value_label"].setText(str(exact))
        self.stat_similar["value_label"].setText(str(similar))
        self.stat_wasted["value_label"].setText(format_size(wasted))

    def _show_feedback_menu(self, pos):
        clicked = self.tree.itemAt(pos)
        if clicked is not None and clicked not in self.tree.selectedItems():
            self.tree.clearSelection()
            clicked.setSelected(True)
        items = self._selected_feedback_items()
        menu = QMenu(self)
        if clicked is not None and clicked.parent() is not None:
            top = clicked.parent()
            if top.data(0, Qt.UserRole + 3):
                group = top.data(0, Qt.UserRole + 15)
                path = clicked.data(0, Qt.UserRole)
                if group is not None and path:
                    action = menu.addAction("设为保留项（手动策略）")
                    action.triggered.connect(
                        lambda: self._set_manual_keep(group, path))
        if len(items) == 2:
            ignored = self._pair_is_ignored(items[0].data(0, Qt.UserRole),
                                            items[1].data(0, Qt.UserRole))
            action = menu.addAction(
                "撤销「非重复」标记" if ignored else "标记为非重复（以后不再提示这对）")
            action.triggered.connect(
                lambda: self._toggle_pair_feedback(items[0].data(0, Qt.UserRole),
                                                   items[1].data(0, Qt.UserRole)))
        elif len(items) > 2:
            action = menu.addAction("标记为非重复…")
            action.triggered.connect(self._on_feedback_button)
        elif len(items) == 1 and self._pair_feedback_neighbors(items[0].data(0, Qt.UserRole)):
            path = items[0].data(0, Qt.UserRole)
            for other in self._pair_feedback_neighbors(path):
                action = menu.addAction(f"撤销与 {os.path.basename(other)} 的非重复标记")
                action.triggered.connect(
                    lambda _checked=False, a=path, b=other:
                    self._toggle_pair_feedback(a, b))
        if menu.actions():
            menu.exec_(self.tree.viewport().mapToGlobal(pos))

    def _selected_feedback_items(self):
        return [item for item in self.tree.selectedItems()
                if item.parent() is not None and item.data(0, Qt.UserRole)]

    def _update_feedback_button(self, *_args):
        count = len(self._selected_feedback_items())
        self.btn_feedback.setEnabled(count >= 2)
        if count >= 2:
            hint = (f"已选 {count} 个文件 · 将记录 1 对非重复关系" if count == 2 else
                    f"已选 {count} 个文件 · 点击选择「两两都不同」或「以当前文件为基准」")
            self.feedback_hint.setText(hint)
        else:
            self.feedback_hint.setText("Ctrl/⌘ 或 Shift 多选文件，再标记它们的关系")

    def _on_feedback_button(self):
        items = self._selected_feedback_items()
        if len(items) < 2:
            QMessageBox.information(self, "提示", "请先选中至少 2 个文件（Ctrl/⌘ 多选，Shift 连选）。")
            return
        if len(items) == 2:
            self._mark_selected_not_duplicate(items)
            return
        names = "\n".join(
            f"{i + 1}. {os.path.basename(it.data(0, Qt.UserRole))}"
            for i, it in enumerate(items))
        message = QMessageBox(self)
        message.setWindowTitle("标记非重复关系")
        message.setIcon(QMessageBox.Question)
        message.setText("请选择这组文件之间的非重复关系：")
        message.setInformativeText(names)
        all_pairs = message.addButton("两两都不同", QMessageBox.AcceptRole)
        base = self.tree.currentItem()
        base_path = base.data(0, Qt.UserRole) if base in items else items[-1].data(0, Qt.UserRole)
        base_pairs = message.addButton(
            f"以「{os.path.basename(base_path)}」为基准，与其余都不同",
            QMessageBox.AcceptRole)
        message.addButton("取消", QMessageBox.RejectRole)
        message.exec_()
        clicked = message.clickedButton()
        if clicked == all_pairs:
            self._mark_selected_not_duplicate(items)
        elif clicked == base_pairs:
            self._mark_selected_not_duplicate(items, base_path)

    def _mark_selected_not_duplicate(self, items, base_path=None):
        from core.feedback import feedback_pairs, mark_not_duplicate_pairs
        paths = [it.data(0, Qt.UserRole) for it in items]
        try:
            pairs = mark_not_duplicate_pairs(feedback_pairs(paths, base_path),
                                             "用户批量确认不是重复素材")
        except (OSError, ValueError, sqlite3.Error) as exc:
            QMessageBox.critical(self, "保存失败", f"非重复标记未能保存：{exc}")
            return
        mode = "两两均不同" if base_path is None else f"以 {os.path.basename(base_path)} 为基准均不同"
        self.append_log(f"已保存 {len(pairs)} 对非重复关系（{mode}），后续扫描不再同组显示。", "info")
        self._refresh_result_groups()

    @staticmethod
    def _pair_is_ignored(path_a, path_b):
        from core.feedback import is_ignored
        return is_ignored(path_a, path_b)

    def _pair_feedback_neighbors(self, path):
        from core.feedback import canonical_path, list_ignored
        key = canonical_path(path)
        found = set()
        for row in list_ignored():
            if row["path_a"] == key:
                found.add(row["path_b"])
            elif row["path_b"] == key:
                found.add(row["path_a"])
        return sorted(found)

    def _toggle_pair_feedback(self, path_a, path_b):
        from core.feedback import is_ignored, mark_not_duplicate, unmark_not_duplicate
        if is_ignored(path_a, path_b):
            unmark_not_duplicate(path_a, path_b)
            self.append_log(
                f"已撤销非重复标记：{os.path.basename(path_a)} ↔ {os.path.basename(path_b)}",
                "info")
        else:
            mark_not_duplicate(path_a, path_b, "用户确认不是重复素材")
            self.append_log(
                f"已记住这对不是重复素材，后续扫描不再同组显示："
                f"{os.path.basename(path_a)} ↔ {os.path.basename(path_b)}", "info")
        self._refresh_result_groups()

    def _refresh_result_groups(self):
        """应用非重复反馈约束、类型筛选、搜索与排序。"""
        if not self.result:
            self._update_feedback_button()
            return
        base_groups = self._all_detected_groups or self._unfiltered_groups or self.result.groups
        scanned_paths = [media.path for group in base_groups for media in group.files]
        ignored = get_ignored_pairs(scanned_paths)
        groups = []
        for group in base_groups:
            files = list(group.files)
            if len(files) < 2:
                continue
            parts = split_group_by_ignored_pairs(files, ignored, canonical_pair)
            for part in parts:
                if len(part) < 2:
                    continue
                new_group = DuplicateGroup(
                    kind=group.kind, files=part, detail=group.detail,
                    match_ranges={p: r for p, r in group.match_ranges.items()
                                  if any(m.path == p for m in part)},
                    match_offset=group.match_offset,
                    match_shared_sec=group.match_shared_sec,
                    advice=group.advice, confidence=group.confidence,
                    warning=group.warning, manual_keep=group.manual_keep)
                groups.append(new_group)

        kind_filter = (self.filter_combo.currentData()
                       if hasattr(self, "filter_combo") else "all")
        query = (self.search_edit.text().strip().lower()
                 if hasattr(self, "search_edit") else "")
        if kind_filter and kind_filter != "all":
            groups = [g for g in groups if g.kind == kind_filter]
        if query:
            def _group_hit(g):
                return any(query in m.path.lower() or query in m.name.lower()
                           for m in g.files)
            groups = [g for g in groups if _group_hit(g)]

        mode = (self.sort_combo.currentData()
                if hasattr(self, "sort_combo") else "default")
        if mode == "wasted":
            groups.sort(key=lambda g: -g.wasted_bytes)
        elif mode == "count":
            groups.sort(key=lambda g: -len(g.files))
        elif mode == "shared":
            groups.sort(key=lambda g: -g.match_shared_sec)
        elif mode == "default":
            from core.deduplicator import _KIND_ORDER
            groups.sort(key=lambda g: (_KIND_ORDER.get(g.kind, 9), -g.wasted_bytes))

        self.result.groups = groups
        self._populate_tree(self.result)
        self._path_media = {m.path: m for g in base_groups for m in g.files}
        self._update_stats(
            self.result.total_media, self.result.redundant_copy_count,
            self.result.similar_video_count, self.result.wasted_bytes)
        self._update_feedback_button()

    # ================= 审片预览与多路视频同步对照 =================
    def on_tree_current_changed(self, current, previous):
        if current is not None:
            self.on_item_clicked(current, 0)

    def on_item_clicked(self, item, column):
        if item.parent() is None:
            ranges = item.data(0, Qt.UserRole + 4) or {}
            if ranges:
                self._show_group_comparison(item, seek_to_match=True)
                return
            if item.childCount() > 0:
                first_path = item.child(0).data(0, Qt.UserRole)
                if first_path and os.path.isfile(first_path):
                    self._show_preview(first_path)
                else:
                    self._set_match_range_text("")
            return
        path = item.data(0, Qt.UserRole)
        if path:
            self._show_single_video(path)

    def on_item_double_clicked(self, item, column):
        top = item if item.parent() is None else item.parent()
        ranges = top.data(0, Qt.UserRole + 4) or {}
        if not ranges:
            return
        self._show_group_comparison(top, seek_to_match=True)

    @staticmethod
    def _format_ms(ms):
        sec = max(0, int(ms // 1000))
        h, rem = divmod(sec, 3600)
        m, s = divmod(rem, 60)
        return f"{h}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"

    def _show_group_comparison(self, top, seek_to_match=False):
        ranges = top.data(0, Qt.UserRole + 4) or {}
        paths = list(ranges.keys())
        if len(paths) < 2:
            paths = [top.child(i).data(0, Qt.UserRole) for i in range(top.childCount())]
        paths = [p for p in paths if p and os.path.isfile(p)]
        if len(paths) < 2 or not ranges:
            self.preview_image_label.setText("此分组没有可定位的画面匹配区间。")
            self.preview_stack.setCurrentWidget(self.preview_image_label)
            self._set_match_range_text("")
            return
        shown = paths[:self._max_compare_panes]
        self.current_match_ranges = ranges
        self.current_match_offset = top.data(0, Qt.UserRole + 6)
        self.current_match_shared_sec = top.data(0, Qt.UserRole + 7) or 0
        self.current_group_files = sorted(
            shown, key=lambda p: (ranges.get(p, (float("inf"),))[0], p))
        n_show = len(self.current_group_files)
        for i, pane in enumerate(self.video_panes):
            pane.setVisible(i < n_show)
            self.video_names[i].setVisible(i < n_show)
        self._pending_video_seek = [None] * self._max_compare_panes
        for idx, path in enumerate(self.current_group_files):
            start_end = ranges.get(path)
            self.video_names[idx].setText(os.path.basename(path))
            self._open_video_capture(idx, path)
            if start_end:
                self.video_sliders[idx].set_match_range(
                    start_end[0] * 1000, start_end[1] * 1000,
                    self.video_sliders[idx].maximum())
                seek_ms = int(start_end[0] * 1000) if seek_to_match else 0
                self._pending_video_seek[idx] = None
                self.video_sliders[idx].setValue(seek_ms)
                self._seek_capture_ms(idx, seek_ms)
            else:
                self.video_sliders[idx].set_match_range(
                    None, None, self.video_sliders[idx].maximum())
                self._pending_video_seek[idx] = None
        rlist = [f"{os.path.basename(p)} {a:.2f}–{b:.2f}s"
                 for p, (a, b) in ranges.items()]
        more = (f" · 另有 {len(paths) - n_show} 个成员未并排显示"
                if len(paths) > n_show else "")
        self._set_match_range_text(
            f"指纹共同区间：{self.current_match_shared_sec:.1f}s · "
            + "  |  ".join(rlist)
            + (f" · 偏移 {self.current_match_offset:+.2f}s"
               if self.current_match_offset is not None else "")
            + more)
        self.preview_stack.setCurrentWidget(self.compare_widget)
        self.detail_tabs.setCurrentWidget(self.preview_box)
        self.preview_info.setText(
            "同步审片模式：绿色时间轴区段为指纹匹配区间；点击任一播放键或拖动进度条即可多路同步核对。")

    def _show_single_video(self, path):
        media = getattr(self, "_path_media", {}).get(path)
        if media and media.media_type == "image":
            self._show_preview(path)
            return
        self.current_group_files = [path]
        self.current_match_ranges = {}
        self._pending_video_seek = [None] * self._max_compare_panes
        self.video_panes[0].setVisible(True)
        self.video_names[0].setVisible(True)
        for i in range(1, self._max_compare_panes):
            self.video_panes[i].setVisible(False)
            self.video_names[i].setVisible(False)
            self.video_names[i].setText("选择分组以加载对照视频")
            self.video_sliders[i].set_match_range(None, None, 0)
            self._close_video_capture(i)
            self.video_widgets[i].setText("选择视频分组后显示对照")
            self.video_playing[i] = False
        self.video_playing[0] = False
        self._sync_play_buttons()
        self._set_match_range_text("")
        self.video_names[0].setText(os.path.basename(path))
        self.video_sliders[0].set_match_range(None, None, 0)
        self._open_video_capture(0, path)
        self.preview_stack.setCurrentWidget(self.compare_widget)
        self.detail_tabs.setCurrentWidget(self.preview_box)
        self.preview_info.setText(f"源文件：{path}\n单视频审看模式 · 拖动时间轴定位，单击所属分组可开启多路同步对照。")

    def _adapt_video_pair_layout(self):
        if len(self.current_group_files) < 2:
            return
        dims = [self.video_dimensions[i]
                for i in range(len(self.current_group_files))]
        if not all(w > 0 and h > 0 for w, h in dims):
            return
        landscape = all(w >= h for w, h in dims)
        mixed = any((d[0] >= d[1]) != (dims[0][0] >= dims[0][1]) for d in dims[1:])
        vertical = bool(landscape or mixed)
        if vertical == self._vertical_orientation_mode:
            return
        old_sizes = self._active_video_splitter.sizes()
        n_show = max(2, len(self.current_group_files))
        for pane in self.video_panes:
            self.video_layout_host_layout.removeWidget(pane)
            pane.setParent(None)
        old_splitter = self._active_video_splitter
        self.video_layout_host_layout.removeWidget(old_splitter)
        old_splitter.setParent(None)
        self._active_video_splitter = (
            self.video_stack_splitter if vertical else self.video_pair_splitter)
        for pane in self.video_panes:
            self._active_video_splitter.addWidget(pane)
        self.video_layout_host_layout.addWidget(self._active_video_splitter)
        self._active_video_splitter.setSizes(
            [max(1, (sum(old_sizes) or n_show) // n_show)] * n_show)
        self._vertical_orientation_mode = vertical

    def _open_video_capture(self, idx, path):
        try:
            import cv2
            self._close_video_capture(idx)
            cap = cv2.VideoCapture(path)
            if not cap.isOpened():
                self.video_widgets[idx].setText("无法打开该视频的预览流")
                self.video_time_labels[idx].setText("读取失败")
                return False
            self.video_caps[idx] = cap
            fps = float(cap.get(cv2.CAP_PROP_FPS) or 25.0)
            if not 1.0 <= fps <= 240.0:
                fps = 25.0
            self.video_fps[idx] = fps
            total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
            duration_ms = int(total / fps * 1000) if total > 0 else 0
            self.video_sliders[idx].setRange(0, duration_ms)
            self.video_sliders[idx].setValue(0)
            self.video_sliders[idx].set_match_range(None, None, duration_ms)
            self.video_time_labels[idx].setText(f"00:00 / {self._format_ms(duration_ms)}")
            self._read_video_frame(idx)
            self.video_widgets[idx].setToolTip(f"OpenCV 播放源：{path}")
            return True
        except Exception as e:
            self.video_widgets[idx].setText("视频解码失败")
            self.video_time_labels[idx].setText("读取失败")
            self.video_widgets[idx].setToolTip(str(e))
            self.append_log(f"视频打开失败：{path}（{e}）", "warn")
            return False

    def _close_video_capture(self, idx):
        cap = self.video_caps[idx] if idx < len(self.video_caps) else None
        if cap is not None:
            try:
                cap.release()
            except Exception:
                pass
        if idx < len(self.video_caps):
            self.video_caps[idx] = None
        if idx < len(self.video_playing):
            self.video_playing[idx] = False
            self.video_play_buttons[idx].setIcon(make_icon("play", TEXT_PRIMARY, 12))
            self.video_play_buttons[idx].setToolTip("播放")

    def _read_video_frame(self, idx):
        cap = self.video_caps[idx]
        if cap is None:
            return False
        try:
            import cv2
            ok, frame = cap.read()
            if not ok or frame is None:
                self.video_playing[idx] = False
                self._sync_play_buttons()
                return False
            raw_h, raw_w = frame.shape[:2]
            if self.video_dimensions[idx] != (raw_w, raw_h):
                self.video_dimensions[idx] = (raw_w, raw_h)
                self._adapt_video_pair_layout()
            rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
            h, w, ch = rgb.shape
            image = QImage(rgb.data, w, h, ch * w, QImage.Format_RGB888).copy()
            pix = QPixmap.fromImage(image).scaled(
                self.video_widgets[idx].size(), Qt.KeepAspectRatio, Qt.SmoothTransformation)
            self.video_widgets[idx].setPixmap(pix)
            position_ms = int(cap.get(cv2.CAP_PROP_POS_MSEC) or
                              cap.get(cv2.CAP_PROP_POS_FRAMES) / self.video_fps[idx] * 1000)
            self._on_video_position(idx, position_ms)
            return True
        except Exception as e:
            self.video_playing[idx] = False
            self.video_time_labels[idx].setText("解码错误")
            self.video_widgets[idx].setToolTip(str(e))
            self._sync_play_buttons()
            return False

    def _toggle_video(self, idx):
        if self.video_caps[idx] is None:
            self.video_time_labels[idx].setText("未加载视频")
            return
        if self.video_playing[idx]:
            self.video_playing[idx] = False
        else:
            self.video_playing[idx] = True
            if len(self.current_group_files) > 1:
                for other in range(len(self.current_group_files)):
                    if other != idx and self.video_caps[other] is not None:
                        self.video_playing[other] = True
            self._sync_master_idx = idx
            self._frame_timer.start()
        self._sync_play_buttons()

    def _sync_play_buttons(self):
        for i, playing in enumerate(self.video_playing):
            btn = self.video_play_buttons[i]
            btn.setIcon(make_icon("pause" if playing else "play",
                                  "#FFFFFF" if playing else TEXT_PRIMARY, 12))
            btn.setToolTip("暂停" if playing else "播放")
        if not any(self.video_playing):
            self._frame_timer.stop()

    def _seek_video(self, idx, position):
        cap = self.video_caps[idx]
        if cap is None:
            return
        self._sync_master_idx = idx
        self._seek_capture_ms(idx, position)
        if len(self.current_group_files) < 2 or self._player_sync_busy:
            return
        ranges = [self.current_match_ranges.get(p) for p in self.current_group_files]
        self._player_sync_busy = True
        for other in range(len(self.current_group_files)):
            if other == idx or self.video_caps[other] is None:
                continue
            desired = int(position)
            if ranges[idx] and ranges[other]:
                relative = position - int(ranges[idx][0] * 1000)
                desired = int(ranges[other][0] * 1000) + relative
            self._seek_capture_ms(other, max(0, desired))
        self._player_sync_busy = False

    def _seek_capture_ms(self, idx, position):
        cap = self.video_caps[idx]
        if cap is None:
            return
        try:
            import cv2
            cap.set(cv2.CAP_PROP_POS_MSEC, max(0, int(position)))
            self._read_video_frame(idx)
        except Exception as e:
            self.video_time_labels[idx].setText("定位失败")
            self.video_widgets[idx].setToolTip(str(e))

    def _read_playing_frames(self):
        if not any(self.video_playing):
            self._frame_timer.stop()
            return
        source = self._sync_master_idx
        if self.video_caps[source] is not None and self.video_playing[source]:
            self._read_video_frame(source)
            source_pos = self.video_sliders[source].value()
            ranges = [self.current_match_ranges.get(p) for p in self.current_group_files]
            for target in range(len(self.current_group_files)):
                if target == source:
                    continue
                if self.video_caps[target] is None or not self.video_playing[target]:
                    continue
                if ranges[source] and ranges[target]:
                    relative = source_pos - int(ranges[source][0] * 1000)
                    desired = int(ranges[target][0] * 1000) + relative
                else:
                    desired = source_pos
                if desired >= self.video_sliders[target].maximum():
                    self.video_playing[target] = False
                else:
                    self._seek_capture_ms(target, max(0, desired))
            if source_pos >= self.video_sliders[source].maximum():
                self.video_playing[source] = False
                self._frame_timer.stop()
            self._sync_play_buttons()

    def _on_video_duration(self, idx, duration):
        pass

    def _sync_video_positions(self):
        return

    def _on_video_position(self, idx, position):
        slider = self.video_sliders[idx]
        if not slider.isSliderDown():
            slider.setValue(int(position))
        self.video_time_labels[idx].setText(
            f"{self._format_ms(position)} / {self._format_ms(slider.maximum())}")

    def _show_preview(self, path):
        media = getattr(self, "_path_media", {}).get(path)
        info_lines = [f"路径：{path}"]
        if media:
            meta_parts = [f"大小：{media.size_str}", f"修改：{media.mtime_str}"]
            meta_parts.append(
                f"MD5：{media.md5[:16]}…" if media.md5 else "MD5：快速指纹跳过")
            pts = media.extra.get("sig_points")
            if pts:
                step = media.extra.get("sig_step")
                meta_parts.append(f"指纹：{pts} 点/{step}s")
            crop = media.extra.get("sig_crop")
            if crop:
                meta_parts.append(f"有效画面：{crop[2] - crop[0]}×{crop[3] - crop[1]}")
            info_lines.append("   ·   ".join(meta_parts))
            if media.ocr_text:
                info_lines.append(f"OCR：{media.ocr_text[:90]}")
        self.preview_info.setText("\n".join(info_lines))

        try:
            if media and media.media_type == "image":
                pix = QPixmap(path)
                for idx in range(len(self.video_caps)):
                    self._close_video_capture(idx)
                self.current_group_files = []
                self.current_match_ranges = {}
                self.preview_stack.setCurrentWidget(self.preview_image_label)
                self._preview_source_pixmap = pix
                if pix.isNull():
                    self.preview_image_label.setText("无法加载图片预览")
                else:
                    self.preview_image_label.setPixmap(self._scaled(pix))
                self.detail_tabs.setCurrentWidget(self.preview_box)
            else:
                self._show_single_video(path)
        except Exception as e:
            self.preview_image_label.setPixmap(QPixmap())
            self._preview_source_pixmap = QPixmap()
            self.preview_image_label.setText(f"预览失败：{e}")
            self.preview_stack.setCurrentWidget(self.preview_image_label)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._adapt_tree_columns()
        if hasattr(self, "preview_image_label"):
            pixmap = self.preview_image_label.pixmap()
            if pixmap is not None and not pixmap.isNull():
                self._refresh_image_preview()

    def _refresh_image_preview(self):
        if (self.preview_stack.currentWidget() is self.preview_image_label
                and not self._preview_source_pixmap.isNull()):
            self.preview_image_label.setPixmap(self._scaled(self._preview_source_pixmap))

    def _scaled(self, pix):
        area = self.preview_image_label.size()
        w = max(200, area.width() - 8)
        h = max(200, area.height() - 8)
        return pix.scaled(QSize(w, h), Qt.KeepAspectRatio, Qt.SmoothTransformation)

    def _grab_video_frame(self, path):
        try:
            import cv2
            cap = cv2.VideoCapture(path)
            if not cap.isOpened():
                cap.release()
                return None
            total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
            if total > 0:
                cap.set(cv2.CAP_PROP_POS_FRAMES, total // 2)
            ok, frame = cap.read()
            cap.release()
            if not ok or frame is None:
                return None
            rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
            h, w, ch = rgb.shape
            img = QImage(rgb.data, w, h, ch * w, QImage.Format_RGB888)
            return QPixmap.fromImage(img.copy())
        except Exception:
            return None

    # ================= 批量处理 =================
    def _checked_media(self):
        checked = []
        root = self.tree.invisibleRootItem()
        for i in range(root.childCount()):
            top = root.child(i)
            for j in range(top.childCount()):
                child = top.child(j)
                if child.checkState(0) == Qt.Checked:
                    path = child.data(0, Qt.UserRole)
                    if path:
                        checked.append((child, path))
        return checked

    def _set_delete_selection_state(self, count: int):
        has_sel = count > 0
        self.btn_delete.setProperty("hasSelection", has_sel)
        self.btn_delete.setIcon(make_icon("trash", "#FFFFFF" if has_sel else SEM_ROSE, 14))
        self.btn_delete.setText(f"移入废纸篓 ({count})" if has_sel else "移入废纸篓")
        self.btn_delete.style().unpolish(self.btn_delete)
        self.btn_delete.style().polish(self.btn_delete)

    def _update_selection_summary(self, *_args):
        checked = self._checked_media()
        total = 0
        for _child, path in checked:
            media = getattr(self, "_path_media", {}).get(path)
            try:
                total += media.size if media else os.path.getsize(path)
            except OSError:
                pass
        if checked:
            self.selection_summary.setText(
                f"已勾选 {len(checked)} 个副本 · 预计释放 {format_size(total)} · "
                "每个可删除分组至少保留 1 份，默认移入废纸篓")
            self.selection_summary.setVisible(True)
            self._set_delete_selection_state(len(checked))
        else:
            self.selection_summary.setVisible(False)
            self._set_delete_selection_state(0)

    def on_select_copies(self):
        if not self.result:
            return
        count, skipped = 0, 0
        root = self.tree.invisibleRootItem()
        for i in range(root.childCount()):
            top = root.child(i)
            if not top.data(0, Qt.UserRole + 3):
                skipped += 1
                continue
            keep_idx = top.data(0, Qt.UserRole + 13)
            for j in range(top.childCount()):
                child = top.child(j)
                idx = child.data(0, Qt.UserRole + 1)
                if idx is not None and idx != keep_idx:
                    child.setCheckState(0, Qt.Checked)
                    count += 1
                else:
                    child.setCheckState(0, Qt.Unchecked)
        msg = f"已自动选中 {count} 个副本文件。"
        if skipped:
            msg += f"（已跳过 {skipped} 个「片段包含」类分组，它们不是副本）"
        self.append_log(msg, "info")
        self._update_selection_summary()

    def on_batch_delete(self):
        checked = self._checked_media()
        if not checked:
            QMessageBox.information(self, "提示", "请先勾选要删除的文件（可用「选中副本」一键勾选）。")
            return

        from core.feedback import is_ignored
        for i in range(self.tree.topLevelItemCount()):
            top = self.tree.topLevelItem(i)
            if not top.data(0, Qt.UserRole + 3):
                continue
            selected_paths = [top.child(j).data(0, Qt.UserRole)
                              for j in range(top.childCount())
                              if top.child(j).checkState(0) == Qt.Checked]
            member_paths = [top.child(j).data(0, Qt.UserRole)
                            for j in range(top.childCount())]
            if any(is_ignored(a, b) for ii, a in enumerate(member_paths)
                   for b in member_paths[ii + 1:]):
                QMessageBox.warning(
                    self, "反馈冲突保护",
                    "本组包含曾标记为「不是重复」的视频对。请勿按该混合分组批量删除；"
                    "重新扫描后程序会按反馈拆开分组。")
                return
            if len(selected_paths) >= top.childCount():
                QMessageBox.warning(
                    self, "无法删除",
                    "每个重复分组必须至少保留一份文件。请取消其中一项的勾选。")
                return

        sizes_by_path = {}
        for _child, path in checked:
            media = getattr(self, "_path_media", {}).get(path)
            try:
                sz = media.size if media else os.path.getsize(path)
            except OSError:
                sz = 0
            sizes_by_path[path] = sz

        audit = {}
        keep_names = []
        for i in range(self.tree.topLevelItemCount()):
            top = self.tree.topLevelItem(i)
            if not top.data(0, Qt.UserRole + 3):
                continue
            has_checked = any(top.child(j).checkState(0) == Qt.Checked
                              for j in range(top.childCount()))
            if not has_checked:
                continue
            k = top.data(0, Qt.UserRole + 13)
            kept_child = top.child(k) if isinstance(k, int) and k < top.childCount() else None
            kept_path = kept_child.data(0, Qt.UserRole) if kept_child else ""
            audit[id(top)] = {
                "group_kind": str(top.data(0, Qt.UserRole + 2) or ""),
                "kept_path": kept_path or "",
            }
            if kept_path:
                keep_names.append(os.path.basename(kept_path))

        from core.trash import backend as _trash_backend
        dlg = DeleteConfirmDialog(
            self,
            paths=[p for _c, p in checked],
            sizes=[sizes_by_path.get(p, 0) for _c, p in checked],
            keep_names=keep_names,
            root_dir=self.path_edit.text().strip() or (self.worker.root if self.worker else ""),
            trash_available=_trash_backend() != "permanent")
        if dlg.exec_() != QDialog.Accepted:
            return
        permanent = bool(dlg.permanent())
        action = "已永久删除" if permanent else "已移入废纸篓"

        from core.trash import move_to_trash, remove_permanently

        deleted, freed, failed = 0, 0, 0
        audit_records = []
        for child, path in checked:
            try:
                size = os.path.getsize(path)
                if permanent:
                    ok, method, detail = remove_permanently(path)
                else:
                    ok, method, detail = move_to_trash(path)
                    if not ok or method != "trash":
                        raise OSError(detail or
                                      "无法移入废纸篓；为保护文件，本次不会永久删除。")
                parent = child.parent()
                info = audit.get(id(parent)) if parent is not None else None
                deleted += 1
                freed += size
                audit_records.append({
                    "path": path, "size": size,
                    "backend": method + (":permanent" if permanent else ""),
                    "group_kind": (info or {}).get("group_kind", ""),
                    "kept_path": (info or {}).get("kept_path", ""),
                })
                if parent:
                    parent.removeChild(child)
                self.append_log(
                    f"{'已永久删除' if permanent else '已移入废纸篓'}：{path}", "info")
            except FileNotFoundError:
                self.append_log(f"文件已不存在：{path}", "warn")
                parent = child.parent()
                if parent:
                    parent.removeChild(child)
            except Exception as e:
                failed += 1
                self.append_log(f"删除失败：{path}（{e}）", "error")

        if audit_records:
            from core.trash import write_log
            try:
                log_file = write_log(audit_records)
                self.append_log(f"删除审计已写入：{log_file}", "info")
            except Exception as e:
                self.append_log(f"删除审计写入失败：{e}", "warn")

        self._reconcile_after_delete(deleted)
        self.append_log(
            f"处理完成：{'永久删除' if permanent else '移入废纸篓'} {deleted} 个，"
            f"约 {format_size(freed)}，失败 {failed} 个。", "info")
        QMessageBox.information(
            self, "完成",
            f"{action} {deleted} 个，约 {format_size(freed)}，失败 {failed} 个。")

    def _reconcile_after_delete(self, deleted_count):
        if not self.result:
            return
        groups = []
        for i in range(self.tree.topLevelItemCount()):
            top = self.tree.topLevelItem(i)
            kind = top.data(0, Qt.UserRole + 2)
            deletable = bool(top.data(0, Qt.UserRole + 3))
            remaining = []
            for j in range(top.childCount()):
                child = top.child(j)
                path = child.data(0, Qt.UserRole)
                media = getattr(self, "_path_media", {}).get(path)
                if media and os.path.exists(path):
                    remaining.append(media)
            if len(remaining) >= (2 if deletable else 1):
                groups.append(DuplicateGroup(
                    kind=kind, files=remaining, detail=top.toolTip(0),
                    match_ranges={p: r for p, r in
                                  (top.data(0, Qt.UserRole + 4) or {}).items()
                                  if any(m.path == p for m in remaining)},
                    match_offset=top.data(0, Qt.UserRole + 6),
                    match_shared_sec=top.data(0, Qt.UserRole + 7),
                    advice=str(top.data(0, Qt.UserRole + 9) or ""),
                    confidence=float(top.data(0, Qt.UserRole + 10) or 1.0),
                    warning=str(top.data(0, Qt.UserRole + 11) or ""),
                    manual_keep=str(top.data(0, Qt.UserRole + 12) or "")))
        self.result.groups = groups
        self._all_detected_groups = list(groups)
        self._unfiltered_groups = list(groups)
        self.result.total_media = max(0, self.result.total_media - deleted_count)
        self._path_media = {m.path: m for g in groups for m in g.files}
        self._populate_tree(self.result)
        self._update_stats(
            self.result.total_media,
            self.result.redundant_copy_count,
            self.result.similar_video_count,
            self.result.wasted_bytes)
        self._update_selection_summary()

    def on_open_dir(self):
        item = self.tree.currentItem()
        if not item:
            QMessageBox.information(self, "提示", "请先在列表中选择一个文件。")
            return
        path = item.data(0, Qt.UserRole)
        if not path:
            QMessageBox.information(self, "提示", "请选择具体文件（非分组标题）。")
            return
        self._reveal_in_file_manager(path)

    def _reveal_in_file_manager(self, path):
        try:
            if sys.platform == "darwin":
                subprocess.run(["open", "-R", path])
            elif sys.platform.startswith("win"):
                subprocess.run(["explorer", "/select,", os.path.normpath(path)])
            else:
                subprocess.run(["xdg-open", os.path.dirname(path)])
        except Exception as e:
            self.append_log(f"打开文件夹失败：{e}", "error")

    def on_export(self):
        if not self.result or not self.result.groups:
            QMessageBox.information(self, "提示", "当前没有可导出的重复结果。")
            return

        path, selected = QFileDialog.getSaveFileName(
            self, "导出重复清单", "重复清单",
            "Excel 文件 (*.xlsx);;文本文件 (*.txt)")
        if not path:
            return

        try:
            if path.lower().endswith(".xlsx") or "xlsx" in selected:
                if not path.lower().endswith(".xlsx"):
                    path += ".xlsx"
                exporter.export_excel(self.result, path)
            else:
                if not path.lower().endswith(".txt"):
                    path += ".txt"
                exporter.export_txt(self.result, path)
            self.append_log(f"清单已导出：{path}", "info")
            QMessageBox.information(self, "完成", f"清单已导出到：\n{path}")
        except ImportError:
            txt_path = os.path.splitext(path)[0] + ".txt"
            exporter.export_txt(self.result, txt_path)
            self.append_log(f"未安装 openpyxl，已改为导出 TXT：{txt_path}", "warn")
            QMessageBox.information(self, "已降级导出", f"已导出为 TXT：\n{txt_path}")
        except Exception as e:
            self.append_log(f"导出失败：{e}", "error")
            QMessageBox.critical(self, "错误", f"导出失败：{e}")

    # ================= 日志 =================
    def append_log(self, msg, level="info"):
        if level == "ocr":
            self._ocr_log_count += 1
            if self._ocr_log_count >= 50:
                self.append_log(f"视频进度：本批已处理 {self._ocr_log_count} 个", "info")
                self._ocr_log_count = 0
            return
        color = LOG_COLORS.get(level, "#B6C0D1")
        tag = {"info": "INFO", "warn": "WARN", "error": "ERR ", "ocr": "OCR "}.get(level, "INFO")
        self.log_view.append(
            f'<span style="color:#5E6778">[{tag}]</span> '
            f'<span style="color:{color}">{self._escape(msg)}</span>')
        sb = self.log_view.verticalScrollBar()
        sb.setValue(sb.maximum())

    @staticmethod
    def _escape(text):
        return (text.replace("&", "&amp;").replace("<", "&lt;")
                .replace(">", "&gt;"))

    def closeEvent(self, event):
        if self.worker and self.worker.isRunning():
            reply = QMessageBox.question(
                self, "扫描仍在运行",
                "扫描尚未完成。停止扫描并退出？当前扫描进度不会保留。",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
            if reply != QMessageBox.Yes:
                event.ignore()
                return
            self.worker.stop()
            self.phase_label.setText("正在安全停止…")
            if not self.worker.wait(3000):
                QMessageBox.information(
                    self, "正在停止",
                    "当前文件处理尚未结束，窗口保持打开。任务停止后可再次退出。")
                event.ignore()
                return
        self._flush_ocr_log()
        self._layout_timer.stop()
        self._flush_ocr_log_timer.stop()
        event.accept()
