"""哈希计算层：分块读取文件二进制数据并计算 MD5。

设计要点：
    - 分块读取（默认 8MB/块），避免超大文件一次性载入内存；
    - 完整异常兜底：损坏文件 / 权限不足 / 读取中断返回 None，交由上层跳过；
    - 图片与视频均可复用，MD5 一致即判定「完全相同 / 完全重复」；
    - 批量哈希采用线程池并行（I/O 密集型，hashlib 与文件读取均释放 GIL）；
    - 视频采用两级哈希：先用 quick_signature 快速分桶，仅对疑似重复的视频
      才做完整 MD5 确认，大幅减少对多 GB 视频的全量读盘。
"""

import hashlib
import os
from collections import defaultdict
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait

# 分块读取缓冲区大小：8MB，兼顾速度与内存占用（超大文件优化）
HASH_BUF_SIZE = 8 * 1024 * 1024

# quick_signature 采样块大小：首 / 中 / 尾各读 1MB
QSIG_SAMPLE = 1 * 1024 * 1024


def _default_workers(cap=8):
    """根据 CPU 核数估算默认并行度（上限 cap）。"""
    return max(2, min(cap, os.cpu_count() or 4))


def _bounded_map(fn, items, workers, should_stop=None, on_log=None,
                 cancel_message="计算被用户停止。"):
    """并行映射，最多只提交 workers 个任务；停止时不继续消耗队列。"""
    with ThreadPoolExecutor(max_workers=workers) as ex:
        source = iter(items)
        pending = {}
        exhausted = False
        while pending or not exhausted:
            while not exhausted and len(pending) < workers:
                try:
                    item = next(source)
                except StopIteration:
                    exhausted = True
                    break
                pending[ex.submit(fn, item)] = item
            if not pending:
                break
            done, _ = wait(pending, return_when=FIRST_COMPLETED)
            for fut in done:
                item = pending.pop(fut)
                if should_stop and should_stop():
                    if on_log:
                        on_log(cancel_message, "warn")
                    ex.shutdown(cancel_futures=True)
                    return
                yield fut, item


def compute_md5(filepath: str, buf_size: int = HASH_BUF_SIZE, on_log=None):
    """计算文件完整 MD5。

    返回 32 位十六进制字符串；无法读取时返回 None。
    """
    h = hashlib.md5()
    try:
        with open(filepath, "rb") as f:
            while True:
                chunk = f.read(buf_size)
                if not chunk:
                    break
                h.update(chunk)
        return h.hexdigest()
    except PermissionError:
        if on_log:
            on_log(f"权限不足，无法哈希：{filepath}", "warn")
        return None
    except (OSError, ValueError) as e:
        # 文件损坏 / 读取中断 / 超长路径
        if on_log:
            on_log(f"哈希计算失败，已跳过：{filepath}（{e}）", "warn")
        return None


def quick_signature(filepath: str, sample: int = QSIG_SAMPLE, on_log=None):
    """快速指纹：由文件大小 + 首/中/尾各 sample 字节的 MD5 构成。

    用于视频两级哈希的第一级分桶：只读少量字节即可排除绝大多数不同文件。
    返回十六进制字符串；无法读取时返回 None。
    """
    try:
        size = os.path.getsize(filepath)
        h = hashlib.md5(str(size).encode())
        with open(filepath, "rb") as f:
            h.update(f.read(sample))                 # 片头
            if size > sample * 2:
                f.seek(size // 2)
                h.update(f.read(sample))             # 中段
                f.seek(-sample, os.SEEK_END)
                h.update(f.read(sample))             # 片尾
        return h.hexdigest()
    except PermissionError:
        if on_log:
            on_log(f"权限不足，无法读取：{filepath}", "warn")
        return None
    except (OSError, ValueError) as e:
        if on_log:
            on_log(f"读取失败，已跳过：{filepath}（{e}）", "warn")
        return None


def compute_md5_for_files(files, should_stop=None, on_progress=None,
                          on_log=None, workers=None):
    """批量为 MediaFile 列表并行计算 MD5，就地写入 media.md5。

    **前置剪枝**：字节级相同的文件必然同大小，因此「大小在本次扫描中唯一」的
    文件不可能是副本，直接跳过读盘。相册类目录里绝大多数图片大小都不重复，
    这一步能把哈希阶段从"读全库"降到"只读疑似重复的那几组"。

    采用线程池并行（I/O 密集型），on_progress 在主调度线程串行回调。

    参数:
        files       : MediaFile 列表。
        should_stop : 无参回调，返回 True 时提前终止。
        on_progress : 回调 (done:int, total:int, media)，每算完一个触发。
        on_log      : 日志回调 (msg, level)。
        workers     : 并行线程数，默认根据 CPU 核数（上限 8）。

    返回:
        传入的完整列表（能算出 MD5 的已就地填充；跳过项 md5 保持空串，
        上层按"空 MD5 不参与分组"处理，语义与旧版一致）。
    """
    total = len(files)
    if total == 0:
        return []

    # --- 按文件大小分桶：唯一大小不可能是副本 ---
    by_size = defaultdict(list)
    for m in files:
        by_size[m.size].append(m)
    candidates = [m for items in by_size.values() if len(items) >= 2
                  for m in items]
    skipped = total - len(candidates)
    if skipped and on_log:
        on_log(f"按大小预筛跳过 {skipped} 个唯一大小的文件（不可能是字节级副本），"
               f"待哈希 {len(candidates)} 个。", "info")

    done = 0
    if on_progress:
        # 跳过项也逐个上报，进度条不会因为「跳过」而卡住
        for m in files:
            if len(by_size[m.size]) < 2:
                done += 1
                on_progress(done, total, m)

    if not candidates:
        return files

    workers = workers or _default_workers(8)
    for fut, m in _bounded_map(lambda m: compute_md5(m.path, on_log=on_log),
                               candidates, workers, should_stop, on_log,
                               "哈希计算被用户停止。"):
        digest = fut.result()
        if digest is not None:
            m.md5 = digest
        done += 1
        if on_progress:
            on_progress(done, total, m)
    return files


def two_level_video_md5(videos, should_stop=None, on_progress=None,
                        on_log=None, workers=None):
    """视频两级哈希：先并行算 quick_signature 分桶，仅对同签名（疑似重复）
    的视频做完整 MD5 确认。

    - **前置剪枝**：大小唯一的视频不可能是字节级副本，连 3MB 采样都不读；
    - 唯一视频（签名桶内仅 1 个）不做完整 MD5，media.md5 保持空串，
      后续自然走段级指纹路径（不影响去重语义）；
    - 疑似重复视频做完整 MD5 写入 media.md5，供精确分组二次确认。

    on_progress(done, total, media) 按“快速指纹”完成进度回调（每个视频计一次）。
    返回**全部**视频（含被剪枝的），确保下游指纹阶段不会漏掉它们。
    """
    total = len(videos)
    if total == 0:
        return []
    workers = workers or _default_workers(6)

    # === 第零级：按文件大小预筛 ===
    by_size = defaultdict(list)
    for m in videos:
        by_size[m.size].append(m)
    uniq = [m for items in by_size.values() if len(items) < 2 for m in items]
    cands = [m for items in by_size.values() if len(items) >= 2 for m in items]
    if uniq and on_log:
        on_log(f"按大小预筛跳过 {len(uniq)} 个唯一大小的视频（不可能是字节级副本），"
               f"待快速指纹 {len(cands)} 个。", "info")

    done = 0
    ok = list(uniq)
    if on_progress:
        for m in uniq:
            done += 1
            on_progress(done, total, m)

    if not cands:
        return ok

    # === 第一级：并行 quick_signature ===
    sig_pairs = []  # [(media, qsig), ...]
    for fut, m in _bounded_map(lambda m: quick_signature(m.path, on_log=on_log),
                               cands, workers, should_stop, on_log,
                               "视频哈希被用户停止。"):
        sig = fut.result()
        # 读取失败也必须把媒体交给下游段级指纹路径，不能从此处静默漏掉。
        ok.append(m)
        if sig is not None:
            sig_pairs.append((m, sig))
        done += 1
        if on_progress:
            on_progress(done, total, m)

    if should_stop and should_stop():
        return ok

    # === 分桶：仅疑似重复桶（>=2）需要完整 MD5 确认 ===
    buckets = defaultdict(list)
    for m, sig in sig_pairs:
        buckets[sig].append(m)
    candidates = [m for items in buckets.values() if len(items) >= 2
                  for m in items]

    if candidates:
        if on_log:
            on_log(f"检测到 {len(candidates)} 个疑似重复视频，进行完整 MD5 确认…",
                   "info")
        for fut, m in _bounded_map(lambda m: compute_md5(m.path, on_log=on_log),
                                   candidates, workers, should_stop, on_log,
                                   "视频哈希被用户停止。"):
            digest = fut.result()
            if digest is not None:
                m.md5 = digest

    return ok
