"""段级指纹磁盘缓存：让「同一个目录再扫一次」从分钟级降到秒级。

设计要点
--------
* **键 = 路径 + 文件大小 + 修改时间 + 算法版本**。
  任一变化都会得到新键，因此改文件、换算法都不会命中过期数据，无需显式失效。
* **一条记录一个文件**（`<sha1(key)[:24]>.npz`），不做索引文件：
  查缓存就是一次 `os.path.exists`，写入是原子替换，进程崩溃也不会写坏整库。
* **缓存里同时保存 OCR 文本**，重复扫描连 Vision 推理都省掉。
* 体积：一个 2 小时视频（2400 采样点）约 38KB（两个 uint64 数组），
  1000 个视频约 38MB。超过上限时按 mtime 从旧到新清理。
* 缓存只影响耗时，不影响判定：命中与重新计算得到的签名逐位相同
  （写入前用 `np.savez` 原样保存，读取后原样还原）。

关闭方式：环境变量 `MEDIADEDUP_NO_CACHE=1`，或删除缓存目录。
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import time

try:
    import numpy as np
    _HAS_NUMPY = True
except Exception:  # pragma: no cover
    _HAS_NUMPY = False

try:
    from .video_segment import SegmentSignature
except ImportError:  # pragma: no cover
    from video_segment import SegmentSignature  # type: ignore

try:
    from . import indexdb
except ImportError:  # pragma: no cover
    import indexdb  # type: ignore

# 算法版本：改动采样方式 / 描述子 / 打包顺序时必须 +1，否则会命中旧签名
# 7：统一两条解码通道的 dHash 实现；新增签名完整性标记（complete）。
#    旧缓存既无 complete 字段、dHash 口径也与新实现不同，必须整体失效。
CACHE_VERSION = 7
CACHE_DIRNAME = f"sig-v{CACHE_VERSION}"
# 缓存上限（字节）。超出后按最后访问时间清理到 70%。
MAX_BYTES = 512 * 1024 * 1024

_disabled = os.environ.get("MEDIADEDUP_NO_CACHE") == "1"


def cache_dir() -> str:
    """缓存目录：与索引库同级（`~/Library/Application Support/MediaDedup`），
    便于整体备份或整体清理。"""
    return os.path.join(indexdb.app_dir(), CACHE_DIRNAME)


def entry_key(path: str, size: int, mtime: float) -> str:
    """签名缓存的键。索引库用它来关联「文件记录 ↔ 指纹 ↔ 比对结果」。"""
    return _key(path, size, mtime)


def _key(path: str, size: int, mtime: float) -> str:
    raw = f"{os.path.abspath(path)}|{int(size)}|{int(mtime * 1e6)}|{CACHE_VERSION}"
    return hashlib.sha1(raw.encode("utf-8", "surrogateescape")).hexdigest()[:24]


def _entry_file(path: str, size: int, mtime: float) -> str:
    return os.path.join(cache_dir(), _key(path, size, mtime) + ".npz")


def has_cache(path: str, size: int, mtime: float) -> bool:
    """快速探测该视频是否已有签名缓存文件（仅做 stat，不读盘解压）。"""
    if _disabled or not _HAS_NUMPY:
        return False
    return os.path.isfile(_entry_file(path, size, mtime))


def load(path: str, size: int, mtime: float):
    """读取签名缓存，未命中/损坏/不兼容返回 None。"""
    if _disabled or not _HAS_NUMPY:
        return None
    f = _entry_file(path, size, mtime)
    if not os.path.isfile(f):
        return None
    try:
        with np.load(f, allow_pickle=False) as z:
            times = z["times"].tolist()
            phash = [int(x) for x in z["phash"]]
            dhash = [int(x) for x in z["dhash"]]
            meta = json.loads(str(z["meta"]))
        if len(times) < 2 or len(times) != len(phash) or len(phash) != len(dhash):
            return None
        crop = meta.get("crop")
        return SegmentSignature(
            path=path, times=times, phash=phash, dhash=dhash,
            duration=float(meta.get("duration") or 0.0),
            full_duration=float(meta.get("full_duration") or meta.get("duration") or 0.0),
            origin_sec=float(meta.get("origin_sec") or 0.0),
            interval=float(meta.get("interval") or 1.0),
            crop=tuple(crop) if crop else None,
            crop_px=tuple(meta["crop_px"]) if meta.get("crop_px") else None,
            note="", engine=str(meta.get("engine") or "cache"),
            complete=bool(meta.get("complete", True)),
        ), str(meta.get("ocr_text") or "")
    except Exception:
        # 半写坏 / 版本不符 / 磁盘异常：当作未命中，并尽力清掉这条脏数据
        try:
            os.remove(f)
        except OSError:
            pass
        return None


def save(sig, size: int, mtime: float, ocr_text: str = "") -> bool:
    """写入签名缓存（原子替换）。返回是否成功。"""
    if _disabled or not _HAS_NUMPY or sig is None or not sig.ok:
        return False
    d = cache_dir()
    try:
        os.makedirs(d, exist_ok=True)
        f = _entry_file(sig.path, size, mtime)
        # 注意：np.savez 会给「不以 .npz 结尾」的路径自动补后缀，
        # 临时文件名必须自带 .npz，否则 os.replace 会找不到文件、写入静默失败。
        tmp = f + f".{os.getpid()}.tmp.npz"
        # 完整性：被取消/异常截断的签名照常缓存（下次扫描不必重解），但
        # complete=False 会让比对命中降级为不可删除，直到重新完整扫描覆盖它。
        # note 非空优先视为不完整（它是事实来源；complete 字段是提取路径
        # 的衍生标记，手工构造的签名可能只有 note）。
        meta = {
            "duration": sig.duration, "full_duration": (sig.full_duration or sig.duration),
            "origin_sec": sig.origin_sec, "interval": sig.interval,
            "crop": list(sig.crop) if sig.crop else None,
            "crop_px": list(sig.crop_px) if sig.crop_px else None,
            "engine": sig.engine, "ocr_text": ocr_text or "",
            "complete": bool(getattr(sig, "complete", True)) and not sig.note,
            "covered_sec": float((sig.times[-1] - sig.times[0]) + sig.interval)
                          if len(sig.times) >= 2 else 0.0,
        }
        np.savez(tmp,
                 times=np.asarray(sig.times, dtype=np.float64),
                 phash=np.asarray(sig.phash, dtype=np.uint64),
                 dhash=np.asarray(sig.dhash, dtype=np.uint64),
                 meta=np.asarray(json.dumps(meta)))
        os.replace(tmp, f)
        return True
    except Exception:
        try:
            os.remove(tmp)          # 半成品不留垃圾
        except (OSError, UnboundLocalError, NameError):
            pass
        return False


def stats() -> dict:
    """缓存统计：条目数、占用字节。"""
    d = cache_dir()
    n = total = 0
    try:
        for name in os.listdir(d):
            if not name.endswith(".npz"):
                continue
            try:
                total += os.path.getsize(os.path.join(d, name))
                n += 1
            except OSError:
                pass
    except OSError:
        pass
    return {"entries": n, "bytes": total, "dir": d}


def trim(max_bytes: int = MAX_BYTES) -> int:
    """超出上限时按 mtime 从旧到新删除，保留最近的约 70%。返回删除条目数。

    顺带清理超过 1 小时的写入残留（`*.tmp.npz`，进程被强杀时会留下）。
    """
    d = cache_dir()
    items = []
    now = time.time()
    try:
        for name in os.listdir(d):
            p = os.path.join(d, name)
            if name.endswith(".tmp.npz"):
                try:
                    if now - os.stat(p).st_mtime > 3600:
                        os.remove(p)
                except OSError:
                    pass
                continue
            if not name.endswith(".npz"):
                continue
            try:
                st = os.stat(p)
                items.append((st.st_mtime, st.st_size, p))
            except OSError:
                pass
    except OSError:
        return 0
    total = sum(i[1] for i in items)
    if total <= max_bytes:
        return 0
    items.sort()                     # mtime 升序：最旧的在前
    target = int(max_bytes * 0.7)
    removed = 0
    for _mt, sz, p in items:
        if total <= target:
            break
        try:
            os.remove(p)
            total -= sz
            removed += 1
        except OSError:
            pass
    return removed


def clear() -> bool:
    """清空缓存目录。"""
    try:
        shutil.rmtree(cache_dir(), ignore_errors=True)
        return True
    except Exception:
        return False


def human(nbytes: float) -> str:
    v = float(nbytes)
    for unit in ("B", "KB", "MB", "GB"):
        if v < 1024:
            return f"{v:.1f} {unit}"
        v /= 1024
    return f"{v:.1f} TB"
