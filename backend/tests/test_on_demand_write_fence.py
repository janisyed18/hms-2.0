"""No infrastructure modifications: direct ASGI middleware behavior tests."""
from __future__ import annotations

import os
import tempfile
from pathlib import Path

import httpx
import pytest
from starlette.responses import JSONResponse
from starlette.types import Receive, Scope, Send

from hms_backend.app.core.config import settings
from hms_backend.app.core.on_demand_write_fence import (
    OnDemandWriteFenceMiddleware,
    write_fence_open,
)


async def app(scope: Scope, receive: Receive, send: Send) -> None:
    response = JSONResponse({"upstream_called": True})
    await response(scope, receive, send)


@pytest.mark.asyncio
async def test_disabled_fence_preserves_existing_deployments(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "on_demand_write_fence_path", "")
    transport = httpx.ASGITransport(app=OnDemandWriteFenceMiddleware(app))
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        result = await client.post("/api/v1/inspections")
    assert result.status_code == 200
    assert result.json() == {"upstream_called": True}


@pytest.mark.asyncio
async def test_missing_or_blocked_marker_rejects_all_http_writes(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    marker = tmp_path / "maintenance" / "state"
    monkeypatch.setattr(settings, "on_demand_write_fence_path", str(marker))
    transport = httpx.ASGITransport(app=OnDemandWriteFenceMiddleware(app))
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        for method in ("POST", "PUT", "PATCH", "DELETE"):
            response = await client.request(method, "/api/v1/sync")
            assert response.status_code == 503
            assert response.headers["cache-control"] == "no-store"
            assert response.headers["retry-after"] == "60"
        marker.parent.mkdir()
        marker.write_bytes(b"blocked\n")
        assert (await client.post("/api/v1/auth/browser/refresh")).status_code == 503
        assert (await client.get("/api/v1/public/verify")).status_code == 200
        assert (await client.options("/api/v1/sync")).status_code == 200
        assert (await client.get("/health/ready")).status_code == 200


@pytest.mark.asyncio
async def test_open_marker_allows_writes_and_atomic_change_closes_fence(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    marker = tmp_path / "state"
    marker.write_bytes(b"open\n")
    marker.chmod(0o644)
    monkeypatch.setattr(settings, "on_demand_write_fence_path", str(marker))
    transport = httpx.ASGITransport(app=OnDemandWriteFenceMiddleware(app))
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        assert (await client.post("/api/v1/jobs")).status_code == 200
        tmp = tmp_path / "next"
        tmp.write_bytes(b"blocked\n")
        os.replace(tmp, marker)
        assert (await client.post("/api/v1/jobs")).status_code == 503


@pytest.mark.parametrize("contents", [
    b"", b"OPEN\n", b"open", b"open\ninvalid", b"unknown\n", b"x" * 100,
])
def test_unrecognized_marker_contents_fail_closed(
    tmp_path: Path, contents: bytes,
) -> None:
    marker = tmp_path / "state"
    marker.write_bytes(contents)
    assert write_fence_open(str(marker)) is False


def test_symlink_or_writable_marker_fails_closed(tmp_path: Path) -> None:
    marker = tmp_path / "state"
    marker.write_bytes(b"open\n")
    marker.chmod(0o666)
    assert write_fence_open(str(marker)) is False
    marker.chmod(0o644)
    link = tmp_path / "alias"
    link.symlink_to(marker)
    assert write_fence_open(str(link)) is False


def test_rejects_nonabsolute_path_and_missing_file() -> None:
    assert write_fence_open("relative/path") is False
    with tempfile.TemporaryDirectory() as directory:
        assert write_fence_open(str(Path(directory) / "missing")) is False
