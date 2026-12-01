#!/usr/bin/env python3
"""Read-only Cost Explorer HMS-tag attribution, not a full HMS-only bill.

Project=BAT HMS 2.0 is the existing Dev Terraform default tag.
Only use explicit reviewed account/profile and one bounded billing interval.
CE is a global billing service (us-east-1 API endpoint); resource inventory
remains fixed to ap-southeast-2. Never tag/activate/modify AWS resources here.
Cost Explorer queries may incur provider API charges.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import subprocess
import sys
from decimal import Decimal, InvalidOperation
from typing import Any, Protocol

ACCOUNT = re.compile(r"^[0-9]{12}$")
PROFILE = re.compile(r"^[A-Za-z0-9_.-]{1,80}$")
PROJECT = "BAT HMS 2.0"
TAG_KEY = "Project"
MAX_DAYS = 35


class CostAuditError(ValueError):
    pass


def require(ok: bool, message: str) -> None:
    if not ok:
        raise CostAuditError(message)


class Aws(Protocol):
    def call(self, *args: str) -> dict[str, Any]: ...


class AwsCli:
    def __init__(self, profile: str) -> None:
        require(bool(PROFILE.fullmatch(profile)), "Invalid CLI profile")
        self.profile = profile

    def call(self, *args: str) -> dict[str, Any]:
        require(args[:2] in (
            ("sts", "get-caller-identity"),
            ("ce", "get-tags"),
            ("ce", "get-cost-and-usage"),
        ), "Only read-only STS and Cost Explorer queries are permitted")
        region = "ap-southeast-2" if args[0] == "sts" else "us-east-1"
        command = [
            "aws", "--profile", self.profile, "--region", region,
            "--no-cli-pager", *args, "--output", "json",
        ]
        try:
            result = subprocess.run(
                command, capture_output=True, check=True, text=True,
                timeout=45,
            )
            value = json.loads(result.stdout)
        except (OSError, subprocess.TimeoutExpired, subprocess.CalledProcessError,
                json.JSONDecodeError) as exc:
            raise CostAuditError("AWS billing read failed") from exc
        require(isinstance(value, dict), "Malformed AWS billing response")
        return value


def period(start: str, end: str) -> dict[str, str]:
    try:
        a, b = dt.date.fromisoformat(start), dt.date.fromisoformat(end)
    except ValueError as exc:
        raise CostAuditError("Invalid ISO billing dates") from exc
    require(start == a.isoformat() and end == b.isoformat(),
            "Use YYYY-MM-DD billing dates")
    require(1 <= (b - a).days <= MAX_DAYS,
            "Billing period must be 1-35 days, end exclusive")
    require(b <= dt.datetime.now(dt.timezone.utc).date() + dt.timedelta(days=1),
            "Future billing period is not observable")
    return {"Start": start, "End": end}


def usd(value: Any) -> Decimal:
    require(isinstance(value, dict) and value.get("Unit") == "USD",
            "Unexpected currency")
    amount = value.get("Amount")
    require(isinstance(amount, str), "Invalid USD amount")
    try:
        number = Decimal(amount)
    except InvalidOperation as exc:
        raise CostAuditError("Invalid decimal billing amount") from exc
    require(number.is_finite() and abs(number) < Decimal("1000000000"),
            "Unbounded billing amount")
    return number


def audit(aws: Aws, expected_account: str, start: str, end: str) -> dict[str, Any]:
    require(bool(ACCOUNT.fullmatch(expected_account)),
            "Expected account must be reviewed")
    dates = period(start, end)
    identity = aws.call("sts", "get-caller-identity")
    require(identity.get("Account") == expected_account,
            "Billing account does not match approved account")
    dates_json = json.dumps(dates, separators=(",", ":"))
    tags = aws.call(
        "ce", "get-tags",
        "--time-period", dates_json, "--tag-key", TAG_KEY,
    )
    require("NextPageToken" not in tags and isinstance(tags.get("Tags"), list),
            "Cost Explorer tag values incomplete")
    require(PROJECT in tags["Tags"],
            "Cost Explorer does not expose the expected HMS project tag")

    result = aws.call(
        "ce", "get-cost-and-usage",
        "--time-period", dates_json,
        "--granularity", "MONTHLY",
        "--metrics", "UnblendedCost",
        "--group-by", json.dumps([
            {"Type": "TAG", "Key": TAG_KEY},
            {"Type": "DIMENSION", "Key": "SERVICE"},
        ], separators=(",", ":")),
    )
    require("NextPageToken" not in result,
            "Cost Explorer results require pagination; refuse partial costs")
    periods = result.get("ResultsByTime")
    require(isinstance(periods, list) and 1 <= len(periods) <= 2,
            "Missing or ambiguous Cost Explorer periods")
    tagged_by_service: dict[str, Decimal] = {}
    tagged, account, untagged = Decimal(0), Decimal(0), Decimal(0)
    estimates = False
    groups_seen = 0
    for entry in periods:
        require(isinstance(entry, dict)
                and isinstance(entry.get("Estimated"), bool),
                "Invalid billing estimate status")
        estimates = estimates or entry["Estimated"]
        require(isinstance(entry.get("Groups"), list),
                "Missing Cost Explorer groups")
        require(not entry.get("Total"), "Unexpected ungrouped billing totals")
        for group in entry["Groups"]:
            require(isinstance(group, dict), "Malformed cost group")
            keys = group.get("Keys")
            require(isinstance(keys, list) and len(keys) == 2
                    and all(isinstance(k, str) for k in keys),
                    "Unknown tag/service grouping")
            tag, service = keys
            require(tag.startswith(TAG_KEY + "$") and bool(service)
                    and len(service) <= 200,
                    "Invalid Project tag or AWS service")
            metrics = group.get("Metrics")
            require(isinstance(metrics, dict) and
                    isinstance(metrics.get("UnblendedCost"), dict),
                    "Missing unblended cost")
            amount = usd(metrics["UnblendedCost"])
            account += amount
            groups_seen += 1
            if tag == TAG_KEY + "$" + PROJECT:
                tagged += amount
                tagged_by_service[service] = (
                    tagged_by_service.get(service, Decimal(0)) + amount
                )
            elif tag == TAG_KEY + "$":
                untagged += amount
    require(groups_seen > 0, "Cost Explorer did not return any service totals")
    return {
        "schema": 1,
        "account_id": expected_account,
        "billing_period": dates,
        "currency": "USD",
        "metric": "UnblendedCost",
        "cost_explorer_estimated": estimates,
        "hms_tagged_observed_usd": str(tagged),
        "account_wide_observed_usd": str(account),
        "untagged_observed_usd": str(untagged),
        "hms_tagged_by_service_usd": {
            key: str(value) for key, value in sorted(tagged_by_service.items())
        },
        "cost_allocation_tag": {"key": TAG_KEY, "value": PROJECT},
        "hms_only_full_cost_verified": False,
        "unattributed_shared_costs_resolved": False,
        "savings_verified": False,
        "recommendation": (
            "Candidate project-tag attribution only; reconcile untagged, "
            "shared, taxes, global services and historical tag activation "
            "against CUR/Cost Explorer before declaring HMS-only costs."
        ),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", default="hf-dev")
    parser.add_argument("--expected-account", required=True)
    parser.add_argument("--start", required=True, help="YYYY-MM-DD")
    parser.add_argument("--end", required=True, help="Exclusive YYYY-MM-DD")
    args = parser.parse_args()
    try:
        report = audit(
            AwsCli(args.profile), args.expected_account, args.start, args.end
        )
    except (CostAuditError, OSError, ValueError, TypeError, OverflowError):
        print("BLOCKED: trusted HMS project cost attribution unavailable",
              file=sys.stderr)
        return 1
    print(json.dumps(report, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
