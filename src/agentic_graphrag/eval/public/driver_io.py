"""Bounded binary JSONL reads; a partial stdout line cannot defeat a timeout."""

from __future__ import annotations

import os
import selectors
import time
from typing import IO

MAX_REPLY_BYTES = 16 * 1024 * 1024
READ_BYTES = 64 * 1024


class LineReader:
    def __init__(self) -> None:
        self.buffer = bytearray()

    def read(self, stream: IO[bytes], timeout: float) -> bytes | None:
        deadline = time.monotonic() + timeout
        os.set_blocking(stream.fileno(), False)
        with selectors.DefaultSelector() as selector:
            selector.register(stream, selectors.EVENT_READ)
            while b"\n" not in self.buffer:
                remaining = deadline - time.monotonic()
                if remaining <= 0 or not selector.select(remaining):
                    return None
                data = os.read(stream.fileno(), READ_BYTES)
                if not data:
                    return b""
                self.buffer.extend(data)
                if len(self.buffer) > MAX_REPLY_BYTES:
                    raise ValueError("external driver response exceeds the protocol limit")
        line, _, rest = self.buffer.partition(b"\n")
        self.buffer = bytearray(rest)
        return bytes(line)
