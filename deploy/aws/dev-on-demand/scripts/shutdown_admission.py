#!/usr/bin/env python3
"""Read-only, fail-closed shutdown EVIDENCE validator; never authorizes AWS stop.

A supplied JSON report is not authenticated. A future trusted controller must
collect live SSM + S3 observations, hold an exclusive lock, verify provenance
and freshness, and only then obtain separate reviewed StopInstances authority.
"""
import argparse
import datetime as dt
import json
import re
import sys
from pathlib import Path
from typing import Any

REGION = "ap-southeast-2"
INSTANCE_RE = re.compile(r"^i-[0-9a-f]{8,17}$")
ACCOUNT_RE = re.compile(r"^[0-9]{12}$")
DIGEST_RE = re.compile(r"^[a-f0-9]{64}$")
REQUIRED_TRUE = (
    "exclusive_lock_held", "external_writes_blocked", "api_stopped",
    "worker_stopped", "beat_stopped", "database_writes_frozen",
    "redis_aof_fsynced", "signing_engine_idle",
)
REQUIRED_ZERO = (
    "active_migrations", "inflight_api_requests", "active_signing_jobs",
    "celery_active", "celery_reserved", "celery_scheduled",
    "broker_pending", "notification_outbox_pending",
)


class AdmissionError(ValueError):
    pass


def check(ok: bool, message: str) -> None:
    if not ok:
        raise AdmissionError(message)


def utc(raw: Any) -> dt.datetime:
    check(isinstance(raw, str), "Missing timestamp")
    try:
        value = dt.datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError as exc:
        raise AdmissionError("Invalid timestamp") from exc
    check(value.tzinfo is not None and value.utcoffset() == dt.timedelta(0),
          "Timestamp must be UTC")
    return value.astimezone(dt.timezone.utc)


def validate(report: dict[str, Any], *, instance_id: str, account_id: str,
             now: dt.datetime | None = None) -> None:
    """Validate an evidence contract, NOT the authenticity of the evidence."""
    check(isinstance(report, dict) and report.get("schema") == 1, "Invalid schema")
    check(bool(INSTANCE_RE.fullmatch(instance_id)), "Invalid instance ID")
    check(bool(ACCOUNT_RE.fullmatch(account_id)), "Invalid AWS account")
    check(report.get("instance_id") == instance_id, "Unexpected instance")
    check(report.get("account_id") == account_id, "Unexpected account")
    check(report.get("region") == REGION, "Unexpected region")

    now = now or dt.datetime.now(dt.timezone.utc)
    check(now.tzinfo is not None, "Clock must have a timezone")
    now = now.astimezone(dt.timezone.utc)
    observed = utc(report.get("observed_at"))
    check(-dt.timedelta(seconds=30) <= now - observed <= dt.timedelta(minutes=5),
          "Evidence is stale or in the future")

    q = report.get("quiescence")
    check(isinstance(q, dict), "No quiescence evidence")
    for name in REQUIRED_TRUE:
        check(q.get(name) is True, "Incomplete drain barrier: " + name)
    for name in REQUIRED_ZERO:
        count = q.get(name)
        check(type(count) is int and count == 0, "Work not drained: " + name)
    drained = utc(q.get("drained_at"))
    check(drained <= observed and now - drained <= dt.timedelta(minutes=20),
          "Drain evidence is stale")

    b = report.get("backup")
    check(isinstance(b, dict), "No backup evidence")
    check(b.get("account_id") == account_id and b.get("region") == REGION,
          "Off-host backup owner/region mismatch")
    key = b.get("s3_key")
    check(isinstance(key, str) and
          key.startswith("hms/dev-on-demand/backups/") and ".." not in key,
          "Backup key not in approved location")
    check(isinstance(b.get("s3_bucket"), str) and bool(b["s3_bucket"]),
          "Missing off-host backup bucket")
    check(isinstance(b.get("version_id"), str) and
          b["version_id"] not in ("", "null"), "Backup is not S3-versioned")
    check(type(b.get("bytes")) is int and b["bytes"] >= 1024,
          "Backup object size invalid")
    digest = b.get("sha256")
    check(isinstance(digest, str) and bool(DIGEST_RE.fullmatch(digest)),
          "Backup SHA256 missing")
    check(b.get("s3_head_metadata_sha256") == digest and
          b.get("s3_get_checksum_verified") is True,
          "Remote backup checksum not independently confirmed")
    check(b.get("s3_encryption") in ("AES256", "aws:kms") and
          b.get("pg_restore_list_passed") is True,
          "Backup encryption or PostgreSQL format unverified")
    dump_at = utc(b.get("dump_completed_at"))
    verified_at = utc(b.get("s3_verified_at"))
    check(drained <= dump_at <= verified_at <= observed and
          now - verified_at <= dt.timedelta(minutes=20),
          "Backup is stale or predates quiescence")
    check(b.get("restore_drill_passed") is True and
          isinstance(b.get("restore_drill_ref"), str) and
          len(b["restore_drill_ref"].strip()) >= 8,
          "Independently tested restore required")
    drill = utc(b.get("restore_drill_at"))
    check(dt.timedelta(0) <= now - drill <= dt.timedelta(days=30),
          "Restore drill expired")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--evidence", type=Path, required=True)
    parser.add_argument("--instance-id", required=True)
    parser.add_argument("--expected-account", required=True)
    args = parser.parse_args()
    try:
        report = json.loads(args.evidence.read_text(encoding="utf-8"))
        validate(report, instance_id=args.instance_id, account_id=args.expected_account)
    except (OSError, ValueError, TypeError):
        print("BLOCKED: incomplete or invalid shutdown evidence", file=sys.stderr)
        return 1
    print("Evidence contract consistent only; NOT AWS stop authorization.")
    # Never grant a success status to an untrusted evidence file.
    return 3


if __name__ == "__main__":
    raise SystemExit(main())
