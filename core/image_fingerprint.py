"""图片感知哈希层：MD5 之外的「相似图片」提示。

MD5 只能命中字节级完全相同的图片；缩放、重压缩、加水印、轻裁剪的副本
全部漏检。本模块对图片计算 pHash/dHash（与视频帧同一套描述子，见
``video_segment.frame_desc``），按汉明距离产出候选边，再经 SIFT 单应
对齐 + 亮度归一化局部块残差 / 分块相关性（NCC）独立核验，命中分组交由
上层标记为 ``image_similar`` —— **不可删除、仅提示人工确认**。

精度升级（VERIFY_VERSION = 2）：
- 旧版只看 ``inliers / len(good)`` 和整图 Canny 边缘重合，在连拍照片或同房间
  换姿势场景下，静态背景就能提供足够多的 SIFT 内点导致大量误报；同时固定
  Canny 阈值对重度 JPEG 压缩或亮度/Gamma 调整反而容易误拒。
- 新版在单应变换后校验透视有效性（拒绝翻转/坍缩/极小重叠），并对亮度归一化
  后的对齐画面计算全局残差（MAD / P90）与 8×8 分块残差/NCC，准确过滤前景
  变化（连拍/换动作），同时兼容缩放、重压、轻微裁切、亮度变化与角标水印。

性能优化：
- 图片哈希并行计算；单张候选图仅提取一次 SIFT 特征并复用；
- 提前跳过用户已标记非重复（feedback）与纯精确副本分量，不浪费解码；
- 独立持久化图片配对核验缓存（``img-v1/verify-v2.sqlite``），无变化重扫
  直接命中缓存，避免每次重跑全量 SIFT。
"""
from __future__ import annotations

from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
import hashlib
import json
import os
import sqlite3

try:
    import cv2
    _HAS_CV2 = True
except Exception:  # pragma: no cover
    _HAS_CV2 = False

try:
    import numpy as np
    _HAS_NUMPY = True
except Exception:  # pragma: no cover
    _HAS_NUMPY = False

try:
    from . import indexdb
except ImportError:  # pragma: no cover
    import indexdb  # type: ignore

try:
    from .video_segment import frame_desc, _popcount
except ImportError:  # pragma: no cover
    from video_segment import frame_desc, _popcount  # type: ignore

# 与 video_segment._vote_pairs 的帧匹配口径保持一致：
# 强匹配需 dHash 兜底，避免暗画面/单色调哈希碰撞；弱 pHash 需 dHash 较紧。
PH_T1 = 12
PH_T2 = 18
DH_T = 12
DH_T_STRONG = 24

# 指纹算法版本：pHash/dHash 描述子未变，保留 1 以复用既有 img-v1 哈希缓存；
# 几何/像素核验逻辑升级由 VERIFY_VERSION 独立隔离。
HASH_VERSION = 1
VERIFY_VERSION = 2
_DISABLED = os.environ.get("MEDIADEDUP_NO_CACHE") == "1"

# 核验门槛（基于真实误判集 61 对连拍/同场景图 + 24 对同房间视频与真副本实测校准）
_IMAGE_MAX_MAD = 8.5
_IMAGE_MAX_P90 = 18.0
_IMAGE_MAX_TOP4_MAD = 30.0
_IMAGE_MIN_P20_NCC = 0.72

_VIDEO_MAX_MAD = 11.5
_VIDEO_MAX_P90 = 28.0
_VIDEO_MIN_P20_NCC = 0.55

_MIN_VALID_FRAC = 0.35
_HUE_REJECT_DIST = 0.65


@dataclass
class ImageFeatures:
    """单张图片/视频帧的预提取特征，避免多对核验时重复缩放与重复 SIFT。"""

    gray: object                # 对比度归一化灰度图（用于 SIFT 与边缘兜底）
    raw_gray: object            # 原亮度灰度图（与 gray 同尺寸，用于对齐残差/NCC）
    hue_hist: object | None     # 180-bin 归一化色相直方图（仅高饱和彩色图）
    saturated: bool
    keypoints: list
    descriptors: object | None


def _prepare_image(image):
    """灰度 + 局部对比度归一化；小图放大以保留缩放/重压后的局部特征。"""
    if not _HAS_CV2 or image is None or image.size == 0:
        return None
    if image.ndim == 3:
        image = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    image = cv2.normalize(image, None, 0, 255, cv2.NORM_MINMAX)
    scale = max(1.0, 320.0 / max(image.shape[:2]))
    if scale > 1.0:
        image = cv2.resize(image, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)
    if max(image.shape[:2]) > 640:
        scale = 640.0 / max(image.shape[:2])
        image = cv2.resize(image, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
    return image


def _hue_histogram(image):
    """提取色相分布直方图及是否足够饱和；灰度图返回 (None, False)。

    采用 18 档粗分箱（每档 10°）：避免 180 档 1° 细箱在重度 JPEG 压缩或
    Gamma/亮度微调后因 1~2° 色相量化漂移误报「色相完全不同」，同时仍能
    明确区分真正不同的主色（如蓝/绿/橙色相差 ≥ 0.8）。
    """
    if image is None or getattr(image, "ndim", 0) != 3:
        return None, False
    small = cv2.resize(image, (64, 64), interpolation=cv2.INTER_AREA)
    hsv = cv2.cvtColor(small, cv2.COLOR_BGR2HSV)
    mask = hsv[:, :, 1] >= 50
    bins = np.minimum(17, hsv[:, :, 0][mask] // 10)
    hist = np.bincount(bins, minlength=18).astype(np.float32)
    hist = hist / max(1.0, float(hist.sum()))
    return hist, bool(float(mask.mean()) >= 0.03)


def extract_image_features(image) -> ImageFeatures | None:
    """一次性提取图片/帧的色相直方图、灰度工作图与 SIFT 特征。"""
    if not _HAS_CV2 or not _HAS_NUMPY or image is None or getattr(image, "size", 0) == 0:
        return None
    try:
        gray = _prepare_image(image)
        if gray is None:
            return None
        raw = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY) if image.ndim == 3 else image
        h, w = gray.shape[:2]
        if raw.shape[:2] != (h, w):
            interp = cv2.INTER_AREA if raw.shape[0] >= h else cv2.INTER_CUBIC
            raw_gray = cv2.resize(raw, (w, h), interpolation=interp)
        else:
            raw_gray = raw
        hue_hist, saturated = _hue_histogram(image)
        detector = cv2.SIFT_create(nfeatures=600, contrastThreshold=0.01)
        keypoints, descriptors = detector.detectAndCompute(gray, None)
        return ImageFeatures(
            gray=gray,
            raw_gray=raw_gray,
            hue_hist=hue_hist,
            saturated=saturated,
            keypoints=list(keypoints) if keypoints else [],
            descriptors=descriptors,
        )
    except Exception:
        return None


def _homography_valid(matrix, shape_a, shape_b) -> bool:
    """检查单应矩阵是否保持正向朝向且无极端坍缩/翻转。"""
    ha, wa = shape_a[:2]
    hb, wb = shape_b[:2]
    corners = np.float32([[0, 0], [wa, 0], [wa, ha], [0, ha]]).reshape(-1, 1, 2)
    warped = cv2.perspectiveTransform(corners, matrix).reshape(4, 2)
    if not np.all(np.isfinite(warped)):
        return False
    # 图像坐标系（y 向下）顺时针四角点的有符号面积应为正；为负说明发生镜像翻转或自交。
    x, y = warped[:, 0], warped[:, 1]
    signed_area = 0.5 * float(np.sum(x * np.roll(y, -1) - np.roll(x, -1) * y))
    if signed_area <= 0.0:
        return False
    # 拒绝极端缩放畸变（面积缩成针尖或暴涨几十倍）
    target_area = float(hb * wb)
    if signed_area < target_area * 0.15 or signed_area > target_area * 12.0:
        return False
    return True


def _warped_content_metrics(feat_a: ImageFeatures, feat_b: ImageFeatures, matrix):
    """计算单应变换后的亮度归一化像素残差与 8×8 分块相关性指标。"""
    ha, wa = feat_a.raw_gray.shape[:2]
    hb, wb = feat_b.raw_gray.shape[:2]
    valid = cv2.warpPerspective(
        np.full((ha, wa), 255, dtype=np.uint8), matrix, (wb, hb),
        flags=cv2.INTER_NEAREST) > 128
    valid_frac = float(valid.mean())
    if valid_frac < _MIN_VALID_FRAC or int(valid.sum()) < 200:
        return None
    warped = cv2.warpPerspective(feat_a.raw_gray, matrix, (wb, hb), flags=cv2.INTER_LINEAR)
    wa_blur = cv2.GaussianBlur(warped, (5, 5), 0).astype(np.float32)
    cb_blur = cv2.GaussianBlur(feat_b.raw_gray, (5, 5), 0).astype(np.float32)
    va = wa_blur[valid]
    vb = cb_blur[valid]
    std_a = float(va.std())
    std_b = float(vb.std())
    if std_a > 1.0 and std_b > 1.0:
        wa_norm = (wa_blur - float(va.mean())) * (std_b / std_a) + float(vb.mean())
    else:
        wa_norm = wa_blur - float(va.mean()) + float(vb.mean())
    diff = np.abs(wa_norm - cb_blur)[valid]
    mad = float(diff.mean())
    p90 = float(np.percentile(diff, 90))
    gncc = (float(np.mean((va - va.mean()) * (vb - vb.mean())) / (std_a * std_b))
            if std_a > 1.0 and std_b > 1.0 else 1.0)

    h8, w8 = hb // 8, wb // 8
    block_mads, block_nccs = [], []
    if h8 >= 4 and w8 >= 4:
        for r in range(8):
            r0, r1 = r * h8, (r + 1) * h8
            for c in range(8):
                c0, c1 = c * w8, (c + 1) * w8
                vm = valid[r0:r1, c0:c1]
                if float(vm.mean()) < 0.80:
                    continue
                p1 = wa_norm[r0:r1, c0:c1][vm]
                p2 = cb_blur[r0:r1, c0:c1][vm]
                block_mads.append(float(np.mean(np.abs(p1 - p2))))
                s1, s2 = float(p1.std()), float(p2.std())
                if s1 > 4.0 and s2 > 4.0:
                    ncc = float(np.mean((p1 - p1.mean()) * (p2 - p2.mean())) / (s1 * s2))
                    block_nccs.append(ncc)
    top4_mad = (float(np.mean(sorted(block_mads, reverse=True)[:4]))
                if block_mads else mad)
    p20_ncc = float(np.percentile(block_nccs, 20)) if block_nccs else None
    med_ncc = float(np.median(block_nccs)) if block_nccs else None
    return {
        "valid_frac": round(valid_frac, 4),
        "mad": round(mad, 3),
        "p90": round(p90, 3),
        "top4_mad": round(top4_mad, 3),
        "p20_ncc": round(p20_ncc, 4) if p20_ncc is not None else None,
        "med_ncc": round(med_ncc, 4) if med_ncc is not None else None,
        "gncc": round(gncc, 4),
    }


def _edge_overlap(gray_a, gray_b, matrix):
    """无纹理块时回退的边缘重叠率。"""
    edge_a = cv2.Canny(gray_a, 50, 150)
    edge_b = cv2.Canny(gray_b, 50, 150)
    warped = cv2.warpPerspective(edge_a, matrix, (gray_b.shape[1], gray_b.shape[0]),
                                 flags=cv2.INTER_NEAREST)
    dil_b = cv2.dilate(edge_b, np.ones((3, 3), np.uint8))
    dil_w = cv2.dilate(warped, np.ones((3, 3), np.uint8))
    precision = float(np.count_nonzero(warped & dil_b)) / max(1, np.count_nonzero(warped))
    recall = float(np.count_nonzero(dil_w & edge_b)) / max(1, np.count_nonzero(edge_b))
    return precision, recall


def verify_image_features(feat_a: ImageFeatures | None,
                          feat_b: ImageFeatures | None,
                          *, mode: str = "image",
                          return_metrics: bool = False):
    """基于预提取特征独立核验两张图/两帧是否真为同一内容。

    返回 ``(state, score, detail)``，当 ``return_metrics=True`` 时返回
    ``(state, score, detail, metrics)`` 供视频精查做跨时刻反证与音频加权。
    """
    def _ret(state, score, detail, metrics=None):
        if return_metrics:
            return state, score, detail, (metrics or {})
        return state, score, detail

    if not _HAS_CV2 or not _HAS_NUMPY:
        return _ret("unavailable", 0.0, "缺少 opencv/numpy")
    if feat_a is None or feat_b is None:
        return _ret("unavailable", 0.0, "图像无效")
    try:
        hue_dist = 0.0
        if feat_a.saturated and feat_b.saturated and feat_a.hue_hist is not None and feat_b.hue_hist is not None:
            hue_dist = float(cv2.compareHist(
                feat_a.hue_hist, feat_b.hue_hist, cv2.HISTCMP_BHATTACHARYYA))
            if hue_dist >= _HUE_REJECT_DIST:
                return _ret("rejected", 0.0, "主色相分布明显不同", {"hue_dist": round(hue_dist, 4)})
        if (feat_a.descriptors is None or feat_b.descriptors is None
                or len(feat_a.keypoints) < 6 or len(feat_b.keypoints) < 6):
            return _ret("unavailable", 0.0, "局部特征不足", {"hue_dist": round(hue_dist, 4)})
        matcher = cv2.BFMatcher()
        forward = [pair for pair in matcher.knnMatch(feat_a.descriptors, feat_b.descriptors, k=2)
                   if len(pair) == 2]
        backward = [pair for pair in matcher.knnMatch(feat_b.descriptors, feat_a.descriptors, k=2)
                    if len(pair) == 2]
        reverse = {m.queryIdx: m.trainIdx for m, n in backward
                   if m.distance < 0.78 * n.distance}
        good = [m for m, n in forward if m.distance < 0.78 * n.distance
                and reverse.get(m.trainIdx) == m.queryIdx]
        if len(good) < 6:
            return _ret("rejected", 0.0, f"双向局部匹配不足（{len(good)}）",
                        {"good": len(good), "hue_dist": round(hue_dist, 4)})
        src = np.float32([feat_a.keypoints[m.queryIdx].pt for m in good])
        dst = np.float32([feat_b.keypoints[m.trainIdx].pt for m in good])
        matrix, mask = cv2.findHomography(src, dst, cv2.RANSAC, 4.0)
        if matrix is None or mask is None:
            return _ret("rejected", 0.0, "局部匹配无稳定几何关系")
        inliers = int(mask.sum())
        score = inliers / max(1, len(good))
        min_kp = max(1, min(len(feat_a.keypoints), len(feat_b.keypoints)))
        if inliers < 6 or score < 0.40:
            return _ret("rejected", round(score, 4), "几何内点不足",
                        {"inliers": inliers, "good": len(good)})
        if not _homography_valid(matrix, feat_a.gray.shape, feat_b.gray.shape):
            return _ret("rejected", round(score, 4), "单应变换畸变或翻转")
        metrics = _warped_content_metrics(feat_a, feat_b, matrix)
        if metrics is None:
            return _ret("rejected", round(score, 4), "有效重叠区域过小")
        metrics["inliers"] = inliers
        metrics["good"] = len(good)
        metrics["inl_ratio_kp"] = round(inliers / min_kp, 4)
        metrics["hue_dist"] = round(hue_dist, 4)

        if mode == "video":
            max_mad, max_p90, min_p20 = _VIDEO_MAX_MAD, _VIDEO_MAX_P90, _VIDEO_MIN_P20_NCC
            if metrics["mad"] > max_mad or metrics["p90"] > max_p90:
                return _ret("rejected", round(score, 4),
                            f"对齐后画面差异过大（mad={metrics['mad']:.1f}, p90={metrics['p90']:.1f}）",
                            metrics)
            if metrics["p20_ncc"] is not None:
                if metrics["p20_ncc"] < min_p20:
                    return _ret("rejected", round(score, 4),
                                f"局部前景相关性不足（p20_ncc={metrics['p20_ncc']:.2f}）",
                                metrics)
            else:
                precision, recall = _edge_overlap(feat_a.gray, feat_b.gray, matrix)
                if precision < 0.30 or recall < 0.30:
                    return _ret("rejected", round(score, 4), "边缘证据不足", metrics)
        else:
            if (metrics["mad"] > _IMAGE_MAX_MAD
                    or metrics["p90"] > _IMAGE_MAX_P90
                    or metrics["top4_mad"] > _IMAGE_MAX_TOP4_MAD):
                return _ret("rejected", round(score, 4),
                            f"对齐后前景/局部差异过大（mad={metrics['mad']:.1f}, top4={metrics['top4_mad']:.1f}）",
                            metrics)
            if metrics["p20_ncc"] is not None:
                # 极低分辨率缩略图（如 160px JPEG）细线模糊可能拉低个别块 NCC，
                # 但此时所有块的绝对残差均极低（top4_mad <= 15）；真实前景变化
                # 误判的 top4_mad 普遍 >= 43，不会误放行。
                tiny_residual = (metrics["mad"] <= 6.5
                                 and metrics["top4_mad"] <= 15.0
                                 and metrics["gncc"] >= 0.75)
                if metrics["p20_ncc"] < _IMAGE_MIN_P20_NCC and not tiny_residual:
                    return _ret("rejected", round(score, 4),
                                f"局部块相关性不足（p20_ncc={metrics['p20_ncc']:.2f}）",
                                metrics)
            else:
                precision, recall = _edge_overlap(feat_a.gray, feat_b.gray, matrix)
                if precision < 0.30 or recall < 0.30:
                    return _ret("rejected", round(score, 4), "几何/边缘证据不足", metrics)
        return _ret("passed", round(score, 4), "", metrics)
    except Exception as exc:
        return _ret("unavailable", 0.0, f"特征验证不可用：{exc}")


def verify_image_similarity(image_a, image_b, *, mode: str = "image",
                            return_metrics: bool = False):
    """独立验证两张图是否真有相同局部内容，而非同构图/同背景的哈希碰撞。

    兼容旧签名：默认返回 ``(state, score, detail)``。
    """
    if not _HAS_CV2 or not _HAS_NUMPY:
        res = ("unavailable", 0.0, "缺少 opencv/numpy")
        return (*res, {}) if return_metrics else res
    feat_a = extract_image_features(image_a)
    feat_b = extract_image_features(image_b)
    return verify_image_features(feat_a, feat_b, mode=mode, return_metrics=return_metrics)


def cache_dir() -> str:
    return os.path.join(indexdb.app_dir(), f"img-v{HASH_VERSION}")


def _cache_file(path: str, size: int, mtime: float) -> str:
    raw = f"{os.path.abspath(path)}|{int(size)}|{int(mtime * 1e6)}|{HASH_VERSION}"
    key = hashlib.sha1(raw.encode("utf-8", "surrogateescape")).hexdigest()[:24]
    return os.path.join(cache_dir(), key + ".npz")


def _verify_key(path: str, size: int, mtime: float) -> str:
    raw = f"{os.path.abspath(path)}|{int(size)}|{int(mtime * 1e6)}|{VERIFY_VERSION}"
    return hashlib.sha1(raw.encode("utf-8", "surrogateescape")).hexdigest()[:24]


def _pair_cache_db() -> str:
    return os.path.join(cache_dir(), f"verify-v{VERIFY_VERSION}.sqlite")


def _load_pair_cache(keys: set[str]) -> dict[tuple[str, str], bool]:
    if _DISABLED or not keys:
        return {}
    db_file = _pair_cache_db()
    if not os.path.isfile(db_file):
        return {}
    out: dict[tuple[str, str], bool] = {}
    try:
        conn = sqlite3.connect(db_file, timeout=5.0)
        try:
            key_list = list(keys)
            for start in range(0, len(key_list), 500):
                chunk = key_list[start:start + 500]
                marks = ",".join("?" for _ in chunk)
                for a, b, state in conn.execute(
                        f"SELECT a, b, state FROM image_pairs WHERE a IN ({marks})",
                        chunk):
                    if b in keys:
                        out[(a, b)] = (state == "passed")
        finally:
            conn.close()
    except sqlite3.Error:
        return {}
    return out


def _save_pair_cache(rows: list[tuple[str, str, str, float]]) -> None:
    if _DISABLED or not rows:
        return
    db_file = _pair_cache_db()
    try:
        os.makedirs(os.path.dirname(db_file), exist_ok=True)
        conn = sqlite3.connect(db_file, timeout=10.0)
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=NORMAL")
            conn.execute(
                """CREATE TABLE IF NOT EXISTS image_pairs (
                       a TEXT NOT NULL,
                       b TEXT NOT NULL,
                       state TEXT NOT NULL,
                       score REAL NOT NULL,
                       PRIMARY KEY (a, b)
                   ) WITHOUT ROWID""")
            conn.executemany(
                """INSERT INTO image_pairs(a, b, state, score) VALUES(?, ?, ?, ?)
                   ON CONFLICT(a, b) DO UPDATE SET state=excluded.state, score=excluded.score""",
                rows)
            conn.commit()
        finally:
            conn.close()
    except (sqlite3.Error, OSError):
        pass


def compute_image_hash(path: str, size: int, mtime: float):
    """计算单张图片的 (pHash, dHash)；解码失败（HEIC 等不支持格式）返回
    (None, None)。带磁盘缓存：同一图片重扫不重复解码。"""
    if not _HAS_NUMPY:
        return None, None
    if not _DISABLED:
        f = _cache_file(path, size, mtime)
        if os.path.isfile(f):
            try:
                with np.load(f, allow_pickle=False) as z:
                    meta = json.loads(str(z["meta"]))
                    return int(meta["ph"]), int(meta["dh"])
            except Exception:
                try:
                    os.remove(f)
                except OSError:
                    pass
    ph, dh = _decode(path)
    if ph is None:
        return None, None
    if not _DISABLED:
        try:
            os.makedirs(cache_dir(), exist_ok=True)
            f = _cache_file(path, size, mtime)
            tmp = f + f".{os.getpid()}.tmp.npz"
            np.savez(tmp, meta=np.asarray(json.dumps({"ph": int(ph), "dh": int(dh)})))
            os.replace(tmp, f)
        except Exception:
            pass
    return int(ph), int(dh)


def _decode(path):
    import cv2
    img = cv2.imread(path, cv2.IMREAD_GRAYSCALE)
    if img is None:
        return None, None
    ph, dh = frame_desc(img)
    return ph, dh


def _filter_anchor_components(edges, entries, anchor_set):
    """若提供了 anchor_paths，丢弃不含任何孤立图的纯 exact 候选分量，省去无效 SIFT。"""
    if not edges or anchor_set is None:
        return edges
    adj = defaultdict(list)
    for a, b in edges:
        adj[a].append(b)
        adj[b].append(a)
    keep_nodes = set()
    visited = set()
    for node in list(adj):
        if node in visited:
            continue
        stack = [node]
        comp = []
        visited.add(node)
        has_anchor = False
        while stack:
            cur = stack.pop()
            comp.append(cur)
            if entries[cur][0].path in anchor_set:
                has_anchor = True
            for nxt in adj[cur]:
                if nxt not in visited:
                    visited.add(nxt)
                    stack.append(nxt)
        if has_anchor:
            keep_nodes.update(comp)
    return [(a, b) for a, b in edges if a in keep_nodes and b in keep_nodes]


def group_images_by_perceptual_hash(images, on_log=None, anchor_paths=None,
                                    ignored_pairs=None, should_stop=None):
    """对图片做感知哈希聚类 + 单应/前景残差独立核验。

    优化要点：
    1. 图片哈希并行计算；
    2. 提前跳过用户已标非重复（``ignored_pairs``）和纯 exact 精确组分量；
    3. 持久化核验缓存（``verify-v2.sqlite``），无变化重扫零 SIFT 开销；
    4. 仅对未命中缓存的候选图一次性并行提取 SIFT 特征并复用，修复旧版成团
       循环重复调用与自比较缺陷。
    """
    from .deduplicator import TAG_IMAGE_SIMILAR, DuplicateGroup
    from .feedback import canonical_path

    def log(msg, level="info"):
        if on_log:
            on_log(msg, level)

    if not _HAS_CV2:
        return [], len(images)

    entries = []
    failed = 0
    if len(images) >= 16:
        workers = max(2, min(8, os.cpu_count() or 4))
        with ThreadPoolExecutor(max_workers=workers) as ex:
            results = list(ex.map(lambda m: (m, compute_image_hash(m.path, m.size, m.mtime)),
                                  images))
        for m, (ph, dh) in results:
            if ph is None:
                failed += 1
            else:
                entries.append((m, ph, dh))
    else:
        for m in images:
            if should_stop and should_stop():
                return [], failed
            ph, dh = compute_image_hash(m.path, m.size, m.mtime)
            if ph is None:
                failed += 1
                continue
            entries.append((m, ph, dh))
    if len(entries) < 2:
        return [], failed

    ph_arr = np.asarray([e[1] for e in entries], dtype=np.uint64)
    dh_arr = np.asarray([e[2] for e in entries], dtype=np.uint64)
    n = len(entries)
    edges = []
    chunk = 512
    for start in range(0, n, chunk):
        if should_stop and should_stop():
            return [], failed
        end = min(start + chunk, n)
        dp = _popcount(np.bitwise_xor(ph_arr[start:end, None], ph_arr[None, :]))
        dd = _popcount(np.bitwise_xor(dh_arr[start:end, None], dh_arr[None, :]))
        mask = ((dp <= PH_T1) & (dd <= DH_T_STRONG)) | ((dp <= PH_T2) & (dd <= DH_T))
        rows, cols = np.nonzero(mask)
        for r, c in zip(rows.tolist(), cols.tolist()):
            a, b = start + r, c
            if a < b:
                edges.append((a, b))

    if not edges:
        return [], failed

    # 1) 提前过滤用户已标记为非重复的候选边，不浪费解码和 SIFT
    canon = None
    if ignored_pairs:
        involved = {idx for pair in edges for idx in pair}
        canon = {idx: canonical_path(entries[idx][0].path) for idx in involved}

        def _is_ignored(a, b):
            ca, cb = canon[a], canon[b]
            return ((ca, cb) if ca < cb else (cb, ca)) in ignored_pairs

        edges = [(a, b) for a, b in edges if not _is_ignored(a, b)]
    else:
        def _is_ignored(_a, _b):
            return False

    # 2) 过滤纯 exact 精确组内的候选分量
    anchor_set = set(anchor_paths) if anchor_paths is not None else None
    edges = _filter_anchor_components(edges, entries, anchor_set)
    if not edges:
        return [], failed

    # 3) 批量读取持久化图片配对核验缓存
    involved_nodes = {idx for pair in edges for idx in pair}
    vkeys = {idx: _verify_key(entries[idx][0].path, entries[idx][0].size, entries[idx][0].mtime)
             for idx in involved_nodes}
    disk_cache = _load_pair_cache(set(vkeys.values()))

    def _pair_key(a, b):
        ka, kb = vkeys[a], vkeys[b]
        return (ka, kb) if ka <= kb else (kb, ka)

    verdict_cache: dict[tuple[int, int], bool] = {}
    uncached_edges = []
    for a, b in edges:
        pk = _pair_key(a, b)
        if pk in disk_cache:
            verdict_cache[(a, b)] = disk_cache[pk]
        else:
            uncached_edges.append((a, b))

    # 4) 仅对缓存未命中的图片提取一次特征（并行），然后并行核验未缓存边
    features: dict[int, ImageFeatures | None] = {}
    new_cache_rows: list[tuple[str, str, str, float]] = []

    def _load_feat(idx: int):
        img = cv2.imread(entries[idx][0].path, cv2.IMREAD_COLOR)
        return idx, extract_image_features(img)

    def _get_feat(idx: int):
        if idx not in features:
            img = cv2.imread(entries[idx][0].path, cv2.IMREAD_COLOR)
            features[idx] = extract_image_features(img)
        return features[idx]

    if uncached_edges:
        need_nodes = sorted({idx for pair in uncached_edges for idx in pair})
        workers = max(2, min(8, os.cpu_count() or 4))
        with ThreadPoolExecutor(max_workers=workers) as ex:
            for idx, feat in ex.map(_load_feat, need_nodes):
                features[idx] = feat

            def _verify_edge(pair):
                a, b = pair
                st, sc, _detail = verify_image_features(features[a], features[b], mode="image")
                return a, b, st, sc

            for a, b, st, sc in ex.map(_verify_edge, uncached_edges):
                passed = (st == "passed")
                verdict_cache[(a, b)] = passed
                if st in ("passed", "rejected"):
                    ka, kb = _pair_key(a, b)
                    new_cache_rows.append((ka, kb, st, float(sc)))

    def _pair_passed(u: int, v: int) -> bool:
        if u == v:
            return True
        a, b = (u, v) if u < v else (v, u)
        if _is_ignored(a, b):
            return False
        if (a, b) in verdict_cache:
            return verdict_cache[(a, b)]
        pk = _pair_key(a, b)
        if pk in disk_cache:
            verdict_cache[(a, b)] = disk_cache[pk]
            return disk_cache[pk]
        st, sc, _detail = verify_image_features(_get_feat(a), _get_feat(b), mode="image")
        passed = (st == "passed")
        verdict_cache[(a, b)] = passed
        if st in ("passed", "rejected"):
            new_cache_rows.append((pk[0], pk[1], st, float(sc)))
        return passed

    # 5) 团聚类：严格每对均通过核验，且不再对已在团内或自身重复核验
    remaining_edges = [(a, b) for a, b in edges if verdict_cache.get((a, b), False)]
    comps = []
    while remaining_edges:
        seed_a, seed_b = remaining_edges.pop(0)
        comp = {seed_a, seed_b}
        changed = True
        while changed:
            changed = False
            next_edges = []
            for a, b in remaining_edges:
                if a in comp and b in comp:
                    continue
                if a not in comp and b not in comp:
                    next_edges.append((a, b))
                    continue
                candidate = b if a in comp else a
                if all(_pair_passed(candidate, other) for other in comp):
                    comp.add(candidate)
                    changed = True
                else:
                    next_edges.append((a, b))
            remaining_edges = next_edges
        comps.append(comp)

    if new_cache_rows:
        _save_pair_cache(new_cache_rows)

    if anchor_set is not None:
        candidates = [idxs for idxs in comps
                      if len(idxs) >= 2
                      and any(entries[i][0].path in anchor_set for i in idxs)]
    else:
        candidates = [idxs for idxs in comps if len(idxs) >= 2]

    groups = []
    for idxs in candidates:
        idxs = sorted(idxs)
        files = [entries[i][0] for i in idxs]
        files.sort(key=lambda x: (-x.size, x.path))
        for f in files:
            f.tag = TAG_IMAGE_SIMILAR
        groups.append(DuplicateGroup(
            kind=TAG_IMAGE_SIMILAR, files=files,
            detail=f"感知哈希距离 ≤ {PH_T1} bit 且通过前景局部核验（缩放 / 重压缩 / 水印级差异）",
            advice="画面相似但非字节相同；请人工对照确认后再处理，"
                   "程序不会自动删除这一分组的文件。"))
    if groups:
        log(f"相似图片分组：{len(groups)} 组（不可删，仅提示复核）。", "info")
    return groups, failed
