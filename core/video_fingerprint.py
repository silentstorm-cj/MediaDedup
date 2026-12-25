"""视频视觉指纹层：对关键帧计算感知哈希 (pHash)，用「画面内容」判定相似。

与 OCR 文本方案互补：本层**完全不依赖字幕/画面文字**，因此能识别大量
无字幕视频的重复（同一内容被重新压制、改分辨率、换封装格式后 MD5 已变，
但画面几乎不变）。

pHash 原理：
    1. 关键帧缩放为 32×32 灰度图；
    2. 做二维 DCT，取左上角 8×8 低频分量（代表整体结构，抗压缩/缩放）；
    3. 与低频中位数比较得到 64 bit 0/1 指纹。
两帧指纹的汉明距离越小，画面越接近。

仅依赖 OpenCV + numpy（项目已内置），零新增依赖、纯离线。
异常全覆盖：无法解码/缺依赖的帧安全跳过（返回 None）。
"""

# ---- 软依赖探测：缺失时优雅降级 ----
try:
    import cv2
    _HAS_CV2 = True
except Exception:
    _HAS_CV2 = False

try:
    import numpy as np
    _HAS_NUMPY = True
except Exception:
    _HAS_NUMPY = False

# pHash 参数
HASH_SIZE = 8                 # 低频块边长 -> 8*8 = 64 bit 指纹
IMG_SIZE = HASH_SIZE * 4      # 缩放尺寸 32×32（先放大再取低频，抗锯齿）

# 两帧「视为同一画面」的最大汉明距离（0~64）。越小越严格。
# 12/64 ≈ 允许约 19% 比特差异，可容忍压缩噪点/轻微裁剪，又不至于误判。
MATCH_BIT_THRESHOLD = 12


def phash_frame(frame):
    """对单帧（BGR 或灰度 ndarray）计算 64 bit pHash，返回 int；失败返回 None。"""
    if not (_HAS_CV2 and _HAS_NUMPY) or frame is None:
        return None
    try:
        if getattr(frame, "ndim", 0) == 3:
            gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        else:
            gray = frame
        resized = cv2.resize(gray, (IMG_SIZE, IMG_SIZE),
                             interpolation=cv2.INTER_AREA)
        dct = cv2.dct(np.float32(resized))
        low = dct[:HASH_SIZE, :HASH_SIZE]        # 左上角低频 8×8
        med = np.median(low)
        bits = (low > med).flatten()
        # 将 64 个布尔位打包为一个 64bit 整数，便于快速汉明比较
        val = 0
        for b in bits:
            val = (val << 1) | int(b)
        return val
    except Exception:
        return None


def fingerprint_from_frames(frames):
    """由关键帧列表生成视频指纹（有序的帧 pHash 列表）。无法计算的帧被跳过。"""
    out = []
    for f in frames:
        h = phash_frame(f)
        if h is not None:
            out.append(h)
    return out


def hamming(a: int, b: int) -> int:
    """两个 64bit 指纹的汉明距离（不同比特数）。"""
    return (a ^ b).bit_count()


def video_similarity(fp_a, fp_b, bit_threshold: int = MATCH_BIT_THRESHOLD) -> float:
    """两段视频指纹的相似度（0~1）。

    采用**双向命中率**（顺序无关，容忍长度差异与轻微剪辑）：
        - 对 A 的每帧，在 B 中找汉明距离最近的帧，距离 <= 阈值即算命中；
        - containment(A→B) = A 中命中的帧占比；反向同理；
        - 相似度 = 两个方向命中率的平均。
    同一内容的不同压制版本命中率接近 1；完全无关视频接近 0。
    任一为空（无可用帧）返回 0。
    """
    if not fp_a or not fp_b:
        return 0.0

    def containment(x, y):
        hits = 0
        for h in x:
            best = min(hamming(h, g) for g in y)
            if best <= bit_threshold:
                hits += 1
        return hits / len(x)

    return (containment(fp_a, fp_b) + containment(fp_b, fp_a)) / 2.0
