"""Probe genuine HMS durable work counters without AWS/Docker state changes."""
from __future__ import annotations

from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import create_async_engine

from hms_backend.app.tooling.on_demand_workload_probe import (
    DB_COUNTS,
    QUEUE_KEYS,
    WorkloadProbeError,
    broker_counts,
    database_counts,
    evaluate_observation,
    worker_counts,
)


class FakeRedis:
    def __init__(self, *, unacked: int = 0, queue: int = 0) -> None:
        self.unacked = unacked
        self.queue = queue

    def ping(self) -> bool:
        return True

    def llen(self, name: str) -> int:
        return self.queue if name == "celery" else 0

    def hlen(self, name: str) -> int:
        assert name == "unacked"
        return self.unacked

    def zcard(self, name: str) -> int:
        assert name == "unacked_index"
        return self.unacked


class FakeInspect:
    def __init__(self, *, active: int = 0, missing: bool = False) -> None:
        self.tasks = [{"id": "synthetic"}] * active
        self.missing = missing

    def ping(self) -> dict[str, Any] | None:
        return None if self.missing else {"celery@hms": {"ok": "pong"}}

    def active(self) -> dict[str, list[Any]]:
        return {"celery@hms": self.tasks}

    def reserved(self) -> dict[str, list[Any]]:
        return {"celery@hms": []}

    def scheduled(self) -> dict[str, list[Any]]:
        return {"celery@hms": []}

    def active_queues(self) -> dict[str, list[dict[str, str]]]:
        return {"celery@hms": [{"name": "celery"}]}


@pytest.mark.asyncio
async def test_real_database_counts_detect_pending_work() -> None:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    try:
        async with engine.begin() as connection:
            await connection.execute(text(
                "CREATE TABLE notification_outbox (processed_at TEXT)"
            ))
            await connection.execute(text(
                "CREATE TABLE notifications (status TEXT)"
            ))
            await connection.execute(text(
                "CREATE TABLE password_reset_deliveries (status TEXT)"
            ))
            await connection.execute(text(
                "CREATE TABLE certificate_batch_jobs (status TEXT)"
            ))
            await connection.execute(text(
                "INSERT INTO notification_outbox VALUES (NULL)"
            ))
            await connection.execute(text(
                "INSERT INTO notifications VALUES ('PENDING'), ('SENT')"
            ))
            await connection.execute(text(
                "INSERT INTO password_reset_deliveries VALUES ('SENDING')"
            ))
            await connection.execute(text(
                "INSERT INTO certificate_batch_jobs VALUES ('RUNNING')"
            ))
        result = await database_counts(engine)
        assert result == {
            "notification_outbox_unprocessed": 1,
            "notifications_pending_or_sending": 1,
            "password_reset_delivery_pending_or_sending": 1,
            "certificate_batch_pending_or_running": 1,
        }
        async with engine.begin() as connection:
            await connection.execute(text(
                "UPDATE notification_outbox SET processed_at = 'now'"
            ))
            await connection.execute(text(
                "UPDATE notifications SET status = 'SENT'"
            ))
            await connection.execute(text(
                "UPDATE password_reset_deliveries SET status = 'SENT'"
            ))
            await connection.execute(text(
                "UPDATE certificate_batch_jobs SET status = 'COMPLETED'"
            ))
        assert all(v == 0 for v in (await database_counts(engine)).values())
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_database_missing_table_never_reports_zero() -> None:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    try:
        with pytest.raises(OperationalError):
            await database_counts(engine)
    finally:
        await engine.dispose()


def test_broker_counts_check_unacked_and_priorities() -> None:
    observed = broker_counts(FakeRedis(queue=2, unacked=1))
    assert len(observed) == len(QUEUE_KEYS) + 2
    assert observed["redis_unacked_hash"] == 1
    assert observed["redis_unacked_index"] == 1
    assert observed["redis_queue_" + b"celery".hex()] == 2


def test_celery_worker_response_must_be_live_and_stable() -> None:
    assert worker_counts(FakeInspect()) == {
        "celery_active": 0, "celery_reserved": 0, "celery_scheduled": 0,
    }
    assert worker_counts(FakeInspect(active=1))["celery_active"] == 1
    with pytest.raises(WorkloadProbeError):
        worker_counts(FakeInspect(missing=True))


def test_worker_identity_change_refused() -> None:
    class ChangedWorker(FakeInspect):
        def reserved(self) -> dict[str, list[Any]]:
            return {"celery@other": []}
    with pytest.raises(WorkloadProbeError):
        worker_counts(ChangedWorker())


def test_unknown_queue_refused() -> None:
    class AlternateQueue(FakeInspect):
        def active_queues(self) -> dict[str, list[dict[str, str]]]:
            return {"celery@hms": [{"name": "customer-specific"}]}
    with pytest.raises(WorkloadProbeError):
        worker_counts(AlternateQueue())


def test_incomplete_counters_cannot_be_treated_as_idle() -> None:
    with pytest.raises(WorkloadProbeError):
        evaluate_observation({"notification_outbox_unprocessed": 0}, {}, {})


def test_zero_known_work_does_not_authorize_shutdown() -> None:
    db = {key: 0 for key in DB_COUNTS}
    broker = broker_counts(FakeRedis())
    workers = worker_counts(FakeInspect())
    result = evaluate_observation(db, broker, workers)
    assert result["no_observed_work"] is True
    assert result["sufficient_to_stop_ec2"] is False
    assert "signer_engine_active_calls" in result["unverified"]


def test_nonzero_durable_work_blocks_known_idle() -> None:
    db = {key: 0 for key in DB_COUNTS}
    db["certificate_batch_pending_or_running"] = 1
    result = evaluate_observation(
        db, broker_counts(FakeRedis()), worker_counts(FakeInspect()),
    )
    assert result["no_observed_work"] is False
    assert result["sufficient_to_stop_ec2"] is False
