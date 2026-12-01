#!/usr/bin/env python3
"""Manual, ownership-fenced DynamoDB mutex for on-demand HMS Dev lifecycle.

No automatic expiry/steal. A stranded lock REQUIRES independent human review;
this module never grants EC2 Start/Stop or SSM command authority. It is not
a shutdown controller. Use from a protected controller, never from the app.

DynamoDB condition expressions serialize competing writers. The lock owner
MUST be rechecked before each future lifecycle mutation, and no mutation
is authorized by a lock alone.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import subprocess
import sys
import uuid
from typing import Any, Protocol

REGION = "ap-southeast-2"
TABLE = "hms-dev-on-demand-lifecycle"
NAME = "hms-dev-on-demand"
ACCOUNT = re.compile(r"^[0-9]{12}$")
OWNER = re.compile(r"^[0-9a-f]{32}$")
PROFILE = re.compile(r"^[A-Za-z0-9_.-]{1,80}$")


class LockError(ValueError):
    pass


def require(ok: bool, message: str) -> None:
    if not ok:
        raise LockError(message)


class Dynamo(Protocol):
    def call(self, *args: str) -> dict[str, Any]: ...


class AwsCli:
    def __init__(self, profile: str) -> None:
        require(bool(PROFILE.fullmatch(profile)), "Invalid AWS CLI profile")
        self.profile = profile

    def call(self, *args: str) -> dict[str, Any]:
        # No shell, fixed region, timeout and suppressed provider errors.
        try:
            result = subprocess.run(
                ["aws", "--profile", self.profile, "--region", REGION,
                 *args, "--output", "json"],
                check=True, capture_output=True, text=True, timeout=45,
            )
            value = json.loads(result.stdout or "{}")
            require(isinstance(value, dict), "Unexpected AWS response")
            return value
        except (OSError, subprocess.CalledProcessError, subprocess.TimeoutExpired,
                json.JSONDecodeError) as exc:
            raise LockError("AWS lifecycle-lock request failed") from exc


class LifecycleMutex:
    def __init__(self, client: Dynamo, expected_account: str) -> None:
        require(bool(ACCOUNT.fullmatch(expected_account)), "Invalid AWS account")
        self.client = client
        self.account = expected_account

    def verify_account(self) -> None:
        identity = self.client.call("sts", "get-caller-identity")
        require(identity.get("Account") == self.account,
                "AWS account does not match approved account")

    @staticmethod
    def _key() -> str:
        return json.dumps({"LockName": {"S": NAME}}, separators=(",", ":"))

    def acquire(self, owner: str, when: dt.datetime | None = None) -> None:
        require(bool(OWNER.fullmatch(owner)), "Invalid lifecycle owner token")
        self.verify_account()
        when = when or dt.datetime.now(dt.timezone.utc)
        require(when.tzinfo is not None, "UTC timestamp required")
        require(when.utcoffset() == dt.timedelta(0), "Timestamp must be UTC")
        item = {
            "LockName": {"S": NAME},
            "Owner": {"S": owner},
            "AcquiredAt": {"S": when.isoformat()},
        }
        self.client.call(
            "dynamodb", "put-item",
            "--table-name", TABLE,
            "--item", json.dumps(item, separators=(",", ":")),
            "--condition-expression", "attribute_not_exists(LockName)",
        )

    def current_owner(self) -> str | None:
        self.verify_account()
        reply = self.client.call(
            "dynamodb", "get-item", "--table-name", TABLE,
            "--key", self._key(), "--consistent-read",
        )
        item = reply.get("Item")
        if item is None:
            return None
        require(isinstance(item, dict), "Invalid lock item")
        owner = item.get("Owner")
        require(isinstance(owner, dict) and isinstance(owner.get("S"), str)
                and bool(OWNER.fullmatch(owner["S"])),
                "Lock record is invalid")
        return owner["S"]

    def assert_owned(self, owner: str) -> None:
        require(bool(OWNER.fullmatch(owner)), "Invalid owner token")
        require(self.current_owner() == owner, "Lifecycle lock not owned")

    def release(self, owner: str) -> None:
        require(bool(OWNER.fullmatch(owner)), "Invalid owner token")
        self.assert_owned(owner)
        self.client.call(
            "dynamodb", "delete-item", "--table-name", TABLE,
            "--key", self._key(),
            "--condition-expression", "#owner = :owner",
            "--expression-attribute-names", json.dumps({"#owner": "Owner"}),
            "--expression-attribute-values",
            json.dumps({":owner": {"S": owner}}),
        )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--acquire", action="store_true")
    mode.add_argument("--check", action="store_true")
    mode.add_argument("--release", action="store_true")
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--confirm-protected-environment", action="store_true")
    parser.add_argument("--expected-account", required=True)
    parser.add_argument("--profile", default="hf-dev")
    parser.add_argument("--owner", help="Unique 32-hex token returned by acquire")
    args = parser.parse_args()

    if (args.acquire or args.release) and not (
        args.execute and args.confirm_protected_environment
    ):
        print("BLOCKED: protected manual confirmation required", file=sys.stderr)
        return 2
    try:
        lock = LifecycleMutex(AwsCli(args.profile), args.expected_account)
        if args.acquire:
            owner = uuid.uuid4().hex
            lock.acquire(owner)
            print("Lock acquired. Owner token (protect from untrusted callers): " + owner)
        elif args.release:
            require(isinstance(args.owner, str), "--owner required to release")
            lock.release(args.owner)
            print("Lifecycle lock released by verified owner.")
        else:
            require(isinstance(args.owner, str), "--owner required to check")
            lock.assert_owned(args.owner)
            print("Lifecycle lock is held by the requested owner.")
    except (LockError, ValueError, TypeError):
        print("BLOCKED: lifecycle lock operation failed; no AWS host was changed",
              file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
