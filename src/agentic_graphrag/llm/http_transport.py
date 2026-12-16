"""Bounded HTTP connections shared by a provider's requests, without POST retries."""

from __future__ import annotations

import hashlib
import threading
from typing import Any, Protocol, runtime_checkable

import httpx

from agentic_graphrag.llm.responses import JSON_OBJECT

CONNECT_TIMEOUT_SECONDS = 3.0
WRITE_TIMEOUT_SECONDS = 30.0


class ResponseDecodeError(ValueError):
    """A successful HTTP response could not be decoded into a JSON object."""


def decode_response(response: httpx.Response, *, rerank: bool = False) -> dict[str, Any]:
    try:
        data = response.json()
        if rerank and isinstance(data, list):
            data = {"results": data}
        return JSON_OBJECT.validate_python(data)
    except ValueError as exc:
        raise ResponseDecodeError("Successful response body is not a JSON object") from exc


def http_timeout(seconds: float) -> httpx.Timeout:
    connect = min(CONNECT_TIMEOUT_SECONDS, seconds)
    return httpx.Timeout(
        connect=connect, read=seconds, write=min(WRITE_TIMEOUT_SECONDS, seconds), pool=connect
    )


class ProviderHttpPool:
    def __init__(self) -> None:
        self._clients: dict[tuple[str, str], httpx.Client] = {}
        self._lock = threading.Lock()

    def client(self, base_url: str, timeout_seconds: float, *, api_key: str = "") -> httpx.Client:
        # HTTP clients retain cookies: credentials must not share that state.
        key = (base_url, hashlib.sha256(api_key.encode()).hexdigest())
        with self._lock:
            if key not in self._clients:
                self._clients[key] = httpx.Client(
                    base_url=base_url,
                    timeout=http_timeout(timeout_seconds),
                    follow_redirects=False,
                )
            return self._clients[key]

    def post(
        self, path: str, payload: dict[str, Any], *, base_url: str, api_key: str, timeout: float
    ) -> dict[str, Any]:
        headers = {"Content-Type": "application/json"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        response = self.client(base_url, timeout, api_key=api_key).post(
            path, json=payload, headers=headers, timeout=http_timeout(timeout)
        )
        response.raise_for_status()
        return decode_response(response, rerank=path == "/rerank")

    def close(self) -> None:
        with self._lock:
            for client in self._clients.values():
                client.close()
            self._clients.clear()


@runtime_checkable
class PooledClient(Protocol):
    def use_http_pool(self, pool: ProviderHttpPool) -> None: ...


def share_http_pool(client: object, pool: ProviderHttpPool) -> None:
    """Only real HTTP-capable providers borrow a service's transport."""
    if isinstance(client, PooledClient):
        client.use_http_pool(pool)
