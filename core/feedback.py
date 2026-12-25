"""Persistent user feedback for media-pair false positives.

This database is intentionally separate from ``index.sqlite``: index rebuilds,
pruning, algorithm-version migrations, and ``indexdb.clear()`` must not erase a
user's explicit "these are not the same" decision.

Pair identity is the canonical real path, not transient scan order, signature
cache key, SQLite row id, or Python's process-randomized hash. A feedback record
therefore follows the selected filesystem paths across rescans and index rebuilds.
"""
from __future__ import annotations

import os
import sqlite3
import time
from itertools import combinations
from typing import Iterable


def _app_dir() -> str:
    if os.name == "posix" and os.uname().sysname == "Darwin":
        return os.path.expanduser("~/Library/Application Support/MediaDedup")
    base = os.environ.get("XDG_DATA_HOME") or os.path.join(
        os.path.expanduser("~"), ".local", "share")
    return os.path.join(base, "MediaDedup")


def db_path() -> str:
    """Location of the independent, durable user feedback database."""
    return os.path.join(_app_dir(), "feedback.sqlite")


def canonical_path(path: str) -> str:
    """Normalize a media path consistently for pair identity."""
    return os.path.normcase(os.path.realpath(os.path.abspath(os.path.expanduser(path))))


def canonical_pair(path_a: str, path_b: str) -> tuple[str, str]:
    """Return a direction-independent pair key.

    Raises ValueError for a self-pair or empty path so callers cannot silently
    persist an invalid dismissal.
    """
    a, b = canonical_path(path_a), canonical_path(path_b)
    if not a or not b or a == b:
        raise ValueError("a feedback pair must contain two different file paths")
    return tuple(sorted((a, b)))


def _connect(db_file: str | None = None) -> sqlite3.Connection:
    target = db_file or db_path()
    os.makedirs(os.path.dirname(target), exist_ok=True)
    conn = sqlite3.connect(target, timeout=10.0)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute(
        """CREATE TABLE IF NOT EXISTS ignored_pairs (
               path_a TEXT NOT NULL,
               path_b TEXT NOT NULL,
               created_at REAL NOT NULL,
               reason TEXT NOT NULL DEFAULT '',
               PRIMARY KEY (path_a, path_b),
               CHECK (path_a < path_b)
           ) WITHOUT ROWID""")
    return conn


def mark_not_duplicate(path_a: str, path_b: str, reason: str = "", *,
                       db_file: str | None = None) -> tuple[str, str]:
    """Persist an explicit negative pair decision; repeat marking is idempotent.

    ``db_file`` is an optional injection point for isolated tests. Production
    callers should omit it and use the independent per-user feedback database.
    Returns the canonical pair key.
    """
    a, b = canonical_pair(path_a, path_b)
    conn = _connect(db_file)
    try:
        conn.execute(
            """INSERT INTO ignored_pairs(path_a,path_b,created_at,reason)
               VALUES(?,?,?,?)
               ON CONFLICT(path_a,path_b) DO UPDATE SET
                   created_at=excluded.created_at, reason=excluded.reason""",
            (a, b, time.time(), str(reason or "")))
        conn.commit()
    finally:
        conn.close()
    return a, b


def mark_not_duplicate_pairs(pairs: Iterable[tuple[str, str]], reason: str = "", *,
                            db_file: str | None = None) -> set[tuple[str, str]]:
    """Atomically persist multiple negative pair decisions; repeats are idempotent."""
    keys = {canonical_pair(a, b) for a, b in pairs}
    if not keys:
        return set()
    conn = _connect(db_file)
    try:
        conn.executemany(
            """INSERT INTO ignored_pairs(path_a,path_b,created_at,reason)
               VALUES(?,?,?,?)
               ON CONFLICT(path_a,path_b) DO UPDATE SET
                   created_at=excluded.created_at, reason=excluded.reason""",
            [(a, b, time.time(), str(reason or "")) for a, b in sorted(keys)])
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
    return keys


def feedback_pairs(paths: Iterable[str], base_path: str | None = None) -> list[tuple[str, str]]:
    """Build canonical pair keys for either all-pairs or one-base markings."""
    unique = list(dict.fromkeys(canonical_path(path) for path in paths if path))
    if len(unique) < 2:
        return []
    if base_path is not None:
        base = canonical_path(base_path)
        if base not in unique:
            raise ValueError("base path must be one of the selected files")
        return [canonical_pair(base, path) for path in unique if path != base]
    # ponytail: 两两关系最坏 O(n²)；真出现万级分组再改按组存储并匹配时展开。
    return [canonical_pair(a, b) for a, b in combinations(unique, 2)]


def unmark_not_duplicate(path_a: str, path_b: str, *,
                         db_file: str | None = None) -> bool:
    """Remove a prior negative decision; return whether a row was removed."""
    a, b = canonical_pair(path_a, path_b)
    conn = _connect(db_file)
    try:
        cur = conn.execute(
            "DELETE FROM ignored_pairs WHERE path_a=? AND path_b=?", (a, b))
        conn.commit()
        return cur.rowcount > 0
    finally:
        conn.close()


def is_ignored(path_a: str, path_b: str, *, db_file: str | None = None) -> bool:
    """Check a direction-independent explicit non-duplicate decision."""
    try:
        a, b = canonical_pair(path_a, path_b)
    except (TypeError, ValueError, OSError):
        return False
    target = db_file or db_path()
    if not os.path.isfile(target):
        return False
    try:
        conn = _connect(target)
        try:
            return conn.execute(
                "SELECT 1 FROM ignored_pairs WHERE path_a=? AND path_b=? LIMIT 1",
                (a, b)).fetchone() is not None
        finally:
            conn.close()
    except sqlite3.Error:
        # A feedback DB read problem must not make scanning fail; it is surfaced
        # by ``list_ignored``/caller logging if desired and behaves as no filter.
        return False


def get_ignored_pairs(paths: Iterable[str] | None = None, *,
                      db_file: str | None = None) -> set[tuple[str, str]]:
    """Return canonical ignored pairs, optionally restricted to scanned paths.

    The caller can use the result to split candidate groups so no output group
    ever contains an explicitly rejected pair, even through a third-file hub.
    """
    target = db_file or db_path()
    if not os.path.isfile(target):
        return set()
    try:
        scanned = None if paths is None else {canonical_path(p) for p in paths}
        conn = _connect(target)
        try:
            rows = conn.execute(
                "SELECT path_a,path_b FROM ignored_pairs").fetchall()
        finally:
            conn.close()
        if scanned is None:
            return {(a, b) for a, b in rows}
        return {(a, b) for a, b in rows if a in scanned and b in scanned}
    except (sqlite3.Error, OSError, TypeError, ValueError):
        return set()


def list_ignored(*, db_file: str | None = None) -> list[dict]:
    """Return all saved feedback rows for an optional future review/undo UI."""
    target = db_file or db_path()
    if not os.path.isfile(target):
        return []
    try:
        conn = _connect(target)
        try:
            rows = conn.execute(
                "SELECT path_a,path_b,created_at,reason FROM ignored_pairs "
                "ORDER BY created_at DESC").fetchall()
        finally:
            conn.close()
        return [{"path_a": a, "path_b": b, "created_at": ts, "reason": why}
                for a, b, ts, why in rows]
    except sqlite3.Error:
        return []


def clear_feedback(*, db_file: str | None = None) -> bool:
    """Explicitly clear feedback only; never called by index maintenance."""
    target = db_file or db_path()
    try:
        if not os.path.isfile(target):
            return True
        conn = _connect(target)
        try:
            conn.execute("DELETE FROM ignored_pairs")
            conn.commit()
        finally:
            conn.close()
        return True
    except (sqlite3.Error, OSError):
        return False
