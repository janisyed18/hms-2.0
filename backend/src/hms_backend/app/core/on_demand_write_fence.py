"""Opt-in fail-closed HTTP write fence for synthetic on-demand AWS Dev.

The gate is disabled by default (empty setting). When explicitly enabled,
all POST/PUT/PATCH/DELETE methods need an exact read-only host state of
"open\n". Missing/unreadable/invalid states reject with 503, no-cache.

This is not a drain barrier: existing in-flight requests, Celery tasks,
GET handlers with side effects, direct database access, and external signing
calls require separate independent verification.
"""
from __future__ import annotations

import os
import stat
from pathlib import Path

from starlette.types import ASGIApp, Receive, Scope, Send

from hms_backend.app.core.config import settings

_WRITE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})


def write_fence_open(path: str) -> bool:
    """Read the host-owned atomic marker on EVERY write. No cached state."""
    if not path or not Path(path).is_absolute():
        return False
    fd = -1
    try:
        fd = os.open(path, os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW)
        info = os.fstat(fd)
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_size > 32
            or stat.S_IMODE(info.st_mode) & 0o022
        ):
            return False
        return os.read(fd, 33) == b"open\n"
    except (OSError, ValueError):
        return False
    finally:
        if fd >= 0:
            os.close(fd)


class OnDemandWriteFenceMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        path = settings.on_demand_write_fence_path
        if not path or scope["method"].upper() not in _WRITE_METHODS:
            await self.app(scope, receive, send)
            return

        if not write_fence_open(path):
            await send({
                "type": "http.response.start",
                "status": 503,
                "headers": [
                    (b"content-type", b"application/json"),
                    (b"cache-control", b"no-store"),
                    (b"retry-after", b"60"),
                ],
            })
            await send({
                "type": "http.response.body",
                "body": b'{"detail":"Service temporarily unavailable for maintenance"}',
            })
            return

        await self.app(scope, receive, send)
