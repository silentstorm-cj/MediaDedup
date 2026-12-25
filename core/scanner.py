"""文件遍历层：递归扫描根目录，过滤出媒体文件并采集元信息。

设计要点：
    - 仅保留指定后缀的图片 / 视频文件；
    - 支持按最小文件大小阈值过滤极小文件；
    - 全程异常兜底：权限不足、超长路径、损坏 stat、符号链接等均安全跳过；
    - 通过回调实时汇报进度（已扫描数量、当前文件信息），供 UI 刷新。
"""

import os
from dataclasses import dataclass, field
from datetime import datetime

# ---- 支持的媒体后缀（全部小写，比对时统一转小写）----
IMAGE_EXTENSIONS = {
    ".jpg", ".jpeg", ".png", ".bmp", ".webp", ".gif", ".tiff", ".tif",
}
VIDEO_EXTENSIONS = {
    ".mp4", ".mkv", ".avi", ".mov", ".flv", ".wmv", ".rmvb",
}
ALL_EXTENSIONS = IMAGE_EXTENSIONS | VIDEO_EXTENSIONS


def format_size(size_bytes: float) -> str:
    """将字节数格式化为人类可读字符串。"""
    if size_bytes < 1024:
        return f"{int(size_bytes)} B"
    value = float(size_bytes)
    for unit in ("KB", "MB", "GB", "TB"):
        value /= 1024
        if value < 1024:
            return f"{value:.2f} {unit}"
    return f"{value:.2f} PB"


def format_time(timestamp: float) -> str:
    """时间戳 -> 可读字符串。"""
    try:
        return datetime.fromtimestamp(timestamp).strftime("%Y-%m-%d %H:%M:%S")
    except (OSError, ValueError, OverflowError):
        return "未知"


@dataclass
class MediaFile:
    """单个媒体文件的元数据容器。"""

    path: str                      # 绝对路径
    size: int                      # 字节数
    mtime: float                   # 修改时间戳
    media_type: str                # "image" 或 "video"
    md5: str = ""                  # 后续哈希层填充
    ocr_text: str = ""             # 视频 OCR 文本特征（图片不用）
    # 分组标签（重复比对层填充）：exact / ocr_similar / unique
    tag: str = "unique"
    extra: dict = field(default_factory=dict)

    @property
    def ext(self) -> str:
        return os.path.splitext(self.path)[1].lower()

    @property
    def name(self) -> str:
        return os.path.basename(self.path)

    @property
    def size_str(self) -> str:
        return format_size(self.size)

    @property
    def mtime_str(self) -> str:
        return format_time(self.mtime)


def classify(ext: str) -> str:
    """根据后缀返回媒体类型，非媒体返回空串。"""
    if ext in IMAGE_EXTENSIONS:
        return "image"
    if ext in VIDEO_EXTENSIONS:
        return "video"
    return ""


class MediaScanner:
    """递归媒体文件扫描器。

    用法::

        scanner = MediaScanner(min_size=0)
        files = scanner.scan(root, should_stop=lambda: flag,
                             on_progress=cb, on_log=log_cb)
    """

    def __init__(self, min_size: int = 0):
        # 忽略小于该字节数的文件（0 表示不过滤）
        self.min_size = max(0, int(min_size))

    def scan(self, root, should_stop=None, on_progress=None, on_log=None):
        """递归扫描 root，返回 MediaFile 列表。

        参数:
            root        : 根目录（支持中文 / 超长路径）。
            should_stop : 无参回调，返回 True 时提前终止扫描。
            on_progress : 回调 (count:int, media:MediaFile)，每发现一个媒体文件触发。
            on_log      : 回调 (msg:str, level:str)，输出扫描日志。
        """
        results: list[MediaFile] = []
        seen: set[str] = set()  # 去重（真实路径），避免符号链接重复计入

        def log(msg, level="info"):
            if on_log:
                on_log(msg, level)

        if not root or not os.path.isdir(root):
            log(f"无效的根目录：{root}", "error")
            return results

        log(f"开始递归扫描：{root}", "info")

        # topdown=True 便于在权限异常时跳过整棵子树
        for dirpath, dirnames, filenames in os.walk(root, topdown=True,
                                                    followlinks=False,
                                                    onerror=lambda e: log(
                                                        f"目录访问失败，已跳过：{e}", "warn")):
            if should_stop and should_stop():
                log("扫描被用户停止。", "warn")
                break

            for fname in filenames:
                if should_stop and should_stop():
                    break

                ext = os.path.splitext(fname)[1].lower()
                media_type = classify(ext)
                if not media_type:
                    continue  # 非媒体文件，过滤

                fpath = os.path.join(dirpath, fname)

                try:
                    # 跳过符号链接，避免死循环 / 重复
                    if os.path.islink(fpath):
                        continue

                    realpath = os.path.realpath(fpath)
                    if realpath in seen:
                        continue
                    seen.add(realpath)

                    st = os.stat(fpath)

                    # 空文件夹不产生文件；空文件（0 字节）视为损坏跳过
                    if st.st_size == 0:
                        log(f"跳过空文件：{fpath}", "warn")
                        continue

                    if self.min_size and st.st_size < self.min_size:
                        continue  # 低于阈值的极小文件

                    media = MediaFile(
                        path=fpath,
                        size=st.st_size,
                        mtime=st.st_mtime,
                        media_type=media_type,
                    )
                    results.append(media)

                    if on_progress:
                        on_progress(len(results), media)

                except PermissionError:
                    log(f"权限不足，已跳过：{fpath}", "warn")
                except OSError as e:
                    # 超长路径、损坏节点、设备错误等
                    log(f"无法读取文件，已跳过：{fpath}（{e}）", "warn")

        log(f"扫描完成，共发现 {len(results)} 个媒体文件。", "info")
        return results
