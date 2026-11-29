"""Observational, opt-in certificate-engine activity probe for synthetic Dev.

Only a single private gRPC signer instance can be sampled. This DOES NOT
prove no future rendering will occur, that traffic has been fenced, that there
are no other replicas, or that EC2 may be stopped. It cannot authorize stop.
"""
from __future__ import annotations

import asyncio
import json
import re
import sys
from typing import Any, cast

import grpc  # type: ignore[import-untyped]
from google.protobuf import empty_pb2, wrappers_pb2  # type: ignore[import-untyped]

from hms_backend.app.core.config import settings

_METHOD = "/hms.certificate.internal.v1.RenderActivity/Get"
_GENERATION = re.compile(r"^[0-9a-f]{32}$")
_FIELDS = frozenset({
    "schema", "server_generation", "active_render_calls",
    "render_started", "render_finished",
})


class SignerActivityError(ValueError):
    pass


def require(condition: bool, reason: str) -> None:
    if not condition:
        raise SignerActivityError(reason)


def validate_snapshot(snapshot: Any) -> dict[str, Any]:
    require(isinstance(snapshot, dict) and set(snapshot) == _FIELDS,
            "Signer status schema is unknown")
    require(type(snapshot["schema"]) is int and snapshot["schema"] == 1,
            "Unknown signer activity version")
    ident = snapshot["server_generation"]
    require(isinstance(ident, str) and bool(_GENERATION.fullmatch(ident)),
            "Signer process identity invalid")
    for name in ("active_render_calls", "render_started", "render_finished"):
        require(type(snapshot[name]) is int and snapshot[name] >= 0,
                "Invalid or missing signer activity counter")
    require(
        snapshot["render_finished"] <= snapshot["render_started"] and
        snapshot["active_render_calls"] ==
        snapshot["render_started"] - snapshot["render_finished"],
        "Signer activity counters are inconsistent",
    )
    return cast(dict[str, Any], snapshot)


def assess_samples(first: Any, second: Any) -> dict[str, Any]:
    a = validate_snapshot(first)
    b = validate_snapshot(second)
    require(a["server_generation"] == b["server_generation"],
            "Signer process restarted or a different replica responded")
    require(b["render_started"] >= a["render_started"] and
            b["render_finished"] >= a["render_finished"],
            "Signer counters moved backwards")
    quiet = (
        a["active_render_calls"] == 0
        and b["active_render_calls"] == 0
        and a["render_started"] == b["render_started"]
        and a["render_finished"] == b["render_finished"]
    )
    return {
        "schema": 1,
        "single_observed_signer_idle": quiet,
        "server_generation": a["server_generation"],
        "sufficient_to_stop_ec2": False,
        "unverified": [
            "all_fargate_replicas", "new_render_after_sample",
            "api_write_fence", "celery_or_queue_work", "ecs_task_identity",
            "authenticated_ssm_evidence", "trusted_backup_and_restore",
        ],
    }


async def observe() -> dict[str, Any]:
    require(settings.environment == "dev",
            "Signer probe is approved only in synthetic Dev")
    address = settings.certificate_service_address
    require(bool(address) and address.endswith(":50051") and
            not address.startswith(("localhost:", "127.0.0.1:")),
            "Dedicated VPC signing engine address required")
    async with grpc.aio.insecure_channel(address) as channel:
        rpc = channel.unary_unary(
            _METHOD,
            request_serializer=empty_pb2.Empty.SerializeToString,
            response_deserializer=wrappers_pb2.StringValue.FromString,
        )

        async def sample() -> Any:
            message = await rpc(empty_pb2.Empty(), timeout=3.0)
            return json.loads(message.value)

        first = await sample()
        await asyncio.sleep(3)
        second = await sample()
    return assess_samples(first, second)


def main() -> int:
    try:
        result = asyncio.run(observe())
        print(json.dumps(result, sort_keys=True))
        return 0 if result["single_observed_signer_idle"] else 2
    except Exception:  # noqa: BLE001 - unknown network/service state must block
        print("BLOCKED: signing-engine activity could not be verified",
              file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
