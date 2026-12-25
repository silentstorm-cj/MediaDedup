"""把文件移入系统废纸篓，并记录删除日志。

优先级（纯本地，不上传任何文件）：
  1. send2trash            —— 若已安装，跨平台最稳
  2. PyObjC Foundation     —— macOS 原生 NSFileManager，不触发「自动化」授权弹窗
  3. Finder AppleScript    —— 首次会请求授权，批量时开销大，仅作兜底
  4. 均失败                —— 返回 (False, "permanent")，由 UI 要求用户显式确认后才 os.remove

不做「应用内撤销」：系统废纸篓本身就是退路（访达可「放回原处」），
自建撤销需要可靠回收原路径，边界多且一旦失败会放大误删风险。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time

_BACKEND = None


def _foundation(path):
    from Foundation import NSURL, NSFileManager
    ok, resulting, err = (
        NSFileManager.defaultManager()
        .trashItemAtURL_resultingItemURL_error_(
            NSURL.fileURLWithPath_(path), None, None)
    )
    if ok:
        return True, "trash", (str(resulting.path()) if resulting else "")
    return False, "trash", (str(err) if err else "废纸篓操作失败")


def _send2trash(path):
    from send2trash import send2trash as _s2t
    _s2t(path)
    return True, "trash", ""


def _finder(path):
    script = 'tell application "Finder" to delete POSIX file "%s"' % (
        path.replace("\\", "\\\\").replace('"', '\\"'))
    r = subprocess.run(["osascript", "-e", script],
                       capture_output=True, text=True, timeout=20)
    if r.returncode == 0:
        return True, "trash", ""
    return False, "trash", (r.stderr or "Finder 拒绝操作").strip()


def backend():
    """返回当前可用的废纸篓后端名，供启动自检与界面提示。"""
    global _BACKEND
    if _BACKEND is not None:
        return _BACKEND
    if sys.platform != "darwin":
        try:
            import send2trash  # noqa: F401
            _BACKEND = "send2trash"
            return _BACKEND
        except Exception:
            _BACKEND = "permanent"
            return _BACKEND
    try:
        import send2trash  # noqa: F401
        _BACKEND = "send2trash"
        return _BACKEND
    except Exception:
        pass
    try:
        from Foundation import NSFileManager  # noqa: F401
        _BACKEND = "Foundation"
        return _BACKEND
    except Exception:
        _BACKEND = "Finder"
        return _BACKEND


def move_to_trash(path):
    """移入废纸篓。返回 (ok, method, detail)。

    method == "trash"     已进废纸篓（可从废纸篓恢复）
    method == "permanent" 未能进废纸篓，调用方必须再取得用户明确同意才可 os.remove
    """
    path = os.path.abspath(path)
    if not os.path.exists(path):
        return False, "missing", "文件已不存在"
    errors = []
    for fn in (_send2trash, _foundation, _finder):
        try:
            ok, method, detail = fn(path)
            if ok:
                return True, method, detail
            if detail:
                errors.append(detail)
        except ImportError:
            continue
        except Exception as e:                      # iCloud / 只读卷 / 授权拒绝
            errors.append(f"{type(e).__name__}: {e}")
    return False, "permanent", "；".join(errors[-2:]) or "所有废纸篓通道均失败"


def remove_permanently(path):
    """用户显式确认后的物理删除（仅在废纸篓不可用时使用）。"""
    os.remove(path)
    return True, "permanent", ""


def log_path():
    d = os.path.expanduser("~/Library/Application Support/MediaDedup")
    os.makedirs(d, exist_ok=True)
    return os.path.join(d, "delete-log.jsonl")


def write_log(records):
    """把一次删除批次追加到 JSONL，作为审计与事后核对的事实来源。"""
    if not records:
        return log_path()
    try:
        with open(log_path(), "a", encoding="utf-8") as fp:
            for rec in records:
                row = {"ts": time.time(), **rec}
                fp.write(json.dumps(row, ensure_ascii=False) + "\n")
    except OSError:
        pass
    return log_path()
