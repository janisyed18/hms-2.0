"""Read-only two-sample local API activity probe; never authorizes shutdown.

Run inside the API container, using its OWN 127.0.0.1 port. Do not call
through CloudFront or the public Nginx proxy. An HTTP 404 or missing
process is an unknown state, not idle.
"""
from __future__ import annotations

import asyncio
import json
import re
import sys
import urllib.request
from typing import Any, cast

_URL = "http://127.0.0.1:8000/_internal/on-demand/http-activity"
_KEYS = frozenset({
    "schema", "server_generation", "api_started", "api_finished",
    "active_api_requests", "active_api_writes", "api_writes_started",
})
_GENERATION = re.compile(r"^[a-f0-9]{32}$")


class ApiActivityError(ValueError):
    pass


def require(value: bool, error: str) -> None:
    if not value:
        raise ApiActivityError(error)


def check(snapshot: Any) -> dict[str, Any]:
    require(isinstance(snapshot, dict) and set(snapshot) == _KEYS,
            "Unknown local API snapshot schema")
    require(type(snapshot["schema"]) is int and snapshot["schema"] == 1,
            "Unsupported API counter version")
    generation = snapshot["server_generation"]
    require(isinstance(generation, str) and bool(_GENERATION.fullmatch(generation)),
            "Invalid process generation")
    for key in _KEYS - {"schema", "server_generation"}:
        require(type(snapshot[key]) is int and snapshot[key] >= 0,
                "Invalid counter: " + key)
    require(snapshot["api_finished"] <= snapshot["api_started"] and
            snapshot["api_started"] - snapshot["api_finished"] ==
            snapshot["active_api_requests"], "Inconsistent request accounting")
    require(snapshot["active_api_writes"] <= snapshot["active_api_requests"] and
            snapshot["api_writes_started"] <= snapshot["api_started"],
            "Inconsistent write accounting")
    return cast(dict[str, Any], snapshot)


def evaluate(first: Any, second: Any) -> dict[str, Any]:
    a, b = check(first), check(second)
    require(a["server_generation"] == b["server_generation"],
            "API restarted or samples came from separate workers")
    for name in ("api_started", "api_finished", "api_writes_started"):
        require(b[name] >= a[name], "API request counters decreased")
    quiet = (
        a["active_api_requests"] == 0
        and b["active_api_requests"] == 0
        and a["api_started"] == b["api_started"]
        and a["api_finished"] == b["api_finished"]
        and a["api_writes_started"] == b["api_writes_started"]
    )
    return {
        "schema": 1,
        "single_api_process_quiet": quiet,
        "server_generation": a["server_generation"],
        "sufficient_to_stop_ec2": False,
        "unverified": [
            "other_api_processes", "future_requests_after_sample",
            "non_http_database_writers", "signer_and_celery_state",
            "external_ingress_fence", "backup_and_restore",
        ],
    }


def sample() -> Any:
    with urllib.request.urlopen(_URL, timeout=4) as response:  # noqa: S310
        require(response.status == 200, "Local activity endpoint not ready")
        body = response.read(2049)
        require(len(body) <= 2048, "Unreasonably large activity response")
        return json.loads(body)


async def collect() -> dict[str, Any]:
    first = await asyncio.to_thread(sample)
    await asyncio.sleep(3)
    second = await asyncio.to_thread(sample)
    return evaluate(first, second)


def main() -> int:
    try:
        result = asyncio.run(collect())
        print(json.dumps(result, sort_keys=True))
        return 0 if result["single_api_process_quiet"] else 2
    except Exception:  # noqa: BLE001 - unavailable/unparseable API must fail closed
        print("BLOCKED: local API activity cannot be verified", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
