# SPDX-License-Identifier: MIT

import asyncio
import hashlib
import json
import sqlite3
import time
from collections import OrderedDict
from typing import Any, Dict, Optional


def make_cache_key(url: str, params: Dict[str, Any]) -> str:
    """Create a deterministic SHA-256 cache key from URL and normalized options."""
    payload = json.dumps({"url": url, "params": params}, sort_keys=True, default=str)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


class BaseTTLCache:
    backend_name = "none"

    async def get(self, key: str) -> Optional[Dict[str, Any]]:
        return None

    async def set(self, key: str, value: Dict[str, Any]) -> None:
        return None

    async def size(self) -> int:
        return 0

    async def close(self) -> None:
        return None


class MemoryTTLCache(BaseTTLCache):
    """Fast in-process LRU + TTL cache (zero disk I/O)."""

    backend_name = "memory"

    def __init__(self, ttl_seconds: int = 300, max_entries: int = 500):
        self._ttl = max(0, ttl_seconds)
        self._max_entries = max(1, max_entries)
        self._data: OrderedDict[str, tuple[float, Dict[str, Any]]] = OrderedDict()
        self._lock = asyncio.Lock()

    async def get(self, key: str) -> Optional[Dict[str, Any]]:
        if self._ttl <= 0:
            return None
        now = time.monotonic()
        async with self._lock:
            item = self._data.get(key)
            if item is None:
                return None
            expires_at, value = item
            if now >= expires_at:
                del self._data[key]
                return None
            self._data.move_to_end(key)
            return value

    async def set(self, key: str, value: Dict[str, Any]) -> None:
        if self._ttl <= 0:
            return
        expires_at = time.monotonic() + self._ttl
        async with self._lock:
            self._data[key] = (expires_at, value)
            self._data.move_to_end(key)
            while len(self._data) > self._max_entries:
                self._data.popitem(last=False)

    async def size(self) -> int:
        now = time.monotonic()
        async with self._lock:
            expired = [k for k, (exp, _) in self._data.items() if now >= exp]
            for k in expired:
                del self._data[k]
            return len(self._data)


class SQLiteTTLCache(BaseTTLCache):
    """Optional SQLite-backed TTL cache (persists across restarts and shares across workers)."""

    backend_name = "sqlite"

    def __init__(self, db_path: str = "llm_reader_cache.db", ttl_seconds: int = 300, max_entries: int = 2000):
        self._db_path = db_path
        self._ttl = max(0, ttl_seconds)
        self._max_entries = max(1, max_entries)
        self._conn = sqlite3.connect(self._db_path, check_same_thread=False)
        self._conn.execute("PRAGMA journal_mode=WAL;")
        self._conn.execute("PRAGMA synchronous=NORMAL;")
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS read_cache (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL,
                expires_at REAL NOT NULL,
                updated_at REAL NOT NULL
            )
            """
        )
        self._conn.commit()
        self._lock = asyncio.Lock()

    def _get_sync(self, key: str, now: float) -> Optional[Dict[str, Any]]:
        row = self._conn.execute(
            "SELECT value, expires_at FROM read_cache WHERE key = ?", (key,)
        ).fetchone()
        if not row:
            return None
        raw_val, expires_at = row
        if now >= expires_at:
            self._conn.execute("DELETE FROM read_cache WHERE key = ?", (key,))
            self._conn.commit()
            return None
        return json.loads(raw_val)

    def _set_sync(self, key: str, raw_val: str, expires_at: float, now: float) -> None:
        self._conn.execute(
            """
            INSERT INTO read_cache (key, value, expires_at, updated_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(key) DO UPDATE SET
                value = excluded.value,
                expires_at = excluded.expires_at,
                updated_at = excluded.updated_at
            """,
            (key, raw_val, expires_at, now),
        )
        self._conn.execute("DELETE FROM read_cache WHERE expires_at <= ?", (now,))
        count = self._conn.execute("SELECT COUNT(*) FROM read_cache").fetchone()[0]
        if count > self._max_entries:
            overflow = count - self._max_entries
            self._conn.execute(
                "DELETE FROM read_cache WHERE key IN (SELECT key FROM read_cache ORDER BY updated_at ASC LIMIT ?)",
                (overflow,),
            )
        self._conn.commit()

    def _size_sync(self, now: float) -> int:
        self._conn.execute("DELETE FROM read_cache WHERE expires_at <= ?", (now,))
        self._conn.commit()
        return self._conn.execute("SELECT COUNT(*) FROM read_cache").fetchone()[0]

    async def get(self, key: str) -> Optional[Dict[str, Any]]:
        if self._ttl <= 0:
            return None
        now = time.time()
        async with self._lock:
            return await asyncio.to_thread(self._get_sync, key, now)

    async def set(self, key: str, value: Dict[str, Any]) -> None:
        if self._ttl <= 0:
            return
        now = time.time()
        expires_at = now + self._ttl
        raw_val = json.dumps(value)
        async with self._lock:
            await asyncio.to_thread(self._set_sync, key, raw_val, expires_at, now)

    async def size(self) -> int:
        now = time.time()
        async with self._lock:
            return await asyncio.to_thread(self._size_sync, now)

    async def close(self) -> None:
        async with self._lock:
            self._conn.close()


def create_cache(
    backend: str = "memory",
    ttl_seconds: int = 300,
    max_entries: int = 500,
    db_path: str = "llm_reader_cache.db",
) -> BaseTTLCache:
    mode = (backend or "memory").strip().lower()
    if ttl_seconds <= 0 or mode == "none":
        return BaseTTLCache()
    if mode == "sqlite":
        return SQLiteTTLCache(db_path=db_path, ttl_seconds=ttl_seconds, max_entries=max_entries)
    return MemoryTTLCache(ttl_seconds=ttl_seconds, max_entries=max_entries)
