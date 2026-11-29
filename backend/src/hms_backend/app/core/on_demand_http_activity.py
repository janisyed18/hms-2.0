"""Opt-in, process-local HMS HTTP request accounting for synthetic Dev.

Only /api/ requests are tracked. Health checks are intentionally excluded.
An internal loopback-only endpoint exposes aggregate counters and process
generation without headers, tokens, paths or request data. The endpoint is
absent in current ECS deployments (on-demand fence path unset).

Process-local counters are NOT a global drain proof: other API replicas,
pending callbacks, requests admitted after sampling, and external write paths
must be independently excluded before any AWS stop.
"""
from __future__ import annotations

import ipaddress
import json
import threading
import uuid
from typing import Any

from starlette.types import ASGIApp, Receive, Scope, Send

from hms_backend.app.core.config import settings

_PATH = "/_internal/on-demand/http-activity"
_WRITE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})
_FENCE_PATH = "/run/hms-maintenance/state"


class HttpRequestCounter:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._generation = uuid.uuid4().hex
        self._started = 0
        self._finished = 0
        self._active = 0
        self._active_writes = 0
        self._writes_started = 0

    def begin(self, *, is_write: bool) -> None:
        with self._lock:
            self._started += 1
            self._active += 1
            if is_write:
                self._active_writes += 1
                self._writes_started += 1

    def finish(self, *, is_write: bool) -> None:
        with self._lock:
            self._finished += 1
            self._active -= 1
            if is_write:
                self._active_writes -= 1

    def snapshot(self) -> dict[str, int | str]:
        with self._lock:
            return {
                "schema": 1,
                "server_generation": self._generation,
                "api_started": self._started,
                "api_finished": self._finished,
                "active_api_requests": self._active,
                "active_api_writes": self._active_writes,
                "api_writes_started": self._writes_started,
            }


def _loopback(scope: Scope) -> bool:
    peer = scope.get("client")
    if not peer or not isinstance(peer[0], str):
        return False
    try:
        return ipaddress.ip_address(peer[0]).is_loopback
    except ValueError:
        return False


async def _reply(send: Send, status: int, payload: dict[str, Any]) -> None:
    await send({
        "type": "http.response.start",
        "status": status,
        "headers": [(b"content-type", b"application/json"),
                    (b"cache-control", b"no-store")],
    })
    await send({
        "type": "http.response.body",
        "body": json.dumps(payload, separators=(",", ":")).encode(),
    })


class OnDemandHttpActivityMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app
        self.counter = HttpRequestCounter()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        if scope["path"] == _PATH:
            if (
                scope.get("method") == "GET"
                and settings.environment == "dev"
                and settings.on_demand_write_fence_path == _FENCE_PATH
                and _loopback(scope)
            ):
                await _reply(send, 200, self.counter.snapshot())
            else:
                await _reply(send, 404, {"detail": "Not found"})
            return

        if not (
            settings.environment == "dev"
            and settings.on_demand_write_fence_path == _FENCE_PATH
            and scope["path"].startswith("/api/")
        ):
            await self.app(scope, receive, send)
            return

        write = scope["method"].upper() in _WRITE_METHODS
        self.counter.begin(is_write=write)
        try:
            await self.app(scope, receive, send)
        finally:
            # Do not drop errored/cancelled/streaming requests prematurely.
            self.counter.finish(is_write=write)
