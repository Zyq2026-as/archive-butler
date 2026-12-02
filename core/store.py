"""记录库：用 SQLite 保存归档记录与操作历史（比 JSON 更适合频繁读写）。

性能：每个线程复用一条连接，启用 WAL + NORMAL 同步；建表只做一次。
这样列表/看板/归档线程同时查询时不会反复建连接、反复刷盘。
"""
from __future__ import annotations

import sqlite3
import threading
import time
from pathlib import Path

from . import settings

DB_NAME = "归档记录.db"

_local = threading.local()
_schema_lock = threading.Lock()
_schema_ready = False


def _db_path() -> Path:
    return settings.APP_DIR / DB_NAME


def _init_schema(conn: sqlite3.Connection) -> None:
    global _schema_ready
    if _schema_ready:
        return
    with _schema_lock:
        if _schema_ready:
            return
        conn.execute(
            """CREATE TABLE IF NOT EXISTS records (
                path TEXT PRIMARY KEY,
                name TEXT,
                target TEXT,
                mode TEXT,
                size_bytes INTEGER,
                status TEXT,
                archived_at REAL
            )"""
        )
        conn.execute(
            """CREATE TABLE IF NOT EXISTS history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts REAL,
                action TEXT,
                target TEXT,
                note TEXT
            )"""
        )
        conn.commit()
        _schema_ready = True


def connect() -> sqlite3.Connection:
    conn = getattr(_local, "conn", None)
    if conn is not None:
        return conn
    conn = sqlite3.connect(str(_db_path()), timeout=8, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute("PRAGMA busy_timeout=8000")
        conn.execute("PRAGMA cache_size=-8192")
    except sqlite3.Error:
        pass
    _init_schema(conn)
    _local.conn = conn
    return conn


def upsert_record(path: str, name: str, target: str, mode: str, size: int,
                  status: str) -> None:
    with connect() as conn:
        conn.execute(
            "INSERT INTO records(path,name,target,mode,size_bytes,status,archived_at) "
            "VALUES(?,?,?,?,?,?,?) ON CONFLICT(path) DO UPDATE SET "
            "name=excluded.name,target=excluded.target,mode=excluded.mode,"
            "size_bytes=excluded.size_bytes,status=excluded.status,"
            "archived_at=excluded.archived_at",
            (path, name, target, mode, size, status, time.time()),
        )
        conn.commit()


def get_record(path: str) -> sqlite3.Row | None:
    conn = connect()
    return conn.execute("SELECT * FROM records WHERE path=?", (path,)).fetchone()


def list_records(status: str | None = None) -> list[sqlite3.Row]:
    conn = connect()
    if status:
        return conn.execute(
            "SELECT * FROM records WHERE status=? ORDER BY archived_at DESC", (status,)
        ).fetchall()
    return conn.execute("SELECT * FROM records ORDER BY archived_at DESC").fetchall()


def delete_record(path: str) -> None:
    with connect() as conn:
        conn.execute("DELETE FROM records WHERE path=?", (path,))
        conn.commit()


def log(action: str, target: str, note: str = "") -> None:
    with connect() as conn:
        conn.execute(
            "INSERT INTO history(ts,action,target,note) VALUES(?,?,?,?)",
            (time.time(), action, target, note),
        )
        conn.commit()


def fetch_history(limit: int = 200) -> list[sqlite3.Row]:
    conn = connect()
    return conn.execute(
        "SELECT * FROM history ORDER BY id DESC LIMIT ?", (limit,)
    ).fetchall()
