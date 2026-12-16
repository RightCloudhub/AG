"""Small thread-safe cache shared by retrieval and answer caching."""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from typing import Any


@dataclass
class CacheEntry:
    value: Any
    created_at: float
    ttl_seconds: float | None = None

    def expired(self, now: float | None = None) -> bool:
        if self.ttl_seconds is None:
            return False
        t = now if now is not None else time.time()
        return (t - self.created_at) > self.ttl_seconds


class MemoryCache:
    """Thread-safe in-process cache with optional TTL."""

    def __init__(self, *, max_entries: int = 10_000) -> None:
        self.max_entries = max_entries
        self._data: dict[str, CacheEntry] = {}
        self._lock = threading.Lock()
        self.hits = 0
        self.misses = 0

    def get(self, key: str) -> Any | None:
        with self._lock:
            entry = self._data.get(key)
            if entry is None:
                self.misses += 1
                return None
            if entry.expired():
                del self._data[key]
                self.misses += 1
                return None
            self.hits += 1
            return entry.value

    def set(self, key: str, value: Any, *, ttl_seconds: float | None = None) -> None:
        with self._lock:
            if len(self._data) >= self.max_entries and key not in self._data:
                oldest = min(self._data.items(), key=lambda kv: kv[1].created_at)
                del self._data[oldest[0]]
            self._data[key] = CacheEntry(
                value=value, created_at=time.time(), ttl_seconds=ttl_seconds
            )

    def invalidate_prefix(self, prefix: str) -> int:
        with self._lock:
            keys = [k for k in self._data if k.startswith(prefix)]
            for key in keys:
                del self._data[key]
            return len(keys)

    def clear(self) -> None:
        with self._lock:
            self._data.clear()

    def stats(self) -> dict[str, int]:
        with self._lock:
            return {"size": len(self._data), "hits": self.hits, "misses": self.misses}
