#!/usr/bin/env python3
"""Read-only verified S3 backup download. Does NOT authorize EC2 shutdown.

Requires trusted read-only AWS credentials, S3 GetObjectVersion/HeadObject,
GetBucketVersioning/GetBucketLocation and STS. The verified checksum must be
combined with independently collected live workload evidence and a restore drill.
"""
import argparse
import hashlib
import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

REGION = "ap-southeast-2"
KEY_PREFIX = "hms/dev-on-demand/backups/"
SHA = re.compile(r"^[0-9a-f]{64}$")
ACCOUNT = re.compile(r"^[0-9]{12}$")
BUCKET = re.compile(r"^[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]$")
MAX_DEV_DUMP = 1024 * 1024 * 1024  # no unbounded downloads on CI/host


class BackupVerificationError(ValueError):
    pass


def require(condition: bool, message: str) -> None:
    if not condition:
        raise BackupVerificationError(message)


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


class AwsReadOnly:
    """S3/ST​S read-only wrapper. Never echoes subprocess stderr or backup bytes."""

    def __init__(self, profile: str) -> None:
        require(bool(re.fullmatch(r"[A-Za-z0-9_.-]{1,80}", profile)),
                "Invalid AWS profile")
        self.profile = profile

    def _run(self, *arguments: str) -> str:
        try:
            result = subprocess.run(
                ["aws", "--profile", self.profile, "--region", REGION,
                 *arguments, "--output", "json"],
                text=True, capture_output=True, timeout=120, check=True,
            )
            return result.stdout
        except (OSError, subprocess.TimeoutExpired, subprocess.CalledProcessError) as exc:
            raise BackupVerificationError("Trusted AWS read-only query failed") from exc

    def json(self, *arguments: str) -> dict[str, Any]:
        try:
            answer = json.loads(self._run(*arguments))
        except (TypeError, json.JSONDecodeError) as exc:
            raise BackupVerificationError("Invalid AWS response") from exc
        require(isinstance(answer, dict), "AWS object response is not a mapping")
        return answer

    def download(self, bucket: str, key: str, version: str,
                 owner: str, path: Path) -> None:
        self._run("s3api", "get-object", "--bucket", bucket, "--key", key,
                  "--version-id", version, "--expected-bucket-owner", owner,
                  str(path))


def verify(aws: Any, *, account: str, bucket: str, key: str,
           version: str, expected_sha: str) -> dict[str, Any]:
    require(bool(ACCOUNT.fullmatch(account)), "Invalid expected account")
    require(bool(BUCKET.fullmatch(bucket)) and ".." not in bucket,
            "Invalid bucket name")
    require(key.startswith(KEY_PREFIX) and ".." not in key and "//" not in key,
            "Backup outside approved prefix")
    require(version not in ("", "null") and len(version) <= 256,
            "Unversioned or invalid S3 backup ID")
    require(bool(SHA.fullmatch(expected_sha)), "Invalid expected digest")

    identity = aws.json("sts", "get-caller-identity")
    require(identity.get("Account") == account, "Connected AWS account mismatch")

    location = aws.json("s3api", "get-bucket-location",
                        "--bucket", bucket, "--expected-bucket-owner", account)
    require(location.get("LocationConstraint") == REGION,
            "Backup bucket is outside approved region")

    state = aws.json("s3api", "get-bucket-versioning",
                     "--bucket", bucket, "--expected-bucket-owner", account)
    require(state.get("Status") == "Enabled", "S3 versioning is not active")

    head = aws.json(
        "s3api", "head-object", "--bucket", bucket, "--key", key,
        "--version-id", version, "--expected-bucket-owner", account,
    )
    size = head.get("ContentLength")
    require(type(size) is int and 1024 <= size <= MAX_DEV_DUMP,
            "Backup size is invalid or exceeds synthetic-Dev limit")
    require(head.get("VersionId") == version, "S3 object version mismatch")
    require(head.get("ServerSideEncryption") in ("AES256", "aws:kms"),
            "Backup is not encrypted")
    metadata = head.get("Metadata")
    require(isinstance(metadata, dict) and metadata.get("sha256") == expected_sha,
            "S3 object checksum metadata mismatch")

    with tempfile.TemporaryDirectory(prefix="hms-dev-backup-verify-") as directory:
        dest = Path(directory) / "postgres.dump"
        aws.download(bucket, key, version, account, dest)
        require(dest.is_file() and dest.stat().st_size == size,
                "Retrieved backup size mismatch")
        require(sha256_file(dest) == expected_sha,
                "Remote exact-version readback SHA256 mismatch")
    return {
        "account_id": account, "region": REGION, "s3_bucket": bucket,
        "s3_key": key, "version_id": version, "bytes": size,
        "sha256": expected_sha, "s3_head_metadata_sha256": expected_sha,
        "s3_get_checksum_verified": True,
        "s3_encryption": head["ServerSideEncryption"],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", default="hf-dev")
    parser.add_argument("--expected-account", required=True)
    parser.add_argument("--bucket", required=True)
    parser.add_argument("--key", required=True)
    parser.add_argument("--version-id", required=True)
    parser.add_argument("--sha256", required=True)
    args = parser.parse_args()
    try:
        verify(AwsReadOnly(args.profile), account=args.expected_account,
               bucket=args.bucket, key=args.key,
               version=args.version_id, expected_sha=args.sha256)
    except (BackupVerificationError, OSError, TypeError):
        print("BLOCKED: S3 backup verification failed", file=sys.stderr)
        return 1
    print("PASS: exact S3 version independently rehashed. "
          "Restore drill, task drain and trusted stop authorization still required.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
