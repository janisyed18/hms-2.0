"""Observed HMS workload counts, for the on-demand Dev PRE-DRAIN phase only.

This tool makes read-only PostgreSQL and Redis data queries and Celery
inspection broadcasts. It does NOT block writes, drain queues, attest to
certificate engine state, or authorize a stopped host. Unknown/unreachable
providers fail closed; no sensitive rows or credentials are printed.

Run in a separate short-lived backend container while the worker is running.
"""
from __future__ import annotations

import asyncio
import json
import sys
from collections.abc import Mapping
from typing import Any

import redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from hms_backend.app.core.config import settings

# These are the actual HMS durable work tables, not inferred from container
# status. Every field remains a read-only SQL aggregate.
DB_COUNTS: dict[str, str] = {
    "notification_outbox_unprocessed": (
        "SELECT count(*) FROM notification_outbox WHERE processed_at IS NULL"
    ),
    "notifications_pending_or_sending": (
        "SELECT count(*) FROM notifications "
        "WHERE status IN ('PENDING', 'SENDING')"
    ),
    "password_reset_delivery_pending_or_sending": (
        "SELECT count(*) FROM password_reset_deliveries "
        "WHERE status IN ('PENDING', 'SENDING')"
    ),
    "certificate_batch_pending_or_running": (
        "SELECT count(*) FROM certificate_batch_jobs "
        "WHERE status IN ('PENDING', 'RUNNING')"
    ),
}

# Celery's default Redis transport priority steps are 0,3,6,9. The 0 step
# uses the plain "celery" key; priority queue keys use \x06\x16 separators.
# Any change to task_queues/routes/priority_steps needs a probe revision.
QUEUE_KEYS = ("celery", "celery\x06\x16\x03",
              "celery\x06\x16\x06", "celery\x06\x16\x09")
WORKER_STATES = ("active", "reserved", "scheduled")


class WorkloadProbeError(ValueError):
    """No business-state mutations have been made; observation is incomplete."""


def require(value: bool, reason: str) -> None:
    if not value:
        raise WorkloadProbeError(reason)


def valid_count(value: Any, name: str) -> int:
    require(type(value) is int and value >= 0,
            "Invalid or unknown work count for " + name)
    return int(value)


async def database_counts(engine: AsyncEngine) -> dict[str, int]:
    """Query actual HMS tables. Missing table/DB, timeout or permissions fail."""
    results: dict[str, int] = {}
    async with engine.connect() as connection:
        for key, statement in DB_COUNTS.items():
            value = (await connection.execute(text(statement))).scalar_one()
            results[key] = valid_count(value, key)
    return results


def broker_counts(client: Any) -> dict[str, int]:
    """Read Redis broker LIST lengths plus Kombu's in-flight unacked keys."""
    require(client.ping() is True, "Redis broker unavailable")
    result: dict[str, int] = {}
    for key in QUEUE_KEYS:
        result["redis_queue_" + key.encode("utf-8").hex()] = valid_count(
            client.llen(key), "Redis pending queue"
        )
    result["redis_unacked_hash"] = valid_count(
        client.hlen("unacked"), "Redis unacked hash"
    )
    result["redis_unacked_index"] = valid_count(
        client.zcard("unacked_index"), "Redis unacked index"
    )
    return result


def worker_counts(inspector: Any) -> dict[str, int]:
    """Demand one responding worker, stable identity and complete zero lists.

    Celery control inspection broadcasts are observational but do write
    transient control messages to the broker. They never mutate HMS jobs.
    """
    responses: dict[str, Mapping[str, Any]] = {}
    for kind in ("ping", *WORKER_STATES, "active_queues"):
        payload = getattr(inspector, kind)()
        require(isinstance(payload, dict) and len(payload) == 1,
                "Expected exactly one responding Celery worker for " + kind)
        name, detail = next(iter(payload.items()))
        require(isinstance(name, str) and bool(name),
                "Invalid Celery worker identity")
        require(isinstance(detail, (dict, list)),
                "Malformed Celery inspection response")
        responses[kind] = payload
    worker = next(iter(responses["ping"]))
    for response in responses.values():
        require(set(response) == {worker},
                "Celery worker identities changed during inspection")
    require(responses["ping"][worker] == {"ok": "pong"},
            "Celery worker did not confirm ping")

    queues = responses["active_queues"][worker]
    require(isinstance(queues, list) and len(queues) == 1,
            "Unrecognized Celery consumer queues")
    require(isinstance(queues[0], dict) and queues[0].get("name") == "celery",
            "Worker consumes an unexpected queue")
    work: dict[str, int] = {}
    for kind in WORKER_STATES:
        entries = responses[kind][worker]
        require(isinstance(entries, list), "Incomplete Celery task inspection")
        work["celery_" + kind] = len(entries)
    return work


def validate_configuration() -> None:
    """Avoid false zero when a real deployment config uses a different broker."""
    require(settings.environment == "dev", "Probe restricted to synthetic Dev")
    require(not settings.celery_task_always_eager,
            "Eager Celery tasks cannot be inspected")
    require(settings.effective_broker_url == settings.redis_url and
            settings.redis_url.startswith("redis://:"),
            "Broker must be the authenticated dedicated Redis URL")
    # The current HMS Celery application declares no routes or alternate queues.
    from hms_backend.app.core.celery_app import celery_app

    conf = celery_app.conf
    require(conf.task_default_queue == "celery" and
            not conf.task_routes and
            not conf.task_queues,
            "Non-default Celery topology requires a reviewed probe")
    require(settings.notification_channel_mode == "console",
            "This safety probe is approved for synthetic console-only Dev")


def evaluate_observation(
    database: dict[str, int], broker: dict[str, int],
    workers: dict[str, int],
) -> dict[str, Any]:
    counts = {**database, **broker, **workers}
    required = set(DB_COUNTS) | {
        "redis_queue_" + key.encode("utf-8").hex() for key in QUEUE_KEYS
    } | {"redis_unacked_hash", "redis_unacked_index"} | {
        "celery_" + name for name in WORKER_STATES
    }
    require(set(counts) == required, "Work observation is incomplete/ambiguous")
    for name, value in counts.items():
        valid_count(value, name)
    clear = all(value == 0 for value in counts.values())
    return {
        "schema": 1,
        "counts": counts,
        "no_observed_work": clear,
        "unverified": [
            "write_fence", "inflight_api_requests", "signer_engine_active_calls",
            "worker_replies_not_global_proof", "other_redis_queues",
            "migration_lock", "off_host_backup", "restore_drill",
            "distributed_lock", "host_identity",
        ],
        "sufficient_to_stop_ec2": False,
    }


async def collect() -> dict[str, Any]:
    validate_configuration()
    engine = create_async_engine(
        settings.database_url,
        connect_args={"timeout": 5},
        pool_pre_ping=True,
    )
    try:
        db = await asyncio.wait_for(database_counts(engine), timeout=20)
    finally:
        await engine.dispose()

    client = redis.Redis.from_url(
        settings.redis_url, socket_connect_timeout=3, socket_timeout=3,
        decode_responses=True, retry_on_timeout=False,
    )
    try:
        broker = broker_counts(client)
    finally:
        client.close()

    from hms_backend.app.core.celery_app import celery_app

    inspection = celery_app.control.inspect(timeout=3.0)
    require(inspection is not None, "Celery inspection unavailable")
    return evaluate_observation(db, broker, worker_counts(inspection))


def main() -> int:
    try:
        observation = asyncio.run(collect())
        print(json.dumps(observation, sort_keys=True))
        return 0 if observation["no_observed_work"] else 2
    except Exception:  # noqa: BLE001 - any unknown provider state must block shutdown
        print("BLOCKED: one or more HMS workload sources could not be verified",
              file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
