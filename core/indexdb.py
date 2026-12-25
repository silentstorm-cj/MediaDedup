"""持久化索引：Spotlight 式的增量扫描。

目标
----
素材库只增不减（今天 500 个，下周 520 个）。要让「再扫一次」接近瞬时，必须
落盘两类东西：

1. **每个文件的指纹** —— 见 `sigcache`（跳过解码）；
2. **哪些配对已经比过、结果如何** —— 本模块（跳过两两比对）。

第二点是关键：两两比对是 O(n²)，1000 个视频就是 50 万对。若按"一对一行"存，
光把 50 万行读进 Python 就要 30 秒（实测），比重新算还慢。因此这里换成
**"每个文件一行 + 配对位图"**：

    checked(key TEXT PK, partners BLOB, min_threshold)   partners = 已比过的对方键的 64 位摘要

* 读取从 50 万行降到 1000 行、总字节约 8MB，实测毫秒级；
* 摘要用 blake2b 64 位，跨进程稳定；50 万对的碰撞概率约 1e-8；
* `checked` 里有、`matches` 里没有 = 比过且不相似；负结论只有在
  `min_threshold <= 当前阈值` 时才可复用（阈值单调：低阈值下判负，
  高阈值下必判负；反过来调低阈值时旧负结论不可信，必须重算）。
* 只有**命中**的配对才写进 `pairs` 表（带完整指标），非命中只留一个摘要位。

其余表：

    files  每个文件一行：路径 / 大小 / mtime / 签名键 / md5 / OCR 文本 / 点数
    runs   每次扫描的汇总（用于「上次扫描」提示）

关键设计
--------
* `pairs` 只存原始指标，不存分类结论。「同一内容 / 含相同片段」由 `classify()`
  在查询时按**当前滑块阈值**重新判定，调阈值不会命中过期结论。
* 索引是**可重建的派生数据**：删库只会让下次扫描变慢，不影响任何判定。

位置：`~/Library/Application Support/MediaDedup/index.sqlite`
"""

from __future__ import annotations

import hashlib
import os
import sqlite3
import threading
import time

try:
    import numpy as np
    _HAS_NUMPY = True
except Exception:  # pragma: no cover
    _HAS_NUMPY = False

# 8：保存精查路径方向与置信证据；旧 pair 缓存重算，feedback.sqlite 保留。
# 9：新增 aggregate_run（多段复用证据）；旧 pairs 缓存整体重算，feedback.sqlite 保留。
# 10：匹配判据加严（SEGMENT_MIN_SHARED 5→15s、pHash 强匹配需 dHash 兕底），
#     旧 pairs 是旧判据算出来的，必须整体重算，否则误报会从缓存里继续冒出来。
# 11：checked 位图记录比对时用过的最低阈值（min_threshold）。负结论只有在
#     min_threshold <= 当前阈值时才可复用——否则「调低阈值重扫」会被旧位图
#     拦住，形成静默漏检。旧行无阈值可查，全部作废重算。
# 12：候选精查加入 ORB/几何证据；旧 pairs/checked 必须重算，feedback.sqlite 保留。
# 13：pairs 增加 geometry_rejected 列。版本 12 期间该列是后补的，已按 12 建库
#     的用户会缺列——而 save_state 的异常被静默吞掉，导致精查结论全部写不进
#     缓存、每次扫描都要重跑全部精查。必须升版本强制重建。
# 14：升级精查核验（前景分块残差 + NCC + 跨时刻反证 + 音频包络加权，REFINE_VERSION 7→8）
#     并统一粗筛 _vote_pairs 的 DHASH_T_STRONG 兜底；丢弃旧派生配对缓存，feedback.sqlite 保留。
DB_VERSION = 14
_conn = None
_lock = threading.RLock()

# pairs 表的指标列（顺序与 deduplicator._metrics 对齐）
METRIC_COLS = ("score", "shared", "run_sec", "offset", "q0", "q1", "t0", "t1",
               "qd", "td", "matched", "total", "votes", "peak", "qfull", "tfull",
               "qpath", "tpath", "qpre", "qpost", "tpre", "tpost", "coverage", "temporal",
               "ambiguity", "low_confidence", "aggregate_run",
               "low_information", "geometry_state", "geometry_score",
               "geometry_rejected")


def app_dir() -> str:
    """持久数据目录（索引 + 指纹缓存同处一级，便于整体备份/清理）。"""
    if os.name == "posix" and os.uname().sysname == "Darwin":
        return os.path.expanduser("~/Library/Application Support/MediaDedup")
    base = os.environ.get("XDG_DATA_HOME") or os.path.join(
        os.path.expanduser("~"), ".local", "share")
    return os.path.join(base, "MediaDedup")


def db_path() -> str:
    return os.path.join(app_dir(), "index.sqlite")


def enabled() -> bool:
    return os.environ.get("MEDIADEDUP_NO_INDEX") != "1"


_SCHEMA = """
CREATE TABLE IF NOT EXISTS files (
    path       TEXT PRIMARY KEY,
    key        TEXT NOT NULL,
    size       INTEGER,
    mtime      REAL,
    kind       TEXT,
    md5        TEXT,
    ocr_text   TEXT,
    points     INTEGER,
    step       REAL,
    first_seen REAL,
    last_seen  REAL
);
CREATE INDEX IF NOT EXISTS idx_files_key ON files(key);

CREATE TABLE IF NOT EXISTS checked (
    key        TEXT PRIMARY KEY,
    partners   BLOB,
    min_threshold REAL
);

CREATE TABLE IF NOT EXISTS pairs (
    a          TEXT NOT NULL,
    b          TEXT NOT NULL,
    score      REAL,
    shared     REAL,
    run_sec    REAL,
    offset     REAL,
    q0         REAL,
    q1         REAL,
    t0         REAL,
    t1         REAL,
    qd         REAL,
    td         REAL,
    matched    INTEGER,
    total      INTEGER,
    votes      INTEGER,
    peak       REAL,
    qfull      REAL,
    tfull      REAL,
    qpath      TEXT,
    tpath      TEXT,
    qpre       REAL,
    qpost      REAL,
    tpre       REAL,
    tpost      REAL,
    coverage   REAL,
    temporal   REAL,
    ambiguity REAL,
    low_confidence INTEGER,
    aggregate_run REAL,
    low_information INTEGER,
    geometry_state TEXT,
    geometry_score REAL,
    geometry_rejected INTEGER,
    checked_at REAL,
    PRIMARY KEY (a, b)
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS runs (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    root       TEXT,
    started    REAL,
    finished   REAL,
    media      INTEGER,
    videos     INTEGER,
    groups     INTEGER,
    wasted     INTEGER,
    added      INTEGER,
    changed    INTEGER,
    unchanged  INTEGER
);
CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v TEXT);
"""


def connect():
    """惰性建立连接（模块级单例，配合可重入锁串行使用）。"""
    global _conn
    if not enabled():
        return None
    with _lock:
        if _conn is not None:
            return _conn
        try:
            os.makedirs(app_dir(), exist_ok=True)
            c = sqlite3.connect(db_path(), timeout=10.0, check_same_thread=False)
            c.execute("PRAGMA journal_mode=WAL")
            c.execute("PRAGMA synchronous=NORMAL")
            c.executescript(_SCHEMA)
            row = c.execute("SELECT v FROM meta WHERE k='version'").fetchone()
            if row is None:
                c.execute("INSERT INTO meta(k,v) VALUES('version',?)", (str(DB_VERSION),))
            else:
                # 同版本也可能缺列（版本号没变但建表语句后补了字段），
                # CREATE TABLE IF NOT EXISTS 不会补列，save_state 会静默失败。
                # 因此除了比对版本号，还要实测 pairs/checked 的列是否齐全。
                have = {r[1] for r in c.execute("PRAGMA table_info(pairs)")}
                stale = str(row[0]) != str(DB_VERSION) or not set(METRIC_COLS) <= have
                if stale:
                    # 结构升级：丢弃 checked/pairs 缓存（索引结果可重算）。
                    # 注意必须 DROP 而非 DELETE：旧 checked 表可能没有新增列
                    # （CREATE TABLE IF NOT EXISTS 不会改已存在表的结构），
                    # 只清数据会留下旧 schema，导致后续 SELECT 一直静默失败。
                    c.executescript(
                        "DROP TABLE IF EXISTS checked; DROP TABLE IF EXISTS pairs;")
                    c.executescript(_SCHEMA)
                    c.execute("UPDATE meta SET v=? WHERE k='version'", (str(DB_VERSION),))
            c.commit()
            _conn = c
            return c
        except Exception:
            return None


def _debug(msg):
    """索引写入失败不该影响主流程，但也不该完全无声——设 MEDIADEDUP_INDEX_DEBUG=1 可见。"""
    if os.environ.get("MEDIADEDUP_INDEX_DEBUG") == "1":
        import sys
        print(f"[indexdb] {msg}", file=sys.stderr)


def close():
    global _conn
    with _lock:
        if _conn is not None:
            try:
                _conn.commit()
                _conn.close()
            except Exception:
                pass
            _conn = None


# ---------------- 工具 ----------------
def partner_hash(key: str) -> int:
    """配对位图里用的 64 位摘要（跨进程稳定，不能用内置 hash）。"""
    return int.from_bytes(hashlib.blake2b(key.encode("utf-8", "surrogateescape"),
                                          digest_size=8).digest(), "little")


def _pack_hashes(hashes) -> bytes:
    if not _HAS_NUMPY:
        return b"".join(int(h).to_bytes(8, "little") for h in hashes)
    return np.asarray(list(hashes), dtype=np.uint64).tobytes()


def _unpack_hashes(blob) -> set:
    if not blob:
        return set()
    if not _HAS_NUMPY:
        return {int.from_bytes(blob[i:i + 8], "little")
                for i in range(0, len(blob) - 7, 8)}
    return set(np.frombuffer(blob, dtype=np.uint64).tolist())


# ---------------- 文件级 ----------------
def snapshot_paths() -> dict:
    """读取全部已知文件：path -> (key, size, mtime)。用于计算增量。"""
    c = connect()
    if c is None:
        return {}
    try:
        with _lock:
            rows = c.execute("SELECT path, key, size, mtime FROM files").fetchall()
        return {r[0]: (r[1], r[2], r[3]) for r in rows}
    except Exception:
        return {}


def diff(scanned, known: dict):
    """对比本次扫描结果与索引，返回 (added, changed, unchanged, stale_keys)。

    scanned : [(MediaFile, key), ...]
    known   : snapshot_paths() 的结果
    stale_keys: 已变更文件的**旧**签名键，用于清除其过期的比对状态
    """
    added, changed, unchanged, stale = [], [], [], []
    for media, key in scanned:
        old = known.get(media.path)
        if old is None:
            added.append(media)
        elif old[0] != key:
            changed.append(media)
            stale.append(old[0])
        else:
            unchanged.append(media)
    return added, changed, unchanged, stale


def upsert_files(records):
    """写入/更新文件行。records: [(path,key,size,mtime,kind,md5,ocr,points,step)]"""
    c = connect()
    if c is None or not records:
        return
    now = time.time()
    try:
        with _lock:
            c.executemany(
                "INSERT INTO files(path,key,size,mtime,kind,md5,ocr_text,points,step,"
                "first_seen,last_seen) VALUES(?,?,?,?,?,?,?,?,?,?,?) "
                "ON CONFLICT(path) DO UPDATE SET "
                "key=excluded.key,size=excluded.size,mtime=excluded.mtime,"
                "kind=excluded.kind,md5=excluded.md5,ocr_text=excluded.ocr_text,"
                "points=excluded.points,step=excluded.step,last_seen=excluded.last_seen",
                [(r[0], r[1], r[2], r[3], r[4], r[5], r[6], r[7], r[8], now, now)
                 for r in records])
            c.commit()
    except Exception:
        pass


def drop_missing(root_prefix: str, present_paths) -> int:
    """删除某个根目录下已不在磁盘上的文件行（连带清理其比对状态）。"""
    c = connect()
    if c is None:
        return 0
    present = set(present_paths)
    prefix = root_prefix.rstrip("/") + "/"
    try:
        with _lock:
            # 不用 LIKE：路径里可能出现 % 或 _ 被当成通配符，直接取全量再前缀匹配
            rows = c.execute("SELECT path, key FROM files").fetchall()
            gone = [(p, k) for p, k in rows
                    if p.startswith(prefix) and p not in present]
            if not gone:
                return 0
            keys = [k for _, k in gone]
            c.executemany("DELETE FROM files WHERE path=?", [(p,) for p, _ in gone])
            forget_keys(keys)
            c.commit()
            return len(gone)
    except Exception:
        return 0


# ---------------- 比对状态（位图） ----------------
def load_state(a_key: str):
    """读取某个签名的比对状态。

    返回 (checked: set[64bit 摘要], matches: {对方键: 指标元组}, min_threshold)。
    `checked` 里有、`matches` 里没有 = 比过且不相似；`min_threshold` 是这批
    比对用过的最低占比阈值，负结论仅在 min_threshold <= 当前阈值时可复用。
    """
    c = connect()
    if c is None:
        return set(), {}, 1.0
    try:
        cols = ",".join(METRIC_COLS)
        with _lock:
            row = c.execute("SELECT partners, min_threshold FROM checked WHERE key=?",
                            (a_key,)).fetchone()
            rows = c.execute(
                f"SELECT b,{cols} FROM pairs WHERE a=?", (a_key,)).fetchall()
            rev = c.execute(
                f"SELECT a,{cols} FROM pairs WHERE b=?", (a_key,)).fetchall()
        checked = _unpack_hashes(row[0] if row else None)
        cached_threshold = float(row[1]) if row and row[1] is not None else 1.0
        matches = {r[0]: r[1:] for r in rows}
        matches.update({r[0]: r[1:] for r in rev})
        return checked, matches, cached_threshold
    except Exception:
        return set(), {}, 1.0


def load_states(keys):
    """批量读取比对状态，避免每个视频三次 SQL 查询。

    返回 {key: (checked, matches, min_threshold)}；单个 key 的格式与 load_state 相同。
    """
    keys = list(keys)
    if not keys:
        return {}
    c = connect()
    if c is None:
        return {k: (set(), {}, 1.0) for k in keys}
    states = {k: [set(), {}, 1.0] for k in keys}
    key_set = set(keys)
    cols = ",".join(METRIC_COLS)
    try:
        with _lock:
            for start in range(0, len(keys), 500):
                chunk = keys[start:start + 500]
                marks = ",".join("?" for _ in chunk)
                for key, blob, threshold in c.execute(
                        f"SELECT key,partners,min_threshold FROM checked WHERE key IN ({marks})",
                        chunk):
                    states[key][0] = _unpack_hashes(blob)
                    states[key][2] = float(threshold) if threshold is not None else 1.0
                for side in ("a", "b"):
                    other = "b" if side == "a" else "a"
                    rows = c.execute(
                        f"SELECT {side},{other},{cols} FROM pairs WHERE {side} IN ({marks})",
                        chunk)
                    for row in rows:
                        key, partner, metrics = row[0], row[1], row[2:]
                        if partner in key_set:
                            states[key][1][partner] = metrics
                            states[partner][1][key] = metrics
        return {k: tuple(v) for k, v in states.items()}
    except Exception:
        return {k: (set(), {}, 1.0) for k in keys}


def save_state(updates, matches, threshold=1.0):
    """写回比对状态。

    updates: {key: [对方摘要, ...]}  只包含本次新比较的配对（双向各记一次）
    matches: [(a_key, b_key, 指标元组)]
    threshold: 本轮使用的占比阈值；与该行已有值取 min 存入 min_threshold，
               调低阈值重扫后旧负结论自动失效。
    """
    c = connect()
    if c is None:
        return
    now = time.time()
    try:
        with _lock:
            for key, hashes in updates.items():
                if not hashes:
                    continue
                row = c.execute("SELECT partners, min_threshold FROM checked WHERE key=?",
                                (key,)).fetchone()
                old = row[0] if row and row[0] else b""
                old_min = float(row[1]) if row and row[1] is not None else 1.0
                old_set = _unpack_hashes(old)
                # 去重后追加：阈值下调时重算的配对已在位图里，避免 blob 无限膨胀
                fresh = [h for h in hashes if h not in old_set]
                c.execute(
                    "INSERT INTO checked(key,partners,min_threshold) VALUES(?,?,?) "
                    "ON CONFLICT(key) DO UPDATE SET partners=excluded.partners,"
                    "min_threshold=min(excluded.min_threshold, min_threshold)",
                    (key, old + _pack_hashes(fresh), min(old_min, float(threshold))))
            if matches:
                payload = []
                for a_key, b_key, m in matches:
                    a, b = (a_key, b_key) if a_key <= b_key else (b_key, a_key)
                    payload.append((a, b) + tuple(m) + (now,))
                cols = ",".join(METRIC_COLS)
                sets = ",".join(f"{x}=excluded.{x}" for x in METRIC_COLS)
                c.executemany(
                    f"INSERT INTO pairs(a,b,{cols},checked_at) VALUES"
                    f"({','.join(['?'] * (len(METRIC_COLS) + 3))}) "
                    f"ON CONFLICT(a,b) DO UPDATE SET {sets},"
                    f"checked_at=excluded.checked_at", payload)
            c.commit()
    except Exception as e:
        _debug(f"save_state 失败：{e}")


def forget_keys(keys):
    """签名变化/文件删除时，清掉涉及它的比对状态。"""
    c = connect()
    if c is None or not keys:
        return
    try:
        with _lock:
            c.executemany("DELETE FROM checked WHERE key=?", [(k,) for k in keys])
            c.executemany("DELETE FROM pairs WHERE a=?", [(k,) for k in keys])
            c.executemany("DELETE FROM pairs WHERE b=?", [(k,) for k in keys])
            c.commit()
    except Exception:
        pass


# ---------------- 扫描汇总 ----------------
def record_run(root, started, media, videos, groups, wasted,
               added, changed, unchanged):
    c = connect()
    if c is None:
        return
    try:
        with _lock:
            c.execute(
                "INSERT INTO runs(root,started,finished,media,videos,groups,wasted,"
                "added,changed,unchanged) VALUES(?,?,?,?,?,?,?,?,?,?)",
                (root, started, time.time(), media, videos, groups, wasted,
                 added, changed, unchanged))
            c.commit()
    except Exception:
        pass


def last_run(root: str | None = None):
    """最近一次扫描汇总（可按根目录过滤）。"""
    c = connect()
    if c is None:
        return None
    try:
        with _lock:
            if root:
                row = c.execute(
                    "SELECT root,finished,media,videos,groups,wasted,added,changed,"
                    "unchanged FROM runs WHERE root=? ORDER BY id DESC LIMIT 1",
                    (root,)).fetchone()
            else:
                row = c.execute(
                    "SELECT root,finished,media,videos,groups,wasted,added,changed,"
                    "unchanged FROM runs ORDER BY id DESC LIMIT 1").fetchone()
        if not row:
            return None
        return {"root": row[0], "finished": row[1], "media": row[2], "videos": row[3],
                "groups": row[4], "wasted": row[5], "added": row[6],
                "changed": row[7], "unchanged": row[8]}
    except Exception:
        return None


# ---------------- 维护 ----------------
def prune(days: int = 90) -> int:
    """清理长期未见的文件行及其比对状态，返回删除的文件数。"""
    c = connect()
    if c is None:
        return 0
    cutoff = time.time() - days * 86400
    try:
        with _lock:
            rows = c.execute("SELECT path, key FROM files WHERE last_seen < ?",
                             (cutoff,)).fetchall()
            if not rows:
                c.execute("DELETE FROM runs WHERE finished < ?",
                          (time.time() - 365 * 86400,))
                c.commit()
                return 0
            keys = [k for _, k in rows]
            c.executemany("DELETE FROM files WHERE path=?", [(p,) for p, _ in rows])
            forget_keys(keys)
            c.commit()
            return len(rows)
    except Exception:
        return 0


def stats() -> dict:
    c = connect()
    if c is None:
        return {"files": 0, "pairs": 0, "checked": 0, "runs": 0, "bytes": 0,
                "path": db_path()}
    try:
        with _lock:
            f = c.execute("SELECT COUNT(*) FROM files").fetchone()[0]
            p = c.execute("SELECT COUNT(*) FROM pairs").fetchone()[0]
            k = c.execute("SELECT COUNT(*) FROM checked").fetchone()[0]
            r = c.execute("SELECT COUNT(*) FROM runs").fetchone()[0]
        size = 0
        for suffix in ("", "-wal"):
            try:
                size += os.path.getsize(db_path() + suffix)
            except OSError:
                pass
        return {"files": f, "pairs": p, "checked": k, "runs": r, "bytes": size,
                "path": db_path()}
    except Exception:
        return {"files": 0, "pairs": 0, "checked": 0, "runs": 0, "bytes": 0,
                "path": db_path()}


def clear() -> bool:
    """删除整个索引库（下次扫描会重建，只是变慢）。"""
    close()
    for suffix in ("", "-wal", "-shm"):
        try:
            os.remove(db_path() + suffix)
        except OSError:
            pass
    return True


def human(nbytes: float) -> str:
    v = float(nbytes)
    for unit in ("B", "KB", "MB", "GB"):
        if v < 1024:
            return f"{v:.1f} {unit}"
        v /= 1024
    return f"{v:.1f} TB"
