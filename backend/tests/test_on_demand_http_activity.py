"""Process-local API accounting and internal-only observation tests."""
from __future__ import annotations

import asyncio

import httpx
import pytest
from starlette.responses import JSONResponse
from starlette.types import Receive, Scope, Send

from hms_backend.app.core.config import settings
from hms_backend.app.core.on_demand_http_activity import (
    OnDemandHttpActivityMiddleware,
)
from hms_backend.app.tooling.on_demand_http_activity_probe import (
    ApiActivityError,
    evaluate,
)

ENDPOINT = "/_internal/on-demand/http-activity"


@pytest.mark.asyncio
async def test_current_deployments_have_no_activity_endpoint(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "on_demand_write_fence_path", "")
    async def responder(scope: Scope, receive: Receive, send: Send) -> None:
        await JSONResponse({"done": True})(scope, receive, send)
    app = OnDemandHttpActivityMiddleware(responder)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test",
    ) as client:
        assert (await client.get(ENDPOINT)).status_code == 404


@pytest.mark.asyncio
async def test_activity_counts_requests_until_completion_and_excludes_probe(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "environment", "dev")
    monkeypatch.setattr(
        settings, "on_demand_write_fence_path", "/run/hms-maintenance/state",
    )
    entered = asyncio.Event()
    release = asyncio.Event()

    async def responder(scope: Scope, receive: Receive, send: Send) -> None:
        if scope["path"] == "/api/hold":
            entered.set()
            await release.wait()
        await JSONResponse({"done": True})(scope, receive, send)

    app = OnDemandHttpActivityMiddleware(responder)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test",
    ) as client:
        task = asyncio.create_task(client.post("/api/hold"))
        await asyncio.wait_for(entered.wait(), timeout=2)
        active = (await client.get(ENDPOINT)).json()
        assert active["active_api_requests"] == 1
        assert active["active_api_writes"] == 1
        assert active["api_started"] == 1
        assert active["api_finished"] == 0
        release.set()
        assert (await task).status_code == 200
        done = (await client.get(ENDPOINT)).json()
        assert done["active_api_requests"] == 0
        assert done["active_api_writes"] == 0
        assert done["api_started"] == done["api_finished"] == 1
        assert (await client.get("/health/ready")).status_code == 200
        assert (await client.get(ENDPOINT)).json() == done


@pytest.mark.asyncio
async def test_probe_denies_remote_peer_and_non_get(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "environment", "dev")
    monkeypatch.setattr(
        settings, "on_demand_write_fence_path", "/run/hms-maintenance/state",
    )
    async def responder(scope: Scope, receive: Receive, send: Send) -> None:
        await JSONResponse({"done": True})(scope, receive, send)
    app = OnDemandHttpActivityMiddleware(responder)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, client=("203.0.113.8", 5000)),
        base_url="http://test",
    ) as remote:
        assert (await remote.get(ENDPOINT)).status_code == 404
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test",
    ) as local:
        assert (await local.post(ENDPOINT)).status_code == 404


@pytest.mark.asyncio
async def test_exception_path_always_clears_active_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "environment", "dev")
    monkeypatch.setattr(
        settings, "on_demand_write_fence_path", "/run/hms-maintenance/state",
    )

    async def failing(_scope: Scope, _receive: Receive, _send: Send) -> None:
        raise RuntimeError("synthetic test failure")

    app = OnDemandHttpActivityMiddleware(failing)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test",
    ) as client:
        with pytest.raises(RuntimeError, match="synthetic test failure"):
            await client.post("/api/v1/test")
        status = (await client.get(ENDPOINT)).json()
    assert status["active_api_requests"] == 0
    assert status["active_api_writes"] == 0
    assert status["api_started"] == status["api_finished"] == 1


def example(
    started: int = 4, finished: int = 4, active: int = 0
) -> dict[str, int | str]:
    return {
        "schema": 1,
        "server_generation": "a" * 32,
        "api_started": started,
        "api_finished": finished,
        "active_api_requests": active,
        "active_api_writes": 0,
        "api_writes_started": 2,
    }


def test_two_quiet_samples_do_not_authorize_stop() -> None:
    value = evaluate(example(), example())
    assert value["single_api_process_quiet"] is True
    assert value["sufficient_to_stop_ec2"] is False


def test_new_get_during_sample_is_not_quiet() -> None:
    value = evaluate(example(), example(started=5, finished=5))
    assert value["single_api_process_quiet"] is False


@pytest.mark.parametrize(("a", "b"), [
    (example(), {**example(), "server_generation": "b" * 32}),
    (example(), example(started=5, finished=4, active=0)),
    (example(), {**example(), "active_api_writes": True}),
    (example(), {**example(), "schema": 2}),
    (example(), {"schema": 1}),
    (example(), example(started=3, finished=3)),
])
def test_unknown_or_malformed_activity_rejects(
    a: dict[str, int | str], b: dict[str, int | str],
) -> None:
    with pytest.raises(ApiActivityError):
        evaluate(a, b)
