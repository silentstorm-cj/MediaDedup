"""后台工作线程：在独立线程执行「扫描 -> 哈希 -> 去重」，避免阻塞 UI。

通过 Qt 信号将进度、日志、统计与最终结果回传主线程。
所有耗时操作均在 run() 中串行执行，支持随时停止。
"""

from PyQt5.QtCore import QThread, pyqtSignal

from core.scanner import MediaScanner
from core.hasher import compute_md5_for_files, two_level_video_md5
from core.deduplicator import deduplicate
from core.video_ocr import OCREngine


class ScanWorker(QThread):
    """扫描 + 去重工作线程。"""

    # ---- 信号定义 ----
    sig_log = pyqtSignal(str, str)                 # (消息, 级别)
    sig_scan_progress = pyqtSignal(int, str)       # (已扫描数量, 当前文件描述)
    sig_phase = pyqtSignal(str)                    # 阶段名（用于进度条文案）
    sig_hash_progress = pyqtSignal(int, int)       # (完成, 总数)
    sig_ocr_progress = pyqtSignal(int, int)        # (完成, 总数)
    sig_finished = pyqtSignal(object)              # DedupResult
    sig_error = pyqtSignal(str)                    # 致命错误

    def __init__(self, root, min_size=0, similarity=0.8, hwaccel=False,
                 enable_ocr=False, parent=None):
        super().__init__(parent)
        self.root = root
        self.min_size = min_size
        self.similarity = similarity
        self.hwaccel = hwaccel
        self.enable_ocr = bool(enable_ocr)
        self._stop = False

    def stop(self):
        """请求停止（下一个检查点生效）。"""
        self._stop = True

    def should_stop(self):
        return self._stop

    def _log(self, msg, level="info"):
        self.sig_log.emit(msg, level)

    def run(self):
        try:
            # ===== 阶段 1：递归扫描 =====
            self.sig_phase.emit("扫描媒体文件")
            scanner = MediaScanner(min_size=self.min_size)

            def on_scan(count, media):
                desc = f"{media.path}  |  {media.size_str}  |  {media.mtime_str}"
                self.sig_scan_progress.emit(count, desc)

            files = scanner.scan(
                self.root, should_stop=self.should_stop,
                on_progress=on_scan, on_log=self._log)

            if self.should_stop():
                self.sig_finished.emit(None)
                return

            if not files:
                self._log("未发现任何媒体文件。", "warn")
                from core.deduplicator import DedupResult
                self.sig_finished.emit(DedupResult(
                    groups=[], total_media=0, total_size=0,
                    cancelled=self.should_stop(), scanned_count=0))
                return

            total_media = len(files)
            total_size = sum(f.size for f in files)
            images = [m for m in files if m.media_type == "image"]
            videos = [m for m in files if m.media_type == "video"]

            # ===== 索引维护：清掉磁盘上已删除的记录 =====
            from core import indexdb
            dropped = indexdb.drop_missing(self.root, [m.path for m in files])
            if dropped:
                self._log(f"索引清理：{dropped} 个文件已从磁盘删除，记录一并移除。",
                          "info")

            # ===== 阶段 2：计算哈希（图片全量 MD5 / 视频两级）=====
            # 按字节加权进度：大文件权重更高，进度条与真实耗时更贴合；
            # 图片需完整 MD5 才能精确去重，视频走两级（快速指纹分桶 +
            # 仅对疑似重复者做全量 MD5），避免对多 GB 视频全量读盘。
            self.sig_phase.emit("计算 MD5 哈希")
            total_bytes = total_size or 1
            bytes_done = 0

            def on_hash(done, total, media):
                nonlocal bytes_done
                bytes_done += getattr(media, "size", 0)
                self.sig_hash_progress.emit(bytes_done, total_bytes)

            images = compute_md5_for_files(
                images, should_stop=self.should_stop,
                on_progress=on_hash, on_log=self._log)

            if self.should_stop():
                self.sig_finished.emit(None)
                return

            videos = two_level_video_md5(
                videos, should_stop=self.should_stop,
                on_progress=on_hash, on_log=self._log)

            if self.should_stop():
                self.sig_finished.emit(None)
                return

            self._log(f"哈希完成：图片 {len(images)} 张，视频 {len(videos)} 个。", "info")

            # ===== 阶段 3：去重（图片 MD5 + 视频段级指纹）=====
            self.sig_phase.emit("段级指纹 / 重复比对")
            from core import videopipe, sigcache
            self._log(f"视频解码：{videopipe.describe()}"
                      f"{'（已启用 VideoToolbox 硬解）' if self.hwaccel else ''}",
                      "info")
            st = sigcache.stats()
            db = indexdb.stats()
            self._log(f"持久索引：{db['files']} 个文件 / {db['pairs']} 对已比对 / "
                      f"{indexdb.human(db['bytes'])}；指纹缓存 {st['entries']} 条。",
                      "info")
            prev = indexdb.last_run(self.root)
            if prev:
                import datetime
                when = datetime.datetime.fromtimestamp(prev["finished"]).strftime(
                    "%Y-%m-%d %H:%M")
                self._log(f"上次扫描（{when}）：{prev['media']} 个文件、"
                          f"{prev['groups']} 组重复。", "info")
            removed = sigcache.trim()
            if removed:
                self._log(f"签名缓存超过上限，已清理 {removed} 条最旧记录。", "info")
            dropped_idx = indexdb.prune()
            if dropped_idx:
                self._log(f"索引清理：{dropped_idx} 个超过 90 天未见的文件已移出索引。",
                          "info")
            if self.enable_ocr:
                ocr_engine = OCREngine(on_log=self._log)
            else:
                ocr_engine = None
                self._log("视频字幕 OCR 回退：已关闭（默认关闭以提速，可在上方勾选开启）。", "info")

            def on_ocr(done, total, media):
                self.sig_ocr_progress.emit(done, total)

            result = deduplicate(
                images, videos, ocr_engine, self.similarity,
                should_stop=self.should_stop, on_video_progress=on_ocr,
                on_log=self._log, total_media=total_media, total_size=total_size,
                hwaccel=self.hwaccel, root=self.root)

            result.scanned_count = total_media
            if self.should_stop():
                result.cancelled = True
                self.sig_finished.emit(result)
                return
            self._log(f"比对完成：共 {len(result.groups)} 个重复分组。", "info")
            self.sig_finished.emit(result)

        except Exception as e:  # 兜底：任何未预期异常都不让线程崩溃
            import traceback
            self._log(traceback.format_exc(), "error")
            self.sig_error.emit(str(e))
