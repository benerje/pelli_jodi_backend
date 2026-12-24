"""Cloudflare Python Workers compatibility shims for runtime dependencies.

Pyodide sockets do not implement TLS, so ``httpx``/``urllib`` cannot reach HTTPS endpoints.
Cloudflare's ``workers.fetch`` (JavaScript fetch) can. This module swaps the small surface of
``httpx.AsyncClient`` used by the backend for a fetch-backed implementation, and replaces
Starlette's thread-pool helper (Workers have no threads) with inline execution.

Imported only from the Worker entrypoint; local Python execution is unaffected.
"""

from __future__ import annotations

import asyncio
import base64
import inspect
import json as _json
from typing import Any
from urllib.parse import urlencode

from app.shared.async_utils import maybe_await  # noqa: F401 - re-exported for Worker callers

_background_tasks: set[asyncio.Task] = set()


def run_background(coro: Any) -> asyncio.Task:
    """Schedule an async side effect that must finish before the Worker invocation ends."""
    task = asyncio.ensure_future(coro)
    _background_tasks.add(task)

    def _cleanup(done: asyncio.Task) -> None:
        _background_tasks.discard(done)
        if done.cancelled():
            return
        exc = done.exception()
        if exc is not None:
            import logging

            logging.getLogger(__name__).warning('Worker background task failed: %s', type(exc).__name__)

    task.add_done_callback(_cleanup)
    try:
        from workers import wait_until

        wait_until(task)
    except Exception:  # noqa: BLE001, S110 - outside workerd (tests) the task still runs on the loop
        pass
    return task


async def fetch_json(
    method: str,
    url: str,
    *,
    headers: dict[str, str] | None = None,
    json_body: Any = None,
    timeout: float = 20.0,  # noqa: ASYNC109
) -> tuple[int, Any]:
    """Perform an HTTPS request through Cloudflare's fetch API and decode the JSON body."""
    from workers import fetch as worker_fetch

    request_headers = dict(headers or {})
    body = None
    if json_body is not None:
        body = _json.dumps(json_body)
        request_headers.setdefault('Content-Type', 'application/json')
    response = await asyncio.wait_for(
        worker_fetch(url, method=method.upper(), headers=request_headers, body=body),
        timeout=timeout,
    )
    status = int(response.status)
    text = await response.text()
    try:
        data = _json.loads(text) if text else None
    except ValueError:
        data = text
    return status, data


async def fetch_bytes(
    method: str,
    url: str,
    *,
    headers: dict[str, str] | None = None,
    body: bytes | None = None,
    timeout: float = 30.0,  # noqa: ASYNC109
) -> tuple[int, bytes]:
    """Perform a binary HTTPS request through Cloudflare's fetch API."""
    import js
    from workers import fetch as worker_fetch

    request_headers = dict(headers or {})
    js_body = js.Uint8Array.new(body) if body is not None else None
    response = await asyncio.wait_for(
        worker_fetch(url, method=method.upper(), headers=request_headers, body=js_body),
        timeout=timeout,
    )
    status = int(response.status)
    data = await response.bytes()
    return status, bytes(data)


class FetchResponse:
    """Minimal ``httpx.Response`` replacement."""

    def __init__(self, status_code: int, content: bytes, headers: dict[str, str]) -> None:
        self.status_code = status_code
        self.content = content
        self.headers = headers

    @property
    def text(self) -> str:
        return self.content.decode('utf-8', errors='replace')

    def json(self) -> Any:
        return _json.loads(self.content.decode('utf-8'))


class FetchAsyncClient:
    """Minimal ``httpx.AsyncClient`` replacement backed by ``workers.fetch``."""

    def __init__(self, *, timeout: float | None = 10.0, headers: dict[str, str] | None = None, **_: Any) -> None:
        self.timeout = timeout if timeout is not None else 30.0
        self.headers = dict(headers or {})

    async def __aenter__(self) -> FetchAsyncClient:
        return self

    async def __aexit__(self, exc_type, exc, tb) -> bool:
        return False

    async def request(
        self,
        method: str,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        params: dict[str, Any] | None = None,
        json: Any = None,
        data: Any = None,
        content: Any = None,
        auth: Any = None,
        timeout: float | None = None,  # noqa: ASYNC109
    ) -> FetchResponse:
        merged_headers = {**self.headers, **(headers or {})}
        if auth is not None:
            if isinstance(auth, (tuple, list)) and len(auth) == 2:
                token = base64.b64encode(f'{auth[0]}:{auth[1]}'.encode()).decode()
                merged_headers.setdefault('Authorization', f'Basic {token}')
            elif callable(auth):
                request = _AuthRequest(method.upper(), url, merged_headers)
                auth = auth(request)
                merged_headers = dict(auth.headers)
        if params:
            separator = '&' if '?' in url else '?'
            url = f'{url}{separator}{urlencode(params, doseq=True)}'
        body_bytes: bytes | None = None
        if json is not None:
            body_bytes = _json.dumps(json).encode()
            merged_headers.setdefault('Content-Type', 'application/json')
        elif content is not None:
            body_bytes = content if isinstance(content, bytes) else str(content).encode()
        elif data is not None:
            if isinstance(data, bytes):
                body_bytes = data
            elif isinstance(data, str):
                body_bytes = data.encode()
            else:
                body_bytes = urlencode(data, doseq=True).encode()
                merged_headers.setdefault('Content-Type', 'application/x-www-form-urlencoded')
        status, response_bytes = await fetch_bytes(
            method,
            url,
            headers=merged_headers,
            body=body_bytes,
            timeout=timeout if timeout is not None else self.timeout,
        )
        return FetchResponse(status, response_bytes, merged_headers)

    async def get(self, url: str, **kwargs: Any) -> FetchResponse:
        return await self.request('GET', url, **kwargs)

    async def post(self, url: str, **kwargs: Any) -> FetchResponse:
        return await self.request('POST', url, **kwargs)

    async def put(self, url: str, **kwargs: Any) -> FetchResponse:
        return await self.request('PUT', url, **kwargs)

    async def patch(self, url: str, **kwargs: Any) -> FetchResponse:
        return await self.request('PATCH', url, **kwargs)

    async def delete(self, url: str, **kwargs: Any) -> FetchResponse:
        return await self.request('DELETE', url, **kwargs)


class _AuthRequest:
    def __init__(self, method: str, url: str, headers: dict[str, str]) -> None:
        self.method = method
        self.url = url
        self.headers = headers


async def _run_inline(func, *args, **kwargs):
    result = func(*args, **kwargs)
    if inspect.isawaitable(result):
        result = await result
    return result


def install() -> None:
    """Patch third-party modules for the Workers runtime."""
    import httpx
    import starlette.concurrency

    httpx.AsyncClient = FetchAsyncClient  # type: ignore[misc,assignment]
    starlette.concurrency.run_in_threadpool = _run_inline  # type: ignore[assignment]


install()
