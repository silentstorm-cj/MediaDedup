"""视频段级指纹层：识别「同一段画面出现在哪里」（碎片、裁剪、混剪、重压制）。

与旧的 `video_fingerprint.py`（16 帧 + 双向平均）的本质区别：

    旧方案只回答"这两个文件是不是同一部片子"，且必须**时长严格一致**
    才能让 16 个采样点逐点重合。本模块回答的是"这两段视频有没有共同的
    一段画面、在哪一段、多长"。

流程：
    1. 等间隔密采样（默认 1 秒/点，超长视频按时长放宽但封顶）；
    2. 每帧双重描述子：pHash(64bit) + dHash(64bit)，两者同时接近才算同帧；
    3. 偏移投票：真实同源会在同一个 Δt 上形成票数峰，偶然相似只会分散投票；
    4. 在峰值 Δt 邻域内逐帧取最优帧对，得到"对齐包含度"与最长连续段；
    5. 输出共享时长 / 占比 / 最长连续段 / 时间偏移，供上层分类与展示。

判定语义（由调用方 `deduplicator` 组合）：
    - 占比高 + 共享时长 ≥ 阈值  → 「同一内容」（含"碎片被整片包含"）
    - 共享时长长 + 占比低       → 「含相同片段」（混剪、合辑、二次创作）

性能设计（详见各函数注释）：
    - 解码：优先走 `videopipe`（ffmpeg 一条管道直接输出 1fps/96px 灰度帧），
      仅缺 ffmpeg 时回退到 OpenCV 逐帧解码；
    - 描述子：DCT 低频系数用 8×32 基矩阵两次矩阵乘批量算出，避免逐帧调用 cv2.dct；
    - 比对：两阶段（粗筛投票 + 精细验证），把 O(N²) 的逐帧比较从 ~300ms/对降到 ~3ms/对。

依赖：仅 OpenCV + numpy（项目已内置），缺失时优雅降级为空签名。
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field

try:
    import cv2
    _HAS_CV2 = True
except Exception:  # pragma: no cover - 环境缺失时降级
    _HAS_CV2 = False

try:
    import numpy as np
    _HAS_NUMPY = True
except Exception:  # pragma: no cover
    _HAS_NUMPY = False

try:
    from . import videopipe
except ImportError:  # pragma: no cover - 以脚本方式直接引用时
    import videopipe  # type: ignore

# ---------------- 采样与判定参数 ----------------
BASE_INTERVAL = 1.0        # 秒/采样点（默认栅格，碎片检索的关键）
MAX_INTERVAL = 4.0         # 超长视频的最大采样间隔
MAX_POINTS = 2400          # 单视频采样点上限（2h 以内保持 1~3s 栅格）
PROBE_COUNT = 3            # 供 OCR 复用的画面数

# 帧级匹配阈值（汉明距离，0~64）
PHASH_T1 = 12              # 强匹配：pHash 直接达标
PHASH_T2 = 18              # 弱匹配上限，需 dHash 同时达标
DHASH_T = 12
# pHash 已达强匹配时，dHash 仍须满足的宽松上限。
# 2026-11-18 新增：原条件 `(d1<=T1) | (d2<=DHASH_T)` 里 pHash 分支**完全不校验
# dHash**，实测「牛爸↔吉村文孝」两段画面完全不同的视频，pHash 距离 11~12（强匹配
# 擦线通过）而 dHash 距离高达 21~22（几乎无关），却被判为共享 8 秒。
# pHash 只取 8×8 低频 = 整体明暗分布，暗场景/单色调画面极易互相接近，
# 必须要有 dHash（梯度方向）兜底才能排除这类"都是暗画面所以哈希接近"的假阳性。
# 取 24：真实副本的 dHash 距离通常在 0~15（实测周也同源 dHash 中位 11、
# 粗大先生同源 11），24 给了重压制/改亮度足够余量，同时挡掉 21~22 这类无关画面。
DHASH_T_STRONG = 24

# 偏移投票
OFFSET_BUCKET = 0.25       # 票桶宽（秒）
OFFSET_TOL = 0.75          # 判定"同一 Δt"的容差（秒），可吸收 2:1 栅格差

# 比对加速：粗筛阶段每个视频最多使用的采样点数。
# 600 点足以让真实同源形成压倒性的票数峰，同时把单对比较量从 N×M 压到 ~600×600。
COARSE_POINTS = 600

# 分类门槛
MIN_SHARED_SEC = 3.0       # 低于此共享时长不判定（避免 1~2 帧偶然命中）
MIN_RUN_SEC = 3.0          # 最长连续段下限（排除黑帧/台标式零散命中）
# 「含相同片段」的共享时长下限。
# 2026-11-18 由 5.0 提到 15.0：用户实测 19 组里 12 组是「画面完全不同的两个视频」，
# 独立抽帧核验（pHash 逐帧比对 + 人工看图）确认。逐条分析发现误报全部集中在
# 短共享时长区间——共享 5~13s 的候选里 11/11 全为误报，而 5 组真实同源的最低
# 共享时长是 21.8s。机械根因是感知哈希在 1fps 采样下，"几帧恰好擦过阈值"很容易
# 凑够 5~8 个点：实测误报的 pHash 距离密集落在 14~18（弱匹配边缘），
# dHash 甚至到 21~22（几乎无关）却因 `dHash<=12` 被 pHash 分支绕过。
# 15s 留出了安全余量：它把已知 12 个误报全部挡在门外，同时不碰任何真同源样本。
SEGMENT_MIN_SHARED = 15.0
SEGMENT_MIN_RATIO = 0.05   # 「含相同片段」的占比下限
MIN_RUN_COVERAGE = 0.55    # 见下方 aggregate 规则说明（保留常量以兼容旧调用）
# 连续性判定（2026-11-18 改）：
#   旧规则「最长单段 ≥ 共享时长的 55%」会把**真实同源的长系列视频**整对丢掉：
#   实测「周也系列01 ↔ 07」（均为 15 分钟、1080p）共享 603s，被切成
#   149/104/34/29/28/23… 多段，最长单段只占 25%，于是整对判 0 —— 但把
#   ≥3s 的连续段加起来占共享时长的 96%，属于典型的「同系列、多段复用」。
#   新规则同时看两个量，满足其一即可：
#     · 最长单段覆盖率 ≥ MIN_RUN_COVERAGE（碎片/整片包含的强证据），或
#     · ≥MIN_RUN_SEC 的连续段合计覆盖率 ≥ AGGREGATE_RUN_COVERAGE
#       （多段复用；仍要求每段本身够长，排除黑帧/台标式零散命中）。
AGGREGATE_RUN_COVERAGE = 0.70
# 说明：SEGMENT_MIN_RATIO 用于压掉"整季剧集共用同一段片头"这类噪声——
# 45 分钟剧集里的 90 秒片头占比仅 3.3%，不构成"片段的重复使用"。

# 黑边检测
_CROP_BLACK = 24           # 灰度 <= 该值视为纯黑
_CROP_ROW_FRAC = 0.5       # 一行中非黑像素占比 > 该值才算内容行（容忍角标水印）

_POPCNT = None
_DCT8 = None


# ---------------- 基础工具 ----------------
def _popcnt_table():
    global _POPCNT
    if _POPCNT is None:
        _POPCNT = np.array([bin(i).count("1") for i in range(256)],
                           dtype=np.uint8)
    return _POPCNT


def _popcount(x):
    """uint64 数组的逐元素 popcount。

    numpy >= 2.0 提供 SIMD 版 `bitwise_count`，比"查表 + 广播"快 3~10 倍
    （比对阶段每对视频要算上百万次），旧版本回退到查表实现。
    """
    if hasattr(np, "bitwise_count"):
        return np.bitwise_count(x)
    tbl = _popcnt_table()
    b = x.view(np.uint8).reshape(x.shape + (8,))
    return tbl[b].sum(axis=-1, dtype=np.int16)


def _dct_basis():
    """32 点正交 DCT-II 基矩阵的前 8 行（8×32，float32）。

    二维 DCT 的可分离性保证：M8 · X(32×32) · M8ᵀ 恰好等于 cv2.dct(X)[:8, :8]，
    因此可以用两次矩阵乘批量算出所有帧的低频系数，无需逐帧调用 cv2.dct。
    """
    global _DCT8
    if _DCT8 is None:
        n, k = 32, 8
        kk = np.arange(k, dtype=np.float64)[:, None]
        xx = np.arange(n, dtype=np.float64)[None, :]
        m = np.cos(np.pi * (2.0 * xx + 1.0) * kk / (2.0 * n)) * np.sqrt(2.0 / n)
        m[0, :] = np.sqrt(1.0 / n)          # 直流分量归一化
        _DCT8 = m.astype(np.float32)
    return _DCT8


def _pack(bits) -> int:
    return int.from_bytes(np.packbits(np.asarray(bits, dtype=np.uint8)).tobytes(),
                          "big")


def _pack_rows(bits) -> list:
    """(N,64) 布尔矩阵 -> N 个 Python int（大端，与 `_pack` 完全同构）。"""
    packed = np.packbits(np.ascontiguousarray(bits), axis=1)
    return [int.from_bytes(row.tobytes(), "big") for row in packed]


def format_time(sec: float) -> str:
    """秒 -> 00:40 / 1:02:03。"""
    try:
        s = max(0, int(round(float(sec))))
    except (TypeError, ValueError):
        return "00:00"
    h, rem = divmod(s, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


# ---------------- 签名 ----------------
@dataclass
class SegmentSignature:
    """一个视频的段级签名。times/phash/dhash 等长，按时间升序。"""

    path: str
    times: list = field(default_factory=list)
    phash: list = field(default_factory=list)
    dhash: list = field(default_factory=list)
    duration: float = 0.0  # 此签名区间跨度/精查窗口长度
    full_duration: float = 0.0  # 源视频真实总时长
    origin_sec: float = 0.0  # 此签名在源视频时间轴的起始点
    interval: float = BASE_INTERVAL
    crop: tuple | None = None          # 黑边裁剪框 (x0, y0, x1, y1)，采样帧坐标
    crop_px: tuple | None = None       # 同一裁剪框换算回源分辨率后的像素坐标（展示用）
    probes: list = field(default_factory=list)   # 供 OCR 的若干帧（BGR）
    note: str = ""                     # 提取失败原因（日志用）
    engine: str = ""                   # 解码通道："ffmpeg" / "opencv"
    complete: bool = True              # False = 采样中途被停止/异常，签名不完整

    @property
    def n(self) -> int:
        return len(self.times)

    @property
    def ok(self) -> bool:
        return self.n >= 2

    @property
    def step(self) -> float:
        """实际采样步长（秒）。"""
        if self.n < 2:
            return self.interval
        return max(1e-3, (self.times[-1] - self.times[0]) / (self.n - 1))

    def free_frames(self):
        """释放为 OCR 保留的画面，避免长期占用内存。"""
        self.probes = []


def detect_crop(frames) -> tuple | None:
    """检测纯黑边（letterbox / pillarbox），容忍角落叠加的水印/台标。

    判据：某行"非纯黑像素占比 < 0.5"视为边框行——角标水印通常只占宽度的一小
    部分，不会把该行误判为内容行；真实内容行几乎 100% 非黑。最后用"被裁掉的
    最外侧 8 行/列必须 ≥95% 纯黑"校验，避免把暗场景误裁。

    输入可以是 (N, H, W) 的灰度批量帧（新解码通道）或帧列表，
    返回的裁框坐标对应该帧的实际像素尺寸，因此对 96×96 的下采样帧同样成立
    （按比例换算到全分辨率即可，此处直接用采样帧坐标，后续在同尺寸帧上裁剪）。
    """
    if frames is None:
        return None
    if isinstance(frames, np.ndarray):
        frames = list(frames)
    if not frames:
        return None
    tops, bottoms, lefts, rights = [], [], [], []
    for f in frames:
        try:
            g = cv2.cvtColor(f, cv2.COLOR_BGR2GRAY) if f.ndim == 3 else f
        except Exception:
            continue
        if g is None or g.size == 0:
            continue
        h, w = g.shape
        nonblack = g > _CROP_BLACK
        rows = np.where(nonblack.mean(axis=1) > _CROP_ROW_FRAC)[0]
        cols = np.where(nonblack.mean(axis=0) > _CROP_ROW_FRAC)[0]
        if rows.size == 0 or cols.size == 0:
            return None
        tops.append(int(rows[0])); bottoms.append(int(rows[-1]) + 1)
        lefts.append(int(cols[0])); rights.append(int(cols[-1]) + 1)
    if not tops:
        return None

    t, b = int(np.median(tops)), int(np.median(bottoms))
    l, r = int(np.median(lefts)), int(np.median(rights))
    h, w = frames[0].shape[:2]
    if (b - t) < h * 0.5 or (r - l) < w * 0.5:
        return None
    if t == 0 and b == h and l == 0 and r == w:
        return None

    def _mostly_black(band) -> bool:
        return band.size > 0 and (band <= _CROP_BLACK).mean() >= 0.95

    f0 = frames[0]
    g0 = cv2.cvtColor(f0, cv2.COLOR_BGR2GRAY) if f0.ndim == 3 else f0
    checks = []
    if t > 0:
        checks.append(_mostly_black(g0[:min(4, t), :]))
    if b < h:
        checks.append(_mostly_black(g0[b:, :][-min(4, h - b):, :]))
    if l > 0:
        checks.append(_mostly_black(g0[:, :min(4, l)]))
    if r < w:
        checks.append(_mostly_black(g0[:, r:][:, -min(4, w - r):]))
    if checks and not all(checks):
        return None
    return (l, t, r, b)


def frame_desc(frame, crop=None):
    """单帧 -> (pHash, dHash)，失败返回 (None, None)。（OpenCV 回退路径使用）

    统一复用批量实现 `describe_frames`：历史上这里是独立实现（cv2.dct +
    单级 INTER_AREA 缩到 9×8），与批量通道的 pHash 差 0~2 bit、dHash 差
    4~9 bit（批量版先块平均到 32×32 再矩阵缩到 8×9，两级缩放与单级缩放的
    抗混叠核不同）。两条解码通道的描述子必须逐位一致，否则混用时
    dHash 判据会漂移（DHASH_T=12 的余量被口径差异吃掉）。
    """
    if frame is None:
        return None, None
    try:
        if crop:
            x0, y0, x1, y1 = crop
            frame = frame[y0:y1, x0:x1]
            if frame.size == 0:
                return None, None
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY) if frame.ndim == 3 else frame
        phs, dhs = describe_frames(np.asarray(gray, dtype=np.uint8)[None, ...])
        return (phs[0] if phs else None, dhs[0] if dhs else None)
    except Exception:
        return None, None


def _area_matrix(n_in: int, n_out: int):
    """面积重采样权重矩阵 (n_out, n_in)，等价于 cv2.INTER_AREA 的浮点缩放版本。

    每个输出像素 = 其在输入轴上覆盖区间的加权平均，因此可以用矩阵乘一次性
    完成整批帧的缩放，省掉"每帧一次 cv2.resize"的 Python 调用开销。
    """
    edges = np.arange(n_out + 1, dtype=np.float64) * (n_in / n_out)
    w = np.zeros((n_out, n_in), dtype=np.float32)
    for j in range(n_out):
        a, b = edges[j], edges[j + 1]
        for i in range(int(np.floor(a)), min(int(np.ceil(b)), n_in)):
            ov = min(b, i + 1) - max(a, i)
            if ov > 0:
                w[j, i] = ov / (b - a)
    return w


_AREA_CACHE: dict = {}


def _area_w(n_in: int, n_out: int):
    key = (n_in, n_out)
    if key not in _AREA_CACHE:
        _AREA_CACHE[key] = _area_matrix(n_in, n_out)
    return _AREA_CACHE[key]


def describe_frames(frames, crop=None):
    """批量计算灰度帧的 (pHash, dHash)。

    frames: (N, H, W) uint8 灰度数组。
    返回 (phash_list, dhash_list)，长度与 N 一致。

    与逐帧 `cv2.dct` 的旧实现逐位等价（pHash 汉明差恒为 0），但把"每帧一次
    cvtColor + resize + dct"换成整批的块平均与两次矩阵乘：
    2400 个采样点的描述子计算从 ~1.5s 降到 ~40ms。
    """
    if not _HAS_CV2 or frames is None or len(frames) == 0:
        return [], []
    n = frames.shape[0]

    # 黑边裁剪（坐标基于采样帧尺寸）
    if crop:
        x0, y0, x1, y1 = crop
        h, w = frames.shape[1], frames.shape[2]
        x0, y0 = max(0, x0), max(0, y0)
        x1, y1 = min(w, x1), min(h, y1)
        if x1 - x0 >= 8 and y1 - y0 >= 8:
            frames = frames[:, y0:y1, x0:x1]

    h, w = frames.shape[1], frames.shape[2]
    if h % 32 == 0 and w % 32 == 0 and h >= 32 and w >= 32:
        # 整数倍下采样：直接用块平均（reshape 后求均值），无需逐帧调用
        bh, bw = h // 32, w // 32
        small = frames.reshape(n, 32, bh, 32, bw).mean(axis=(2, 4), dtype=np.float32)
    else:
        small = np.empty((n, 32, 32), dtype=np.float32)
        for i in range(n):
            small[i] = cv2.resize(frames[i], (32, 32), interpolation=cv2.INTER_AREA)

    m8 = _dct_basis()                                   # (8, 32)
    low = m8 @ small @ m8.T                             # 广播 -> (N, 8, 8)
    flat = low.reshape(n, -1)
    ph_bits = flat > np.median(flat, axis=1, keepdims=True)

    w8 = _area_w(32, 8)                                 # (8, 32)
    w9 = _area_w(32, 9)                                 # (9, 32)
    tiny = w8 @ small @ w9.T                            # (N, 8, 9)
    dh_bits = (tiny[:, :, 1:] > tiny[:, :, :-1]).reshape(n, -1)

    return _pack_rows(ph_bits), _pack_rows(dh_bits)


def extract_signature(path: str, on_log=None, interval: float | None = None,
                      max_points: int = MAX_POINTS, should_stop=None,
                      hwaccel: bool = False, want_probes: bool = False,
                      threads: int = 0, chunks: int = 1) -> SegmentSignature:
    """生成视频段级签名。

    优先走 ffmpeg 快速通道（`videopipe`）：一条命令完成"解码 + 抽 1fps + 缩到
    96×96 灰度"，Python 只接收 9KB/帧，解码负载不再落在解释器里；
    ffmpeg 缺失时回退到 OpenCV 逐帧解码（行为与旧实现一致）。

    参数:
        hwaccel     : 是否让 ffmpeg 走 VideoToolbox 硬解。实测在 M 系列上
                      **4K 及以下反而更慢**（回拷代价 > 软解），仅在 8K /
                      多路并发 / CPU 已满载时才有收益，故默认关闭。
        want_probes : 是否需要为 OCR 额外抓 3 张彩色帧（不需要时可省掉这部分开销）。
        threads     : 单个 ffmpeg 的解码线程数；多个视频并发时按 worker 数分摊。
    """
    sig = SegmentSignature(path=path)
    log = on_log or (lambda *a, **k: None)
    if not (_HAS_CV2 and _HAS_NUMPY):
        sig.note = "缺少 opencv/numpy，无法生成段级指纹"
        return sig

    if interval is None:
        interval = BASE_INTERVAL

    if videopipe.available():
        try:
            sig = _extract_ffmpeg(path, log, interval, max_points, should_stop,
                                  hwaccel, want_probes, threads, chunks=chunks)
            if sig.ok:
                return sig
            log(f"ffmpeg 通道未取得有效采样点（{sig.note or '未知原因'}），"
                f"回退 OpenCV 解码：{os.path.basename(path)}", "warn")
        except Exception as e:  # 兜底：任何异常都不影响回退
            log(f"ffmpeg 通道异常，回退 OpenCV 解码：{os.path.basename(path)}（{e}）",
                "warn")

    return _extract_opencv(path, log, interval, max_points, should_stop,
                           want_probes)


def _plan_interval(duration: float, interval: float | None,
                   max_points: int) -> float:
    """按时长决定采样步长：短片 1s/点，超长片线性放宽但封顶 MAX_INTERVAL。"""
    if interval and interval > BASE_INTERVAL:
        return interval
    if duration <= 0:
        return interval or BASE_INTERVAL
    return min(MAX_INTERVAL, max(BASE_INTERVAL, duration / max_points))


def _probe_times(duration: float, count: int = PROBE_COUNT) -> list:
    """OCR 取帧时间点：片头 / 中段 / 片尾（等分区间中心）。"""
    if duration <= 0:
        return []
    return [max(0.0, (i + 0.5) / count * duration) for i in range(count)]


def _extract_ffmpeg(path, log, interval, max_points, should_stop,
                    hwaccel, want_probes, threads: int = 0,
                    chunks: int = 1) -> SegmentSignature:
    """ffmpeg 单遍或分段并行解码路径。"""
    sig = SegmentSignature(path=path, engine="ffmpeg")
    info = videopipe.probe(path)
    duration = float(info.get("duration") or 0.0) if info else 0.0
    sig.duration = duration
    sig.full_duration = duration
    step = _plan_interval(duration, interval, max_points)
    sig.interval = step

    frames, times, note = videopipe.sample_gray(
        path, step, max_frames=max_points + 2, hwaccel=hwaccel,
        threads=threads, should_stop=should_stop,
        duration=duration, chunks=chunks)
    if len(frames) < 2:
        sig.note = note or "有效采样点不足"
        return sig

    # 黑边检测直接复用已下采样的帧（比例关系不变，省掉一次全解码）；
    # 只需十几帧做中位数统计，均匀抽稀即可
    pick = max(1, len(frames) // 12)
    sig.crop = detect_crop(frames[::pick][:12])
    if sig.crop:
        # 采样帧坐标 -> 源分辨率坐标，供界面展示真实的裁剪像素
        sh = frames.shape[1]
        sw = float(info.get("width") or 0) if info else 0.0
        sh_src = float(info.get("height") or 0) if info else 0.0
        if sw > 0 and sh_src > 0:
            rx, ry = sw / float(frames.shape[2]), sh_src / float(sh)
            sig.crop_px = tuple(int(round(v * (rx if i % 2 == 0 else ry)))
                                for i, v in enumerate(sig.crop))
    ph, dh = describe_frames(frames, sig.crop)
    if len(ph) != len(times):
        sig.note = "描述子数量与采样点不一致"
        return sig

    sig.times = list(times)
    sig.phash = ph
    sig.dhash = dh
    if not duration:
        sig.duration = (sig.times[-1] - sig.times[0]) + step if sig.n > 1 else 0.0
    sig.full_duration = float(duration or sig.duration or 0.0)

    if not sig.full_duration:
        sig.full_duration = sig.duration
    if should_stop is not None and should_stop():
        sig.note = "已按用户请求停止"
    elif sig.n < 2:
        sig.note = sig.note or "有效采样点不足"
    # 完整性标记：被取消/截断的签名不算完整样本（比对命中时降级为不可删）。
    sig.complete = not sig.note

    if want_probes and sig.ok:
        times_p = _probe_times(sig.duration)
        if times_p:
            sig.probes = videopipe.grab_frames_bgr(path, times_p, width=1280,
                                                   hwaccel=hwaccel)
    return sig


def _extract_opencv(path, log, interval, max_points, should_stop,
                    want_probes) -> SegmentSignature:
    """OpenCV 逐帧解码路径：ffmpeg 缺失时的回退实现（与旧版行为一致）。

    短视频顺序解码（时间戳精确），长视频逐点 seek（成本随采样点数线性增长）。
    `should_stop` 每 64 个采样点检查一次，保证"停止扫描"对长视频也能及时生效。
    """
    sig = SegmentSignature(path=path, engine="opencv")
    cap = cv2.VideoCapture(path)
    if not cap.isOpened():
        sig.note = "无法打开视频"
        return sig
    fps = cap.get(cv2.CAP_PROP_FPS) or 25.0
    total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
    sig.duration = total / fps if total > 0 else 0.0
    sig.full_duration = sig.duration
    step = _plan_interval(sig.duration, interval, max_points)
    sig.interval = step
    stride = max(1, int(round(step * fps)))

    # --- 探测黑边（稀疏 seek，12 帧）---
    if total > 0:
        probe = []
        for i in range(12):
            cap.set(cv2.CAP_PROP_POS_FRAMES, int(total * (i + 0.5) / 12))
            ok, frame = cap.read()
            if ok and frame is not None:
                probe.append(frame)
        sig.crop = detect_crop(probe)
        sig.crop_px = sig.crop        # OpenCV 路径下裁剪框本就是源分辨率坐标
        try:
            cap.release()
            cap = cv2.VideoCapture(path)
        except Exception:
            pass
        if not cap.isOpened():
            sig.note = "无法重新打开视频"
            return sig

    sequential = (total == 0) or stride <= 10
    probe_targets = _probe_times(sig.duration) if want_probes else []

    def _keep_probe(t, frame):
        if not want_probes or len(sig.probes) >= PROBE_COUNT:
            return
        if t >= probe_targets[len(sig.probes)]:
            sig.probes.append(frame.copy())

    stopped = [False]

    def _should_break(count):
        if should_stop is not None and count % 64 == 0 and should_stop():
            stopped[0] = True
            return True
        return False

    try:
        if sequential:
            idx = 0
            while True:
                ok, frame = cap.read()
                if not ok:
                    break
                if idx % stride == 0:
                    t = idx / fps
                    ph, dh = frame_desc(frame, sig.crop)
                    if ph is not None:
                        sig.times.append(round(t, 3))
                        sig.phash.append(ph)
                        sig.dhash.append(dh)
                        _keep_probe(t, frame)
                        if _should_break(len(sig.times)):
                            break
                idx += 1
        else:
            k = 0
            while True:
                pos = int(round(k * stride))
                if total and pos >= total:
                    break
                if not total and k > max_points:
                    break
                cap.set(cv2.CAP_PROP_POS_FRAMES, pos)
                ok, frame = cap.read()
                if not ok:
                    break
                t = pos / fps
                ph, dh = frame_desc(frame, sig.crop)
                if ph is not None:
                    sig.times.append(round(t, 3))
                    sig.phash.append(ph)
                    sig.dhash.append(dh)
                    _keep_probe(t, frame)
                    if _should_break(len(sig.times)):
                        break
                k += 1
    except Exception as e:
        sig.note = f"解码异常：{e}"
        log(f"段级指纹提取中断，已跳过剩余部分：{os.path.basename(path)}（{e}）",
            "warn")
    finally:
        try:
            cap.release()
        except Exception:
            pass

    if stopped[0]:
        sig.note = "已按用户请求停止"
    if sig.n < 2 and not stopped[0]:
        sig.note = sig.note or "有效采样点不足"
    # 完整性标记：被取消/异常截断的签名不算完整样本，后续比对命中时会被
    # 降级为不可删除（见 deduplicator._match_pass.consider）。note 非空
    # 即不完整；有效点不足的签名 ok=False，本就不参与比对与缓存。
    sig.complete = not sig.note
    return sig


# ---------------- 匹配 ----------------
@dataclass
class SegmentMatch:
    """一次段级比对结果。"""

    score: float = 0.0          # 占比 = 共享时长 / 较短视频时长
    shared_sec: float = 0.0     # 共享时长（秒）
    run_sec: float = 0.0        # 最长连续对齐段（秒）
    aggregate_run_sec: float = 0.0  # 各"够长的连续段"合计（秒），见 AGGREGATE_RUN_COVERAGE
    offset: float | None = None  # t_target ≈ t_query + offset
    matched: int = 0
    total: int = 0
    peak_ratio: float = 0.0     # 投票峰值集中度（需与票数联合解读）
    votes: int = 0
    q_range: tuple | None = None   # 查询侧共享时间段 (start, end)
    t_range: tuple | None = None   # 目标侧共享时间段 (start, end)
    q_dur: float = 0.0
    t_dur: float = 0.0
    q_full_dur: float = 0.0
    t_full_dur: float = 0.0
    q_expansion: tuple | None = None  # query 共享片段以外的(前缀, 后缀)秒数
    t_expansion: tuple | None = None  # target 共享片段以外的(前缀, 后缀)秒数
    alignment_coverage: float = 0.0   # 成功对齐的 query 样本/查询窗口样本
    temporal_consistency: float = 0.0 # 成功匹配点的时间推进一致性
    ambiguity: float = 0.0            # 近似同优匹配 + 时间推进异常歧义（越高越需人工复核）
    low_confidence: bool = False      # 歧义明显时禁止自动归为可删除类型
    q_source_path: str | None = None
    t_source_path: str | None = None
    low_information: bool = False   # 静态/低纹理序列：哈希不能独立证明同内容
    geometry_state: str = ""        # refine: passed / rejected / unavailable
    geometry_score: float = 0.0      # refine: 特征匹配内点率（0~1）
    geometry_rejected: bool = False  # refine: 独立证据否决，候选作废（非失败）

    @property
    def ok(self) -> bool:
        return self.shared_sec > 0 and self.matched >= 2

    def describe(self) -> str:
        """面向用户的一行说明：以较长视频为"容器"，给出共享时间段。"""
        if not self.ok:
            return ""
        rng = self.q_range if self.q_dur >= self.t_dur else self.t_range
        if not rng:
            return f"共享 {self.shared_sec:.1f}s"
        return (f"共享 {self.shared_sec:.1f}s｜"
                f"{format_time(rng[0])}–{format_time(rng[1])}")


def _full_arrays(sig):
    """缓存整条签名的 uint64/float64 数组，避免 _align 重复做 list -> ndarray 转换。"""
    cached = getattr(sig, "_full_arr_cache", None)
    if cached is not None and cached[0] == sig.n:
        return cached[1], cached[2], cached[3]
    out = (np.asarray(sig.phash, dtype=np.uint64),
           np.asarray(sig.dhash, dtype=np.uint64),
           np.asarray(sig.times, dtype=np.float64))
    try:
        sig._full_arr_cache = (sig.n, *out)
    except Exception:
        pass
    return out


def _coarse(sig, cap: int = COARSE_POINTS):
    """把签名抽稀到至多 cap 个点（步长取整），供粗筛投票使用。

    短签名（碎片、短片）步长恒为 1，不会丢点；长签名按步长抽稀，
    由于投票只依赖"真实时间差"，抽稀不改变正确 Δt 的票数集中性。

    结果按签名缓存：粗筛数组只取决于该签名自身，与"跟谁配对"无关。
    全量重算 1596 个视频时这个函数会被调用约 255 万次，缓存后每次配对省掉
    两次 arange + 三次花式索引 + 三次 dtype 转换（冷启动实测占比可观）。
    """
    cached = getattr(sig, "_coarse_cap", None)
    if cached == cap and getattr(sig, "_coarse_cache", None) is not None:
        return sig._coarse_cache
    ph_all, dh_all, tm_all = _full_arrays(sig)
    n = sig.n
    if n <= cap:
        out = (ph_all, dh_all, tm_all)
    else:
        stride = int(np.ceil(n / cap))
        out = (ph_all[::stride], dh_all[::stride], tm_all[::stride])
    try:
        sig._coarse_cap = cap
        sig._coarse_cache = out
    except Exception:      # dataclass 被禁用属性赋值时退化为每次重算
        pass
    return out


def _as_u64(x):
    """已是 uint64 ndarray 时原样返回，省掉重复转换（等价于 asarray）。"""
    if isinstance(x, np.ndarray) and x.dtype == np.uint64:
        return x
    return np.asarray(x, dtype=np.uint64)


def _hamming_block(a_ints, b_ints):
    a = _as_u64(a_ints)
    b = _as_u64(b_ints)
    return _popcount(np.bitwise_xor(a[:, None], b[None, :]))


def _vote_pairs(qh, qd, q_times, th, td, t_times, chunk: int = 256):
    """粗筛投票：统计所有"疑似同帧"帧对的时间差分布。

    利用 numpy 2.x NEON/SIMD ``bitwise_count`` 批量算 pHash/dHash 汉明矩阵，
    并与 ``_align`` 统一采用 ``DHASH_T_STRONG`` 兜底（强 pHash 仍需 dHash ≤ 24），
    同时保证 95%+ 无关块在 ``mask.any()`` 处短路跳过 ``np.nonzero`` 分配。

    返回 (votes: dict[bucket]->票数, total: 参与投票的帧对总数)。
    """
    votes: dict = {}
    total = 0
    qh = _as_u64(qh)
    qd = _as_u64(qd)
    th = _as_u64(th)
    td = _as_u64(td)
    for start in range(0, len(qh), chunk):
        end = min(start + chunk, len(qh))
        hp = _hamming_block(qh[start:end], th)
        hd = _hamming_block(qd[start:end], td)
        mask = (hp <= PHASH_T2) & (
            ((hp <= PHASH_T1) & (hd <= DHASH_T_STRONG)) | (hd <= DHASH_T))
        if not mask.any():
            continue
        qi, ti = np.nonzero(mask)
        deltas = t_times[ti] - q_times[qi + start]
        buckets = np.rint(deltas / OFFSET_BUCKET).astype(np.int64)
        u, c = np.unique(buckets, return_counts=True)
        for ub, cb in zip(u.tolist(), c.tolist()):
            votes[ub] = votes.get(ub, 0) + cb
        total += int(qi.size)
    return votes, total


def _pick_peaks(votes: dict, tol_eff: float, k: int = 3):
    """在票分布上定峰，返回不超过 k 个候选 (bucket, 原始票, 平滑票)。

    栅格不一致时票会被摊到相邻桶，因此先做窗口平滑再取峰；但**平滑后的峰
    位置本身不可直接当 Δt**——当所有票恰好落在同一个桶（例如两份完全相同的
    视频），窗口内每个桶的平滑值都相等，取任何一个都会偏移 ±win×bucket，
    导致精细验证阶段整段错位、真实副本被判为不相似（旧实现的缺陷）。
    因此每个候选峰都要在其邻域内回看**原始票**，取原始票最多的桶作为 Δt。

    返回多个候选而非单一峰：画面高度重复的素材（片头/纯色/循环动画）会在
    多个 Δt 上同时形成峰，只验证其中一个容易选中错误的偏移；候选之间按
    平滑票数排序，且彼此间隔大于 2×win（同一个峰不重复试）。
    """
    win = int(np.ceil(tol_eff / OFFSET_BUCKET)) + 1
    smooth: dict = {}
    for b, c in votes.items():
        for kk in range(-win, win + 1):
            smooth[b + kk] = smooth.get(b + kk, 0) + c

    ranked = sorted(smooth.items(),
                    key=lambda kv: (-kv[1], -votes.get(kv[0], 0), abs(kv[0])))
    picked = []
    for b, _c in ranked:
        if any(abs(b - p) <= 2 * win for p in picked):
            continue
        center = b
        lo, hi = b - win, b + win
        top = max(votes.get(x, 0) for x in range(lo, hi + 1))
        if top > 0:
            center = min((x for x in range(lo, hi + 1) if votes.get(x, 0) == top),
                         key=lambda x: abs(x - b))
        picked.append(center)
        if len(picked) >= k:
            break
    return [(b, votes.get(b, 0), smooth.get(b, 0)) for b in picked]


def _ordered_chain(q, t, idx, in_win, weight, matched, tol_eff):
    """只在哈希最优匹配发生回跳时求局部有序链，允许缺一个采样点。"""
    blocks = np.split(matched, np.nonzero(np.diff(matched) > 2)[0] + 1)
    chain_q, chain_t, chain_w = [], [], []
    width = idx.shape[1]
    q_step, t_step = max(q.step, 1e-6), max(t.step, 1e-6)
    for rows in blocks:
        rows = rows.astype(np.int64)
        parent_q = np.full((len(rows), width), -1, dtype=np.int32)
        parent_t = np.full((len(rows), width), -1, dtype=np.int32)
        prev1_c = np.full(t.n, -10000, dtype=np.int32)
        prev1_w = np.full(t.n, 1 << 20, dtype=np.int32)
        prev2_c, prev2_w = prev1_c.copy(), prev1_w.copy()
        endpoint = None
        for local, row in enumerate(rows.tolist()):
            cols = np.nonzero(in_win[row] & (weight[row] < (1 << 20)))[0]
            if cols.size == 0:
                prev2_c, prev2_w = prev1_c, prev1_w
                prev1_c = np.full(t.n, -10000, dtype=np.int32)
                prev1_w = np.full(t.n, 1 << 20, dtype=np.int32)
                continue
            js = idx[row, cols]
            counts = np.ones(len(cols), dtype=np.int32)
            costs = weight[row, cols].astype(np.int32)
            for prev_local, prev_c, prev_w, gap in (
                    (local - 1, prev1_c, prev1_w, 1),
                    (local - 2, prev2_c, prev2_w, 2)):
                if prev_local < 0:
                    continue
                max_back = min(t.n, max(1, int(np.ceil(
                    (2.0 * gap * q_step + 2.0 * tol_eff) / t_step))))
                prior = js[:, None] - np.arange(1, max_back + 1, dtype=np.int64)[None, :]
                valid = prior >= 0
                safe = np.maximum(prior, 0)
                candidate_counts = np.where(valid, prev_c[safe], -10000) + 1
                candidate_costs = np.where(valid, prev_w[safe], 1 << 20) + costs[:, None]
                scores = candidate_counts * 256 - candidate_costs
                choice = scores.argmax(axis=1)
                best_scores = scores[np.arange(len(js)), choice]
                better = best_scores > counts * 256 - costs
                if better.any():
                    chosen = np.nonzero(better)[0]
                    counts[chosen] = candidate_counts[chosen, choice[chosen]]
                    costs[chosen] = candidate_costs[chosen, choice[chosen]]
                    parent_q[local, cols[chosen]] = prev_local
                    parent_t[local, cols[chosen]] = prior[chosen, choice[chosen]]
            cur_c = np.full(t.n, -10000, dtype=np.int32)
            cur_w = np.full(t.n, 1 << 20, dtype=np.int32)
            cur_c[js], cur_w[js] = counts, costs
            endpoint_score = cur_c[js] * 256 - cur_w[js]
            best_local = int(endpoint_score.argmax())
            if endpoint is None or endpoint_score[best_local] > endpoint[0]:
                endpoint = (int(endpoint_score[best_local]), local, int(js[best_local]))
            prev2_c, prev2_w = prev1_c, prev1_w
            prev1_c, prev1_w = cur_c, cur_w
        if endpoint is None:
            continue
        _, local, target = endpoint
        rev_q, rev_t, rev_w = [], [], []
        while local >= 0:
            col = int(np.nonzero(idx[rows[local]] == target)[0][0])
            rev_q.append(int(rows[local]))
            rev_t.append(int(target))
            rev_w.append(int(weight[rows[local], col]))
            next_local = int(parent_q[local, col])
            next_target = int(parent_t[local, col])
            if next_local < 0:
                break
            local, target = next_local, next_target
        chain_q.extend(reversed(rev_q))
        chain_t.extend(reversed(rev_t))
        chain_w.extend(reversed(rev_w))
    q_times, t_times = np.asarray(q.times), np.asarray(t.times)
    ratio = np.diff(t_times[chain_t]) / np.maximum(np.diff(q_times[chain_q]), 1e-6)
    jitter = 0.25 * t_step / np.maximum(np.diff(q_times[chain_q]), 1e-6)
    temporal = float(np.mean((ratio >= 0.5 - jitter) & (ratio <= 2.0 + jitter))) if len(ratio) else 0.0
    return (np.asarray(chain_q, dtype=np.int64), np.asarray(chain_t, dtype=np.int64),
            np.asarray(chain_w, dtype=np.int32), temporal)


def _align(q, t, delta: float, tol_eff: float):
    """在给定 Δt 上做有序帧对齐。

    每个查询帧只在目标时间窗内选最佳哈希匹配，再用小型动态规划保留
    「查询时间与目标时间都向前推进」的链。旧实现逐帧独立取最优，随后却把
    回跳/乱序的匹配点也计入共享时长；静态台标、循环画面因此能凑出假连续段。
    """
    qh_all, qd_all, q_times = _full_arrays(q)
    th_all, td_all, t_times = _full_arrays(t)
    expected = q_times + delta
    lo = np.searchsorted(t_times, expected - tol_eff, side="left")
    hi = np.searchsorted(t_times, expected + tol_eff, side="right")
    hi = np.minimum(hi, t.n)
    lens = hi - lo
    empty = np.empty(0, dtype=np.int64)
    if not (lens > 0).any():
        return empty, empty.copy(), np.empty(0, dtype=np.int32), 0.0, 1.0, True

    width = int(min(max(int(lens.max()), 1), 32))
    idx = lo[:, None] + np.arange(width, dtype=np.int64)[None, :]
    in_win = (idx < hi[:, None]) & (lens[:, None] > 0)
    idx = np.minimum(idx, t.n - 1)

    qh = qh_all[:, None]
    qd = qd_all[:, None]
    th = th_all[idx]
    td = td_all[idx]
    d1 = _popcount(qh ^ th).astype(np.int32)
    d2 = _popcount(qd ^ td).astype(np.int32)
    ok = in_win & (d1 <= PHASH_T2) & (
        ((d1 <= PHASH_T1) & (d2 <= DHASH_T_STRONG)) | (d2 <= DHASH_T))
    weight = np.where(ok, d1 + (d2 >> 1), 1 << 20)
    pick = weight.argmin(axis=1)
    best = weight[np.arange(q.n), pick]
    matched = np.flatnonzero(best < (1 << 20))
    if matched.size == 0:
        return empty, empty.copy(), np.empty(0, dtype=np.int32), 0.0, 1.0, True

    # 静态/低纹理序列没有可靠的运动方向：保留时间顺序候选，但强制上层走
    # 独立特征复核，不能凭相同哈希直接判成可删除副本。
    ph_vals = qh_all[matched]
    dh_vals = qd_all[matched]
    ph_div = float(np.mean(_popcount(ph_vals[:-1] ^ ph_vals[1:]))) if matched.size > 1 else 0.0
    dh_div = float(np.mean(_popcount(dh_vals[:-1] ^ dh_vals[1:]))) if matched.size > 1 else 0.0
    low_information = matched.size < 2 or (ph_div < 1.5 and dh_div < 1.5)
    if low_information:
        target_best = idx[matched, pick[matched]].astype(np.int64)
        # 同一哈希重复出现时，贪心可能让后续目标回跳；单调化保留可解释的
        # 静态序列，具体是不是同一内容交给独立几何证据，不能静默丢掉帧。
        target_best = np.maximum.accumulate(target_best)
        best_weight = weight[matched, pick[matched]].astype(np.int32)
        temporal = 1.0 if matched.size > 1 else 0.0
        matched_q = matched.astype(np.int64)
    else:
        # 常见正例的逐帧最优匹配本来就有序，直接保留，避免每对都跑 DP。
        # 只有回跳/重复画面才进入有序链求解。
        target_best = idx[matched, pick[matched]].astype(np.int64)
        best_weight = weight[matched, pick[matched]].astype(np.int32)
        matched_q = matched.astype(np.int64)
        q_dt = np.diff(q_times[matched_q])
        t_dt = np.diff(t_times[target_best])
        ratio = t_dt / np.maximum(q_dt, 1e-6)
        jitter = 0.25 * max(t.step, 1e-6) / np.maximum(q_dt, 1e-6)
        valid_steps = (ratio >= 0.5 - jitter) & (ratio <= 2.0 + jitter)
        direct = bool(np.all(np.diff(target_best) >= 0) and
                      np.mean(valid_steps) >= 0.55)
        if not direct:
            matched_q, target_best, best_weight, temporal = _ordered_chain(
                q, t, idx, in_win, weight, matched, tol_eff)
            if matched_q.size == 0:
                return empty, empty.copy(), np.empty(0, dtype=np.int32), 0.0, 1.0, False
        else:
            temporal = float(np.mean(valid_steps))

    # 只把时间上分离的近似同优目标视为歧义；相邻静止帧的重复不算。
    time_separation = max(float(tol_eff), float(t.step) * 1.5)
    ambiguous = np.zeros(matched_q.size, dtype=bool)
    if matched_q.size:
        rows = matched_q
        best_cols = np.argmin(idx[rows] == target_best[:, None], axis=1)
        candidate_times = t_times[idx[rows]]
        distinct = in_win[rows] & (
            np.abs(candidate_times - t_times[target_best, None]) > time_separation)
        ambiguous = np.any(distinct & (
            weight[rows] <= weight[rows, best_cols, None] + 2), axis=1)
    ambiguity_ratio = float(np.mean(ambiguous)) if ambiguous.size else 1.0
    low_diversity = 1.0 if low_information else 0.0
    ambiguity_ratio = min(1.0, 0.7 * ambiguity_ratio + 0.3 * low_diversity)
    return (matched_q, target_best, best_weight, temporal, ambiguity_ratio, low_information)


def _finish(q, t, bucket: int, raw_count: int, best_count: int, tol_eff: float,
            total_votes: int) -> SegmentMatch:
    """按给定峰值桶完成验证与评分。"""
    delta = bucket * OFFSET_BUCKET
    idx, target_idx, _w, monotonic, ambiguity_ratio, low_information = _align(q, t, delta, tol_eff)
    if idx.size == 0:
        return SegmentMatch(total=q.n, q_dur=_span(q), t_dur=_span(t))

    # 连续段统计：同时给出「最长单段」与「够长各段合计」。
    # 真实同源的长系列视频（同主题多段复用）会被切成很多中等长度的段，
    # 最长单段覆盖率低但合计覆盖率极高，只按最长单段判断会把它们整对丢掉。
    step = q.step
    # 共享时长按两侧实际时间跨度计算，不再把零散命中点数乘以步长。
    # 查询栅格较密/较疏、目标有静止帧时，点数会虚高；取两侧跨度较小值。
    run_durations = []
    run_start = 0
    for pos in range(1, idx.size + 1):
        if pos < idx.size and idx[pos] - idx[pos - 1] <= 2:
            continue
        q0, q1 = q.times[int(idx[run_start])], q.times[int(idx[pos - 1])] + step
        t0 = t.times[int(target_idx[run_start])]
        t1 = t.times[int(target_idx[pos - 1])] + t.step
        run_durations.append(max(0.0, min(q1 - q0, t1 - t0)))
        run_start = pos
    aggregate_run_sec = sum(d for d in run_durations if d >= MIN_RUN_SEC)
    shared = round(sum(run_durations), 2)
    best_run = max(run_durations, default=0.0)
    shorter = max(min(_span(q), _span(t)), step)
    q_start = q.times[int(idx[0])]
    q_end = q.times[int(idx[-1])] + step
    # Use the actual selected target frame indices, not q_time + voted delta;
    # the latter can drift by up to the seek tolerance at clip boundaries.
    t_lo = int(target_idx.min())
    t_hi = int(target_idx.max())
    t_start = t.times[t_lo]
    t_end = t.times[t_hi] + t.step
    q_span, t_span = _span(q), _span(t)
    q_full_dur = float(q.full_duration or q.duration or 0.0)
    t_full_dur = float(t.full_duration or t.duration or 0.0)
    # Exact clip-local ranges plus origin are assigned by video_refine after matching;
    # coarse signatures start at zero and use the source duration directly.
    q_start_abs = float(q.origin_sec) + q_start
    q_end_abs = float(q.origin_sec) + q_end
    t_start_abs = float(t.origin_sec) + t_start
    t_end_abs = float(t.origin_sec) + t_end
    q_front = max(0.0, q_start_abs)
    q_back = max(0.0, q_full_dur - q_end_abs) if q_full_dur else 0.0
    t_front = max(0.0, t_start_abs)
    t_back = max(0.0, t_full_dur - t_end_abs) if t_full_dur else 0.0
    # Offset vote concentration is not identity. Near-tied alternatives and an
    # unstable temporal map are evidence that a static/repeated backdrop matched.
    peak_fraction = raw_count / max(1, total_votes)
    ambiguity = min(1.0, max(0.0,
        0.65 * ambiguity_ratio + 0.35 * (1.0 - monotonic)))
    if low_information:
        ambiguity = max(ambiguity, 0.42)   # 静态/低信息：必须由精查几何证据解除
    # Short, clean 5–10s overlap may have few samples but still be unambiguous.
    # Only demote when distinct alternatives are widespread and time progression
    # is also weak, or when correspondence itself is clearly non-monotonic.
    if low_information:
        low_confidence = True
    else:
        low_confidence = (
            (ambiguity_ratio >= 0.55 and monotonic < 0.82) or
            monotonic < 0.35 or ambiguity >= 0.55)
    return SegmentMatch(
        score=min(1.0, round(shared / shorter, 4)),
        shared_sec=shared, run_sec=round(best_run, 2),
        aggregate_run_sec=round(aggregate_run_sec, 2),
        offset=round(float(delta), 2),
        matched=int(idx.size), total=q.n,
        peak_ratio=round(peak_fraction, 3),
        votes=raw_count,
        q_range=(round(q_start, 2), round(q_end, 2)),
        t_range=(round(max(0.0, t_start), 2), round(max(0.0, t_end), 2)),
        q_dur=q_span, t_dur=t_span,
        q_full_dur=q_full_dur, t_full_dur=t_full_dur,
        q_expansion=(round(q_front, 2), round(q_back, 2)),
        t_expansion=(round(t_front, 2), round(t_back, 2)),
        alignment_coverage=round(float(idx.size / max(1, q.n)), 3),
        temporal_consistency=round(monotonic, 3),
        ambiguity=round(ambiguity, 3),
        low_confidence=low_confidence or low_information,
        low_information=low_information,
        q_source_path=q.path,
        t_source_path=t.path,
    )



def match(q: SegmentSignature, t: SegmentSignature,
          tol: float = OFFSET_TOL, min_votes: int = 2) -> SegmentMatch:
    """把 q 对齐到 t：偏移投票后按"对齐包含度"评分。

    q 通常是较短视频（碎片/查询），t 是整片（库内目标）。若方向相反，调用方
    用 `match_pair` 双向各跑一次取优。
    """
    return match_pair(q, t, tol=tol, min_votes=min_votes, _only_first=True)


def match_pair(a: SegmentSignature, b: SegmentSignature,
               tol: float = OFFSET_TOL, min_votes: int = 2,
               _only_first: bool = False) -> SegmentMatch:
    """双向匹配取更优：碎片→整片的占比才是有意义的"包含度"。

    两个方向的票分布是同一份数据的镜像，因此只算一次粗筛票，然后按
    +Δt / -Δt 各验证一遍——比"调用 match 两次"省掉一半工作量。

    返回结果的 q_range/t_range 分别对应 (a, b) 与 (b, a) 中的实际方向，
    `describe()` 会按"较长视频为容器"自动选择展示哪一段。
    """
    empty = SegmentMatch(total=a.n, q_dur=_span(a), t_dur=_span(b),
                         q_full_dur=a.full_duration or a.duration,
                         t_full_dur=b.full_duration or b.duration,
                         q_source_path=a.path, t_source_path=b.path)
    if not a.ok or not b.ok:
        return empty

    qh, qd, qt = _coarse(a)
    th, td, tt = _coarse(b)
    votes, total_votes = _vote_pairs(qh, qd, qt, th, td, tt)
    if not votes:
        return empty

    # 两个方向的时间容差各自按其目标栅格放宽
    tol_a = max(tol, min(2.0, b.step * 0.6))
    tol_b = max(tol, min(2.0, a.step * 0.6))
    best = empty
    for bucket, raw, smooth in _pick_peaks(votes, tol_a):
        if raw < min_votes and smooth < min_votes * 2:
            continue
        m1 = _finish(a, b, bucket, raw, smooth, tol_a, total_votes)
        if _only_first:
            if (m1.shared_sec, m1.score) > (best.shared_sec, best.score):
                best = m1
            continue
        m2 = _finish(b, a, -bucket, raw, smooth, tol_b, total_votes)
        cand = m2 if (m2.shared_sec, m2.score) > (m1.shared_sec, m1.score) else m1
        if (cand.shared_sec, cand.score) > (best.shared_sec, best.score):
            best = cand
    return best


def _span(sig: SegmentSignature) -> float:
    if sig.n < 2:
        return sig.interval
    return (sig.times[-1] - sig.times[0]) + sig.step


def _run_evidence_ok(m) -> bool:
    """连续性证据是否成立（最长单段达标，或够长的各段合计达标）。

    分段依据见 AGGREGATE_RUN_COVERAGE 的注释：真实同源的长系列视频常被切成
    多段中等长度片段，只盯最长单段会把它们整对丢掉。
    """
    shared = max(m.shared_sec, 1e-6)
    if m.run_sec / shared >= MIN_RUN_COVERAGE:
        return True
    aggregate = float(getattr(m, "aggregate_run_sec", 0.0) or 0.0)
    return aggregate / shared >= AGGREGATE_RUN_COVERAGE


def classify(m: SegmentMatch, ratio_threshold: float = 0.80) -> str | None:
    """把比对结果归类：'same'（同一内容/碎片包含）、'segment'（含相同片段）。"""
    if not m.ok:
        return None
    if m.shared_sec < MIN_SHARED_SEC or m.run_sec < MIN_RUN_SEC:
        return None
    # A large aggregate of scattered look-alikes is not a shared clip: the matched
    # runs must explain enough of the reported shared duration, either as one
    # continuous run or as several individually-substantial runs.
    if not _run_evidence_ok(m):
        return None
    if m.score >= ratio_threshold:
        return "same"
    geometry_passed = getattr(m, "geometry_state", "") == "passed"
    shorter_full = min(float(m.q_full_dur or 0.0), float(m.t_full_dur or 0.0))
    geometry_floor = min(segment_min_shared(m),
                         max(MIN_SHARED_SEC, 0.5 * shorter_full))
    if m.shared_sec >= segment_min_shared(m) or (
            geometry_passed and m.shared_sec >= geometry_floor):
        if m.score >= SEGMENT_MIN_RATIO:
            return "segment"
    return None


def segment_min_shared(m) -> float:
    """「含相同片段」的共享时长门槛：短视频按相对时长打折。

    绝对的 15s 门槛会把短视频天然排除——10s 视频最多共享 10s，表情包、
    短片、广告类素材永远无法命中「含相同片段」（即使共享占比 60%）。
    改为 max(3s, min(15s, 0.6 × 较短完整时长))：长片仍用 15s（剧集共用
    片头 90s 仍需过 SEGMENT_MIN_RATIO 的占比抑制），短视频按自身时长
    打六折，保证门槛永远不高于视频本身的 60%。
    """
    shorter = min(float(m.q_full_dur or 0.0), float(m.t_full_dur or 0.0))
    if shorter <= 0:
        return SEGMENT_MIN_SHARED
    return max(MIN_SHARED_SEC, min(SEGMENT_MIN_SHARED, 0.6 * shorter))


def estimate_workload(sigs) -> float:
    """估算两两比对的总帧对数量，供上层决定是否提示耗时。"""
    pts = [s.n for s in sigs if s.ok]
    if len(pts) < 2:
        return 0.0
    return float(sum(pts) ** 2 / 2.0)
