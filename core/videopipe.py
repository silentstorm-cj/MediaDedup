"""视频解码加速层：把「解码 + 缩放 + 抽帧」整体交给 ffmpeg 的 C 实现，
Python 侧只接收 1fps / 小尺寸的灰度帧（每帧约 9KB）。

为什么需要这一层（本机实测，M4 Pro / macOS，见 README「性能基准」）：

    1. opencv-python 自带的 FFmpeg 是**纯软件解码**构建，没有 VideoToolbox，
       1080p H.264 全解码约 2 200 fps、4K HEVC 约 380 fps，负载全部落在大核上；
    2. OpenCV 的 macOS 构建没有 Metal / CUDA 后端（OpenCL 已废弃），
       `cv2.UMat` 会静默回落到 CPU，所以代码里"开加速"的开关都不会让 GPU 动；
    3. 实测 ffmpeg + VideoToolbox 硬解在本机**反而更慢**（4K HEVC 6.7s vs 软解 2.7s），
       原因是逐帧从显存回拷到系统内存的代价高于 M 系列本身极强的软解；
    4. pHash/dHash 只作用于 32×32 的灰度块（1KB 级数据），任何 GPU 方案的
       传输开销都会远大于计算本身。

    => 真正的加速空间不在 GPU，而在「不要让每帧都进 Python」：
       旧实现在解释器里对每帧做 cvtColor(1080p) + resize + dct，单帧数百微秒；
       本模块用一条 ffmpeg 管道直接把 1fps/96px 灰度帧送进内存，单帧拷贝仅 9KB。

对外只暴露四个函数：available() / probe() / sample_gray() / grab_frames_bgr()。
缺少 ffmpeg 时全部安全降级（返回 None / 空），由调用方回退到 OpenCV 路径。
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
import math
import os
import shutil
import subprocess
import sys

try:
    import numpy as np
    _HAS_NUMPY = True
except Exception:  # pragma: no cover
    _HAS_NUMPY = False

# 送进 Python 的采样帧边长（像素）。96 足够：pHash 最终只用 32×32，
# 黑边检测的精度约 1%，再大只是徒增管道带宽。
SAMPLE_SIZE = 96

# ffmpeg 可执行文件的候选路径（.app 打包后 PATH 往往不含 Homebrew 目录）
_CANDIDATES = (
    "/opt/homebrew/bin/ffmpeg",      # Apple Silicon Homebrew
    "/usr/local/bin/ffmpeg",         # Intel Homebrew
    "/usr/bin/ffmpeg",               # 系统 / Linux
)

_PROBE_CANDIDATES = (
    "/opt/homebrew/bin/ffprobe",
    "/usr/local/bin/ffprobe",
    "/usr/bin/ffprobe",
)

_cached = {}


def _app_dir() -> str:
    """打包运行时 .app/Contents/Resources 或可执行文件所在目录，用于发现内置 ffmpeg。"""
    if getattr(sys, "frozen", False):
        return getattr(sys, "_MEIPASS", "") or os.path.dirname(sys.executable)
    return ""


def _find(name: str, candidates) -> str | None:
    """按 PATH -> 内置目录 -> 常见安装路径 的顺序查找可执行文件。"""
    hit = shutil.which(name)
    if hit:
        return hit
    base = _app_dir()
    if base:
        for sub in ("", "bin"):
            p = os.path.join(base, sub, name) if sub else os.path.join(base, name)
            if os.path.isfile(p) and os.access(p, os.X_OK):
                return p
    for p in candidates:
        if os.path.isfile(p) and os.access(p, os.X_OK):
            return p
    return None


def ffmpeg_path() -> str | None:
    if "ffmpeg" not in _cached:
        _cached["ffmpeg"] = _find("ffmpeg", _CANDIDATES)
    return _cached["ffmpeg"]


def ffprobe_path() -> str | None:
    if "ffprobe" not in _cached:
        _cached["ffprobe"] = _find("ffprobe", _PROBE_CANDIDATES)
    return _cached["ffprobe"]


def available() -> bool:
    """ffmpeg 是否可用（可用时走快速通道，否则调用方回退 OpenCV）。"""
    return _HAS_NUMPY and ffmpeg_path() is not None


def toolbox_supported() -> bool:
    """本机 ffmpeg 是否编入了 VideoToolbox 硬件解码。"""
    if "toolbox" in _cached:
        return _cached["toolbox"]
    ok = False
    exe = ffmpeg_path()
    if exe:
        try:
            out = subprocess.run([exe, "-hide_banner", "-hwaccels"],
                                 capture_output=True, text=True, timeout=10).stdout
            ok = "videotoolbox" in out.lower()
        except Exception:
            ok = False
    _cached["toolbox"] = ok
    return ok


def describe() -> str:
    """一行环境说明，供日志展示。"""
    if not available():
        return "ffmpeg 不可用，回退 OpenCV 解码（纯 CPU 软解）"
    exe = ffmpeg_path()
    extra = "，可选 VideoToolbox 硬解" if toolbox_supported() else ""
    return f"ffmpeg 快速解码通道已启用（{exe}{extra}）"


def probe(path: str) -> dict | None:
    """读取视频基本参数：duration / fps / frames / width / height。

    优先 ffprobe（不打开解码器，毫秒级）；缺失时回退 OpenCV。
    """
    exe = ffprobe_path()
    if exe:
        cmd = [exe, "-v", "error", "-select_streams", "v:0",
               "-show_entries",
               "stream=width,height,r_frame_rate,avg_frame_rate,nb_frames,duration"
               ":format=duration", "-of", "json", path]
        try:
            out = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
            if out.returncode == 0 and out.stdout.strip():
                data = json.loads(out.stdout)
                st = (data.get("streams") or [{}])[0]
                dur = _to_float(st.get("duration")) or \
                    _to_float((data.get("format") or {}).get("duration")) or 0.0
                fps = _parse_rate(st.get("r_frame_rate")) or \
                    _parse_rate(st.get("avg_frame_rate")) or 25.0
                frames = int(_to_float(st.get("nb_frames")) or 0)
                if frames <= 0 and dur > 0 and fps > 0:
                    frames = int(round(dur * fps))
                if dur > 0 or frames > 0:
                    return {"duration": dur, "fps": fps, "frames": frames,
                            "width": int(_to_float(st.get("width")) or 0),
                            "height": int(_to_float(st.get("height")) or 0)}
        except Exception:
            pass

    # 回退：OpenCV 读头信息
    try:
        import cv2
        cap = cv2.VideoCapture(path)
        if not cap.isOpened():
            return None
        fps = cap.get(cv2.CAP_PROP_FPS) or 25.0
        frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH) or 0)
        h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT) or 0)
        cap.release()
        return {"duration": frames / fps if fps else 0.0, "fps": fps,
                "frames": frames, "width": w, "height": h}
    except Exception:
        return None


def _to_float(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return 0.0


def _parse_rate(s):
    """'30000/1001' -> 29.97"""
    if not s:
        return 0.0
    try:
        if "/" in str(s):
            a, b = str(s).split("/", 1)
            b = float(b)
            return float(a) / b if b else 0.0
        return float(s)
    except (TypeError, ValueError):
        return 0.0


def _sample_gray_once(exe: str, path: str, interval: float, size: int,
                      max_frames: int, hwaccel: bool, threads: int,
                      should_stop, *, start: float | None = None,
                      span: float | None = None, fast_decode: bool = True):
    """执行单次 ffmpeg 采样管道，返回 (frames_ndarray, times_list, stopped, note)。"""
    fps_out = 1.0 / interval
    cmd = [exe, "-nostdin", "-hide_banner", "-v", "error"]
    if hwaccel and toolbox_supported():
        cmd += ["-hwaccel", "videotoolbox"]
    elif fast_decode:
        # 对 32×32 低频感知哈希而言，跳过 H.264/HEVC 去块环路滤波与非参考 B 帧
        # 可提速 2~3×，且本机 1080p 实测 pHash/dHash 差异中位数与 P95 均为 0 bit。
        cmd += ["-skip_loop_filter", "all", "-skip_frame", "noref"]
    if threads:
        cmd += ["-threads", str(int(threads))]
    if start is not None and start > 0.0:
        cmd += ["-ss", f"{float(start):.3f}"]
    cmd += ["-i", path]
    if span is not None and span > 0.0:
        cmd += ["-t", f"{float(span):.3f}"]
    cmd += ["-an", "-sn", "-dn",
            "-vf", f"fps={fps_out:.6f},scale={size}:{size}:flags=area,format=gray",
            "-f", "rawvideo", "-pix_fmt", "gray", "-"]

    frame_bytes = size * size
    try:
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                bufsize=frame_bytes * 8)
    except Exception as e:
        return (np.empty((0, size, size), dtype=np.uint8), [], False, f"启动 ffmpeg 失败：{e}")

    base_t = float(start or 0.0)
    chunks, times = [], []
    n = 0
    stopped = False
    try:
        read = proc.stdout.read
        while True:
            if should_stop is not None and n % 32 == 0 and should_stop():
                stopped = True
                break
            if max_frames and n >= max_frames:
                break
            buf = read(frame_bytes)
            if buf is None or len(buf) < frame_bytes:
                break
            chunks.append(buf)
            times.append(round(base_t + n * interval, 3))
            n += 1
    finally:
        try:
            proc.stdout.close()
        except Exception:
            pass
        try:
            proc.kill()
            proc.wait(timeout=5)
        except Exception:
            pass

    if not chunks:
        note = "已按用户请求停止" if stopped else "ffmpeg 未输出任何帧（编码不支持或文件损坏）"
        return (np.empty((0, size, size), dtype=np.uint8), [], stopped, note)

    frames = np.frombuffer(b"".join(chunks), dtype=np.uint8).reshape(-1, size, size)
    return frames, times, stopped, ""


def sample_gray(path: str, interval: float, size: int = SAMPLE_SIZE,
                max_frames: int = 0, hwaccel: bool = False,
                threads: int = 0, should_stop=None, *,
                duration: float = 0.0, chunks: int = 1):
    """单遍或分段并行解码，按 interval 秒等间隔返回 size×size 灰度帧。

    返回 (frames, times, note)：
        frames : np.ndarray, shape=(N, size, size), dtype=uint8；失败时为空数组
        times  : 每个采样点的时间戳（秒），与 frames 行一一对应
        note   : 失败原因（成功为空串）
        threads: 解码线程数；多个 ffmpeg 并发时请显式限流，避免线程超订
        chunks : >1 且视频足够长（>= 180s）时按步长对齐切分时间段并发解码，
                 充分利用多核加速单个超大视频（本机 M4 Pro 实测最高 7.2×）。
    """
    exe = ffmpeg_path()
    if exe is None or not _HAS_NUMPY:
        return (np.empty((0, size, size), dtype=np.uint8), [], "ffmpeg 不可用")

    interval = max(0.01, float(interval))
    chunks = max(1, int(chunks or 1))

    # 超长单视频时间分段并发解码（按 interval 整数倍对齐边界，保持均匀采样栅格）
    if chunks > 1 and not hwaccel and duration >= 180.0:
        total_pts = int(math.ceil(duration / interval))
        if max_frames:
            total_pts = min(total_pts, max_frames)
        if total_pts >= chunks * 8:
            pts_per_chunk = int(math.ceil(total_pts / chunks))
            slice_specs = []
            for k in range(chunks):
                p0 = k * pts_per_chunk
                if p0 >= total_pts:
                    break
                p1 = min(total_pts, p0 + pts_per_chunk)
                start_k = p0 * interval
                span_k = max(interval, min(duration - start_k, (p1 - p0) * interval))
                if span_k <= 0.0:
                    break
                slice_specs.append((start_k, span_k, p1 - p0))
            if len(slice_specs) > 1:
                per_threads = max(2, (os.cpu_count() or 4) // len(slice_specs))
                with ThreadPoolExecutor(max_workers=len(slice_specs)) as ex:
                    futs = [
                        ex.submit(_sample_gray_once, exe, path, interval, size,
                                  lim, False, per_threads, should_stop,
                                  start=s0, span=sp, fast_decode=True)
                        for s0, sp, lim in slice_specs
                    ]
                    results = [f.result() for f in futs]
                if any(r[2] for r in results):
                    return (np.empty((0, size, size), dtype=np.uint8), [], "已按用户请求停止")
                # 仅在全部分段均成功出帧时拼接；若容器无法 seek 导致某段为空，安全回退单遍
                if all(len(r[0]) > 0 for r in results):
                    frames = np.concatenate([r[0] for r in results], axis=0)
                    times = [t for r in results for t in r[1]]
                    if max_frames and len(frames) > max_frames:
                        frames = frames[:max_frames]
                        times = times[:max_frames]
                    return frames, times, ""

    frames, times, stopped, note = _sample_gray_once(
        exe, path, interval, size, max_frames, hwaccel, threads, should_stop,
        fast_decode=True)
    # 少数非常规封装/无参考帧视频跳过 B 帧可能输出为空：回退一次常规软解
    if len(frames) == 0 and not stopped and not hwaccel:
        frames, times, stopped, note = _sample_gray_once(
            exe, path, interval, size, max_frames, False, threads, should_stop,
            fast_decode=False)
    return frames, times, note


def _grab_one_bgr(exe: str, path: str, t: float, width: int, hwaccel: bool,
                  timeout: float):
    t = max(0.0, float(t))
    cmd = [exe, "-nostdin", "-hide_banner", "-v", "error"]
    if hwaccel and toolbox_supported():
        cmd += ["-hwaccel", "videotoolbox"]
    cmd += ["-ss", f"{t:.3f}", "-i", path, "-frames:v", "1",
            "-vf", f"scale={int(width)}:-2:flags=bilinear",
            "-pix_fmt", "bgr24", "-f", "rawvideo", "-"]
    try:
        r = subprocess.run(cmd, capture_output=True, timeout=timeout)
    except Exception:
        return None
    raw = r.stdout
    if not raw:
        return None
    w = int(width)
    if len(raw) % (w * 3):
        return None
    h = len(raw) // (w * 3)
    if h <= 0:
        return None
    return np.frombuffer(raw, np.uint8).reshape(h, w, 3).copy()


def grab_frames_bgr(path: str, times, width: int = 1280,
                    hwaccel: bool = False, timeout: float = 25.0):
    """按时间点精确抓取少量彩色帧（供几何核验与 OCR 使用）。

    多时间点时自动并行抓取并保持输入顺序，降低精查多帧取帧延迟。
    返回 BGR ndarray 列表（失败的帧被跳过）。
    """
    exe = ffmpeg_path()
    if exe is None or not _HAS_NUMPY:
        return []
    ts = list(times)
    if not ts:
        return []
    if len(ts) == 1:
        f = _grab_one_bgr(exe, path, ts[0], width, hwaccel, timeout)
        return [f] if f is not None else []
    workers = min(len(ts), 4)
    with ThreadPoolExecutor(max_workers=workers) as ex:
        frames = list(ex.map(
            lambda t: _grab_one_bgr(exe, path, t, width, hwaccel, timeout), ts))
    return [f for f in frames if f is not None]
