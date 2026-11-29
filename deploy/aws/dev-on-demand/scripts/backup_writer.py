#!/usr/bin/env python3
"""Manually gated synthetic-Dev PostgreSQL backup writer; NO EC2 shutdown.

Creates a pg_dump custom-format archive on the mounted encrypted EBS, checks
pg_restore --list, uploads to an account-verified S3 bucket with versioning,
block-public-access and SSE-S3, then re-GETs the exact version and rehashes it.
A successful run is NOT live task-drain evidence or a PostgreSQL restore drill.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path
from typing import Any

import preflight
import verify_s3_backup

REGION = "ap-southeast-2"
KEY_PREFIX = "hms/dev-on-demand/backups/"
ACCOUNT = re.compile(r"^[0-9]{12}$")
MAX_DUMP_BYTES = verify_s3_backup.MAX_DEV_DUMP
COMPOSE = Path(__file__).resolve().parents[1] / "compose.yml"


class BackupError(ValueError):
    pass


def require(condition: bool, reason: str) -> None:
    if not condition:
        raise BackupError(reason)


def call_quiet(command: list[str], *, stdout: Any, stdin: Any = None, timeout: int) -> None:
    """Run argv without a shell, with stderr suppressed from user-visible logs."""
    try:
        subprocess.run(command, stdin=stdin, stdout=stdout, stderr=subprocess.PIPE,
                       check=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired, subprocess.CalledProcessError) as exc:
        raise BackupError("PostgreSQL archive operation failed") from exc


class ComposeDumper:
    def __init__(self, images_file: Path) -> None:
        self.cmd = ["docker", "compose", "--env-file", str(images_file),
                    "-f", str(COMPOSE), "exec", "-T", "postgres"]

    def dump(self, destination: Path) -> None:
        # pg_dump uses a consistent MVCC snapshot, but does NOT block new writes.
        # Do not treat this as a shutdown quiescence attestation.
        with destination.open("xb") as handle:
            call_quiet(self.cmd + [
                "pg_dump", "--no-password", "-U", "hms", "-d", "hms",
                "--format=custom", "--no-owner", "--no-acl",
            ], stdout=handle, timeout=900)

    def list_archive(self, path: Path) -> None:
        with path.open("rb") as handle:
            call_quiet(self.cmd + ["pg_restore", "--list"],
                       stdin=handle, stdout=subprocess.DEVNULL, timeout=180)


class BackupAws(verify_s3_backup.AwsReadOnly):
    """Write-only addition to the earlier read-only S3 verification adapter."""

    def put(self, bucket: str, key: str, account: str,
            path: Path, digest: str) -> dict[str, Any]:
        # If-None-Match avoids overwriting an existing key, including due to
        # a retry; never delete an object after a failed post-upload verify.
        return self.json(
            "s3api", "put-object", "--bucket", bucket, "--key", key,
            "--body", str(path), "--metadata", "sha256=" + digest,
            "--server-side-encryption", "AES256",
            "--if-none-match", "*", "--expected-bucket-owner", account,
        )


def check_destination(aws: Any, account: str, bucket: str) -> None:
    require(bool(ACCOUNT.fullmatch(account)), "Invalid expected AWS account")
    require(bool(verify_s3_backup.BUCKET.fullmatch(bucket)) and ".." not in bucket,
            "Invalid S3 backup bucket")
    identity = aws.json("sts", "get-caller-identity")
    require(identity.get("Account") == account, "Wrong AWS account")
    region = aws.json("s3api", "get-bucket-location", "--bucket", bucket,
                      "--expected-bucket-owner", account)
    require(region.get("LocationConstraint") == REGION, "Wrong backup region")
    v = aws.json("s3api", "get-bucket-versioning", "--bucket", bucket,
                 "--expected-bucket-owner", account)
    require(v.get("Status") == "Enabled", "S3 versioning not enabled")
    access = aws.json("s3api", "get-public-access-block", "--bucket", bucket,
                      "--expected-bucket-owner", account)
    config = access.get("PublicAccessBlockConfiguration")
    require(isinstance(config, dict) and all(config.get(k) is True for k in (
        "BlockPublicAcls", "IgnorePublicAcls", "BlockPublicPolicy",
        "RestrictPublicBuckets",
    )), "Backup bucket must block public access")


def write_verified_backup(
    aws: Any, dumper: Any, *, account: str, bucket: str, data_dir: Path,
    now: dt.datetime | None = None, nonce: str | None = None,
) -> dict[str, Any]:
    """Perform one backup; callable with fake AWS + dumper in tests.

    Call only after the CLI has enforced explicit operator opt-in and verified
    synthetic-only host preflight. Never use the output to authorize shutdown.
    """
    check_destination(aws, account, bucket)
    require(data_dir.is_dir() and data_dir.is_absolute(), "Missing data directory")
    now = now or dt.datetime.now(dt.timezone.utc)
    require(now.tzinfo is not None, "Timezone-aware time required")
    now = now.astimezone(dt.timezone.utc)
    nonce = nonce or uuid.uuid4().hex
    require(bool(re.fullmatch(r"[a-f0-9]{32}", nonce)), "Invalid backup nonce")
    key = KEY_PREFIX + now.strftime("%Y/%m/%d/%Y%m%dT%H%M%SZ-") + nonce + ".dump"

    with tempfile.TemporaryDirectory(prefix=".hms-pg-backup-", dir=data_dir) as staging:
        archive = Path(staging) / "postgres.dump"
        dumper.dump(archive)
        require(archive.is_file() and not archive.is_symlink(), "Backup file missing")
        size = archive.stat().st_size
        require(1024 <= size <= MAX_DUMP_BYTES, "Backup archive outside Dev size bounds")
        dumper.list_archive(archive)
        digest = verify_s3_backup.sha256_file(archive)
        response = aws.put(bucket, key, account, archive, digest)
        version = response.get("VersionId")
        require(isinstance(version, str) and version not in ("", "null"),
                "S3 did not return a non-null object version ID")
        result = verify_s3_backup.verify(
            aws, account=account, bucket=bucket, key=key,
            version=version, expected_sha=digest,
        )
        require(result["bytes"] == size, "Remote backup size mismatch")

    # pg_restore --list validates the archive structure, not data restoration.
    # Do not manufacture a restore_drill_passed value.
    return {
        "account_id": account, "region": REGION, "bucket": bucket,
        "key": key, "version_id": version, "sha256": digest,
        "bytes": size, "archive_list_passed": True,
        "exact_s3_version_readback_passed": True,
        "restored_to_isolated_db": False,
        "sufficient_to_stop_ec2": False,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--execute", action="store_true",
                        help="Required to perform any AWS writes")
    parser.add_argument("--confirm-synthetic-only", action="store_true",
                        help="Confirm the data contains no real customer records")
    parser.add_argument("--profile", default="hf-dev")
    parser.add_argument("--expected-account", required=True)
    parser.add_argument("--bucket", required=True)
    parser.add_argument("--config-dir", type=Path, default=Path("/etc/hms-on-demand"))
    parser.add_argument("--data-dir", type=Path, default=Path("/srv/hms-data"))
    args = parser.parse_args()

    if not (args.execute and args.confirm_synthetic_only):
        print("BLOCKED: explicit --execute and --confirm-synthetic-only required",
              file=sys.stderr)
        return 2
    try:
        images = args.config_dir / "images.env"
        app = args.config_dir / "app.env"
        preflight.run(images, app, args.config_dir, args.data_dir)
        require(args.data_dir.is_mount(), "Dedicated encrypted EBS mount missing")
        result = write_verified_backup(
            BackupAws(args.profile), ComposeDumper(images), account=args.expected_account,
            bucket=args.bucket, data_dir=args.data_dir,
        )
    except (preflight.PreflightError, verify_s3_backup.BackupVerificationError,
            BackupError, OSError, TypeError, ValueError):
        print("BLOCKED: backup creation or remote verification failed. "
              "No shutdown is authorized.", file=sys.stderr)
        return 1
    # Output is only for the approved operator, not a public CI artifact.
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
