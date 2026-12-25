"""异步缩略图：把图片/视频解码放到工作线程，避免点击文件时卡住界面。

约束（Qt 5.15 / PyInstaller 冻结环境）：
- 子线程只能产 QImage，**绝不创建 QPixmap**；
- cv2 的 numpy buffer 出作用域即失效，QImage 构造后必须 .copy()；
- 用单调 token 丢弃过期结果，用户快速连点时只显示最后一个。
"""
from __future__ import annotations

import os
from collections import OrderedDict, deque

from PyQt5.QtCore import QMutex, QMutexLocker, QSize, QThread, QWaitCondition, pyqtSignal
from PyQt5.QtGui import QImage, QImageReader

MAX_CACHE = 32
TARGET_W, TARGET_H = 960, 720      # 缓存里留一张较大的原图，主线程再按容器缩放


class ThumbCache:
    """极简 LRU，键含 mtime/size，文件被替换后自动失效。"""

    def __init__(self, capacity=MAX_CACHE):
        self._d = OrderedDict()
        self.capacity = capacity

    @staticmethod
    def key(path):
        try:
            st = os.stat(path)
            return (path, st.st_size, int(st.st_mtime))
        except OSError:
            return (path, 0, 0)

    def get(self, path):
        k = self.key(path)
        if k in self._d:
            self._d.move_to_end(k)
            return self._d[k]
        return None

    def put(self, path, image):
        k = self.key(path)
        self._d[k] = image
        self._d.move_to_end(k)
        while len(self._d) > self.capacity:
            self._d.popitem(last=False)

    def clear(self):
        self._d.clear()


class ThumbWorker(QThread):
    """串行的解码线程；同一时刻只处理最新一次请求。"""

    sig_ready = pyqtSignal(int, str, object, str)   # token, path, QImage|None, error

    def __init__(self, parent=None):
        super().__init__(parent)
        self._queue = deque()
        self._mutex = QMutex()
        self._cond = QWaitCondition()
        self._alive = True
        self._active_token = 0

    def request(self, path, token):
        with QMutexLocker(self._mutex):
            self._queue.append((path, token))
            self._cond.wakeAll()

    def set_active_token(self, token):
        """告知 worker 当前有效的 token，队列里更旧的直接丢弃。"""
        with QMutexLocker(self._mutex):
            self._active_token = token

    def stop(self):
        with QMutexLocker(self._mutex):
            self._alive = False
            self._queue.clear()
            self._cond.wakeAll()

    def run(self):
        while True:
            with QMutexLocker(self._mutex):
                while self._alive and not self._queue:
                    self._cond.wait(self._mutex)
                if not self._alive:
                    return
                # 只保留最后一次请求
                path, token = self._queue.pop()
                self._queue.clear()
                valid = token
            try:
                if valid != self._active_token:
                    continue
                img, err = decode(path)
                if valid != self._active_token:
                    continue
                self.sig_ready.emit(valid, path, img, err)
            except Exception as e:                       # 解码异常不能让线程死掉
                self.sig_ready.emit(valid, path, None, f"{type(e).__name__}: {e}")


def decode(path):
    """返回 (QImage|None, error)。图片走 QImageReader 缩放解码，视频取中间帧。"""
    ext = os.path.splitext(path)[1].lower()
    image_exts = {".jpg", ".jpeg", ".png", ".bmp", ".webp", ".gif", ".tiff", ".tif"}
    if ext in image_exts:
        reader = QImageReader(path)
        if not reader.canRead():
            return None, "无法读取该图片"
        sz = reader.size()
        if sz.width() > 0 and sz.height() > 0:
            scale = min(1.0, TARGET_W / sz.width(), TARGET_H / sz.height())
            if scale < 1.0:
                reader.setScaledSize(QSize(max(1, int(sz.width() * scale)),
                                           max(1, int(sz.height() * scale))))
        img = reader.read()
        if img.isNull():
            return None, "无法解码该图片"
        return img.convertToFormat(QImage.Format_RGB32), ""

    # 视频：OpenCV 取中间帧
    try:
        import cv2
        cap = cv2.VideoCapture(path)
        if not cap.isOpened():
            cap.release()
            return None, "无法打开该视频"
        total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        if total > 1:
            cap.set(cv2.CAP_PROP_POS_FRAMES, total // 2)
        ok, frame = cap.read()
        cap.release()
        if not ok or frame is None:
            return None, "无法生成预览帧"
        rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
        h, w, ch = rgb.shape
        img = QImage(rgb.data, w, h, ch * w, QImage.Format_RGB888).copy()
        return img.convertToFormat(QImage.Format_RGB32), ""
    except ImportError:
        return None, "未安装 OpenCV，无法预览视频"
    except Exception as e:
        return None, f"{type(e).__name__}: {e}"
