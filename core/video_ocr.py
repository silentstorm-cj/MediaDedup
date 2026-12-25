"""视频 OCR 识别层：截取关键帧 -> OCR 识别 -> 生成文本特征 -> 文本相似度。

流程：
    1. 用 OpenCV 打开视频，定位片头(10%)、中段(50%)、片尾(90%)三帧；
    2. 对每帧调用 OCR 引擎识别文字，整合为该视频的文本特征；
    3. 通过 difflib 计算两段文本相似度（0~1），达到阈值判为「OCR 内容相似」。

OCR 引擎（按优先级自动选择，前者不可用才回退到后者）：
    - 首选 Apple Vision（macOS 原生，经由 ocrmac 桥接）：系统级模型，中英文精度高，
      Neural Engine 硬件加速、速度快、完全离线、依赖极小，是 macOS 上的最佳选择；
    - 回退 easyocr（纯离线神经网络，跨平台，但依赖 torch 体积大）；
    - 再回退 pytesseract（需系统安装 tesseract-ocr）；
    - 全部不可用时，OCR 功能自动禁用，仅保留 MD5 完全重复判定，不影响主流程。

异常全覆盖：损坏视频、无法解码帧、OCR 引擎缺失均安全降级并记录日志。
"""

import difflib
import re

# ---- 依赖探测：全部为软依赖，缺失时优雅降级 ----
try:
    import cv2  # OpenCV，用于关键帧截取
    _HAS_CV2 = True
except Exception:
    _HAS_CV2 = False

try:
    import numpy as np
    _HAS_NUMPY = True
except Exception:
    _HAS_NUMPY = False


def _locate_tesseract(pytesseract):
    """定位 tesseract 二进制并设置给 pytesseract。

    打包为 .app 后，进程 PATH 通常不包含 Homebrew 目录，导致找不到
    tesseract。这里依次尝试 PATH 与常见安装路径。
    """
    import os
    import shutil

    # 1) 优先使用 PATH 中的 tesseract
    found = shutil.which("tesseract")
    if found:
        pytesseract.pytesseract.tesseract_cmd = found
        return

    # 2) 逐个尝试常见安装路径（Apple Silicon / Intel / Linux）
    candidates = [
        "/opt/homebrew/bin/tesseract",   # macOS Apple Silicon (Homebrew)
        "/usr/local/bin/tesseract",      # macOS Intel (Homebrew)
        "/usr/bin/tesseract",            # Linux
    ]
    for path in candidates:
        if os.path.exists(path):
            pytesseract.pytesseract.tesseract_cmd = path
            return


class OCREngine:
    """OCR 引擎封装，惰性初始化，自动在 Apple Vision / easyocr / pytesseract 间选择。"""

    def __init__(self, langs=("ch_sim", "en"),
                 vision_langs=("zh-Hans", "en-US"), on_log=None):
        self.langs = list(langs)              # easyocr 语言代码
        self.vision_langs = list(vision_langs)  # Apple Vision 语言偏好
        self.on_log = on_log
        self._reader = None          # easyocr.Reader 实例
        self._ocrmac = None          # ocrmac 模块引用
        self._backend = None         # "apple_vision" / "easyocr" / "pytesseract" / None
        self._initialized = False

    def _log(self, msg, level="info"):
        if self.on_log:
            self.on_log(msg, level)

    @property
    def available(self) -> bool:
        """OCR 是否可用（惰性初始化后判断）。"""
        if not self._initialized:
            self._init_backend()
        return self._backend is not None

    def _init_backend(self):
        """按优先级初始化 OCR 后端：Apple Vision -> easyocr -> pytesseract。"""
        self._initialized = True

        # 方案一：Apple Vision（macOS 原生，首选）
        try:
            from ocrmac import ocrmac
            self._ocrmac = ocrmac
            self._backend = "apple_vision"
            self._log("已启用 Apple Vision (ocrmac) 作为 OCR 引擎。", "info")
            return
        except Exception as e:
            self._log(f"Apple Vision 不可用（{e}），尝试 easyocr...", "warn")

        # 方案二：easyocr（纯离线）
        try:
            import easyocr
            self._log("正在加载 easyocr 模型（首次运行需下载，请稍候）...", "info")
            # gpu=False 保证无显卡环境也能离线运行
            self._reader = easyocr.Reader(self.langs, gpu=False, verbose=False)
            self._backend = "easyocr"
            self._log("easyocr 模型加载完成。", "info")
            return
        except Exception as e:
            self._log(f"easyocr 不可用（{e}），尝试 pytesseract...", "warn")

        # 方案三：pytesseract（需系统级 tesseract）
        try:
            import pytesseract
            from PIL import Image  # noqa: F401  仅确认依赖存在
            # 打包后的 .app 可能不含 Homebrew 的 PATH，主动探测 tesseract 二进制
            _locate_tesseract(pytesseract)
            # 触发一次调用以确认二进制存在
            pytesseract.get_tesseract_version()
            self._pytesseract = pytesseract
            self._backend = "pytesseract"
            self._log("已启用 pytesseract 作为 OCR 引擎。", "info")
            return
        except Exception as e:
            self._log(f"pytesseract 也不可用（{e}）。OCR 功能将禁用，"
                      f"仅进行 MD5 完全重复判定。", "warn")
            self._backend = None

    def recognize(self, frame) -> str:
        """对单帧图像（BGR ndarray）执行 OCR，返回识别文本。"""
        if not self.available:
            return ""
        try:
            if self._backend == "apple_vision":
                # Apple Vision 需 PIL.Image：将 BGR 帧转为 RGB 后送入
                from PIL import Image
                if _HAS_CV2:
                    rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
                else:
                    rgb = frame[:, :, ::-1]  # 无 cv2 时手动翻转通道
                pil = Image.fromarray(rgb)
                # recognize() 返回 [(text, confidence, bbox), ...]
                results = self._ocrmac.OCR(
                    pil, language_preference=self.vision_langs).recognize()
                return " ".join(t for t, _conf, _bbox in results)
            elif self._backend == "easyocr":
                # easyocr 直接吃 ndarray，detail=0 只返回文本列表
                lines = self._reader.readtext(frame, detail=0, paragraph=True)
                return " ".join(lines)
            elif self._backend == "pytesseract":
                from PIL import Image
                # BGR -> RGB
                if _HAS_CV2:
                    rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
                else:
                    rgb = frame
                img = Image.fromarray(rgb)
                return self._pytesseract.image_to_string(
                    img, lang="chi_sim+eng")
        except Exception as e:
            self._log(f"OCR 识别单帧失败：{e}", "warn")
        return ""


def extract_keyframes(video_path: str, count: int = 3, on_log=None):
    """均匀截取视频 count 帧关键帧，返回帧列表（BGR ndarray）。

    - count=3（默认）：兼容旧行为，供 OCR 取片头/中段/片尾；
    - count 较大（如 16）：供视觉指纹密集采样，覆盖全片。
    无法打开或解码的视频返回空列表。
    """
    if not _HAS_CV2:
        if on_log:
            on_log("未安装 opencv-python，无法截取视频帧。", "warn")
        return []

    count = max(1, count)
    frames = []
    cap = None
    try:
        cap = cv2.VideoCapture(video_path)
        if not cap.isOpened():
            if on_log:
                on_log(f"无法打开视频（可能损坏）：{video_path}", "warn")
            return []

        total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        # 均匀采样：取每个等分段的中心位置，跨度约 0.03~0.97
        positions = [(i + 0.5) / count for i in range(count)]

        if total <= 0:
            # 某些封装格式读不到总帧数：退化为顺序读前 count 帧
            for _ in range(count):
                ok, frame = cap.read()
                if not ok:
                    break
                frames.append(frame)
            return frames

        for ratio in positions:
            target = min(total - 1, max(0, int(total * ratio)))
            cap.set(cv2.CAP_PROP_POS_FRAMES, target)
            ok, frame = cap.read()
            if ok and frame is not None:
                frames.append(frame)
    except Exception as e:
        if on_log:
            on_log(f"截取关键帧失败，已跳过：{video_path}（{e}）", "warn")
    finally:
        if cap is not None:
            cap.release()
    return frames


def ocr_text_from_frames(frames, engine, max_frames: int = 3) -> str:
    """对已提取的帧做 OCR，整合为归一化文本。

    若帧数多于 max_frames（视觉指纹会密集抽 16 帧），则均匀挑选
    max_frames 帧做 OCR，避免对每帧都跑 OCR 拖慢速度（OCR 仅作辅助）。
    """
    if not frames or engine is None or not engine.available:
        return ""
    if len(frames) <= max_frames:
        chosen = frames
    else:
        idx = [int(round(i * (len(frames) - 1) / (max_frames - 1)))
               for i in range(max_frames)]
        chosen = [frames[i] for i in sorted(set(idx))]
    texts = []
    for f in chosen:
        t = engine.recognize(f)
        if t:
            texts.append(t)
    return normalize_text(" ".join(texts))


def build_video_text(video_path: str, engine, on_log=None) -> str:
    """为单个视频生成 OCR 文本特征（向后兼容的便捷入口）。"""
    frames = extract_keyframes(video_path, count=3, on_log=on_log)
    return ocr_text_from_frames(frames, engine)


def normalize_text(text: str) -> str:
    """文本归一化：去除多余空白与不可见字符，便于相似度比较。"""
    if not text:
        return ""
    # 合并连续空白，去掉首尾
    text = re.sub(r"\s+", " ", text).strip()
    return text


def text_similarity(a: str, b: str) -> float:
    """计算两段文本的相似度（0~1）。

    使用 difflib.SequenceMatcher 比率，纯标准库、无外部依赖、离线可用。
    两段均为空时返回 0（无特征不判定相似）。
    """
    if not a or not b:
        return 0.0
    return difflib.SequenceMatcher(None, a, b).ratio()
