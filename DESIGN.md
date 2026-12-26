# Design System — MediaDedup

## Visual Direction

**Calibrated Darkroom Screening Suite**（暗房专业审片台）— 为本地图片与视频离线查重工具构建的克制、高对比度 macOS 深色工作台。

- **核心原则**：彻底摒弃传统 PyQt5 的灰蓝套盒式表单风格，改用无色偏校准中性暗色阶与 1px 结构分割线，让图片和视频画面保持真实色彩并占据视觉主角，控制栏退居次位。
- **平台适配**：面向 macOS Retina 高分屏（启用 `AA_UseHighDpiPixmaps` / `AA_EnableHighDpiScaling`），全套 2× 矢量图标与自定义高分指示器，杜绝 Unicode 替代符与系统暗色下原生控件失真。

## Color Tokens (`ui/theme.py`)

### Calibrated Neutral Tonal Ramp

| Role | Token | Hex | Usage |
|---|---|---|---|
| Media Stage | `BG_STAGE` | `#08090C` | 图片/视频审片背景、日志区、输入框底 |
| Root Ground | `BG_GROUND` | `#0D0F13` | 主窗口底层、参数微条 |
| Studio Chrome | `BG_CHROME` | `#12141A` | 顶栏、底栏、统计带、标签页头、确认弹窗底 |
| Workspace Plane | `BG_PANEL` | `#151820` | 左侧重复分组树、空态区域 |
| Elevated Surface | `BG_ELEVATED` | `#1B1F29` | 按钮、下拉框、分组标题带、胶囊徽标 |
| Hover / Active | `BG_HOVER` / `BG_ACTIVE` | `#222733` / `#2A3040` | 控件悬停与按压态 |
| Structural Hairline | `BORDER_HAIRLINE` | `#222631` | 1px 区域分割线（替代嵌套圆角框） |
| Control Border | `BORDER_CONTROL` / `BORDER_STRONG` | `#2E3442` / `#414A5E` | 交互控件描边与悬停描边 |

### Typography Ink

| Role | Token | Hex |
|---|---|---|
| Primary | `TEXT_PRIMARY` | `#F2F4F8` |
| Secondary | `TEXT_SECONDARY` | `#A9B3C4` |
| Muted / Meta | `TEXT_MUTED` | `#8C96A8` |
| Disabled | `TEXT_DISABLED` | `#646D7F` |

### Disciplined Semantic Palette

| Meaning | Foreground | Soft Pill BG | Border | Usage |
|---|---|---|---|---|
| Primary Action & Focus | `#2563EB` / `#3B82F6` | `#152540` | `#254B82` | 「开始扫描」、当前选中指示、播放头焦点 |
| Safe / Reclaimable / Match | `#34D399` | `#0F2921` | `#1D5944` | 可释放空间、`保留` 徽章、完全相同图片、视频匹配时间轴高亮 |
| Same-Content Video | `#38BDF8` | `#0D2433` | `#1C4F6E` | 同一内容视频、相似视频统计 |
| Protected / Segment / Review | `#FBBF24` / `#FB923C` | `#2A200E` | `#664C1A` | `勿自动删` / `人工复核` 徽章、片段包含类分组 |
| OCR / Similar Image | `#A78BFA` | `#1F1933` | `#4C3B80` | 相似图片、字幕相似分组 |
| Destructive / Queued Trash | `#F87171` / `#DC2626` | `#2C1618` | `#6E2E33` | 已勾选待删副本高亮、「移入废纸篓」激活态、永久删除警示 |

## Typography

- **UI 字体栈**：`".AppleSystemUIFont", "PingFang SC", "SF Pro Text", "Helvetica Neue", Arial`（正文 13px，次级控件 12px，元信息/表头/胶囊 11px）。
- **等宽数据字体**：`"Menlo", Monaco`（用于文件体积、时间戳、同源占比数值、时间码与统计计数，确保纵向数字对齐与零字体别名扫描延迟）。

## Spatial Architecture (`ui/main_window.py`)

1. **顶部一体化工具栏（56px）**：品牌图标 + `MediaDedup` + `离线` 徽标 | 一体化路径命令胶囊（支持 Finder 拖入目录） | `开始扫描`（主按钮）、`停止`、`清空`。
2. **紧凑参数微条（38px）**：同源占比滑块与实时等宽读数、最小体积过滤（KB）、`GPU 硬解` 与 `字幕 OCR` 开关、右侧解码通道状态徽标。
3. **无边框左右主分栏**：
   - **左区（决策列表）**：52px 内联四项统计带（无套盒）→ 筛选搜索栏 → 非重复反馈微条与分组计数 → 自定义绘制分组树（`DuplicateTreeDelegate`）或几何矢量空态视图（`EmptyState`）。
   - **右区（深色审片台）**：无缝顶栏标签切换「媒体预览 / 运行日志」；暗房画布支持大图自适应与最多 4 路同步视频对照（`MatchTimeline` 高亮共享区间 + 置顶播放头手柄），底部固定 64px 元数据检视条。
4. **底部批处理与进度栏**：可展开的勾选释放空间绿条（仅勾选时出现）+ 保留策略、选中副本、移入废纸篓（选中副本后自动切换醒目警示红）、在访达中显示、导出清单 + 右侧极细 4px 进度条与阶段状态。

## Custom Components & Assets

- **`ui/theme.py` (`apply_darkroom_theme` & `_DarkroomProxyStyle`)**：在应用启动与主窗口初始化阶段统一启用 `Fusion` 代理样式 + 校准暗色 `QPalette` + macOS `NSAppearanceNameDarkAqua`，杜绝浅色系统下窗口标题栏与 `QMessageBox` 白底白字串色，并为全部系统消息弹窗自动替换 2× Retina 矢量图标；`QWidget` 透明规则置于 `QDialog / QMessageBox` 之前以保证弹窗底色不被覆盖。
- **`ui/icons.py`**：基于 `QPainter` / `QPainterPath` 的 2× Retina 矢量图标工厂（零 `QtSvg` 打包依赖），并在纯 ASCII 临时目录自动生成高分 QSS 指示器资源（含默认蓝与永久删除警示红双色复选框、下拉箭头、树展开箭头），彻底规避 macOS iCloud 中文路径下 Qt5 QSS 资源加载失败问题。
- **`ui/delegates.py` (`DuplicateTreeDelegate`)**：分组行绘制语义彩色类型胶囊、成员计数与保护徽标；文件行按可删除标记决定是否绘制复选框（不可删组彻底无勾选框），将保留项渲染为精致翡翠绿 `保留` 胶囊，选中行与待删行次级文字分别采用冷蓝/暖玫提亮色（满足 WCAG AA ≥ 4.5:1），路径采用中间省略（`ElideMiddle`）；窄屏（`< 640px`）自动隐藏修改时间列。
- **`ui/widgets.py`**：暗房风格 `Banner`、`EmptyState` 与独立主题化 `DeleteConfirmDialog`（默认废纸篓警示红语义统一、双列指标摘要卡、按钮置顶向下展开的相对路径清单、未勾选克制/勾选后警示红复选框与升级提示、永久删除二次确认）。
- **`assets/MediaDedup.icns` & `assets/MediaDedup_icon.png`**：遵循 Apple macOS HIG 圆角矩形规范生成的 1024×1024 多分辨率应用图标（黑曜石磨砂底板 + 半透明胶片副本层 + 蓝宝石已验证主帧）。
