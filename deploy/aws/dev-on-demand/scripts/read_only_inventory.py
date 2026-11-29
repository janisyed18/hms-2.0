#!/usr/bin/env python3
"""Read-only HMS AWS Dev capacity and cost evidence. No AWS write operations.

Requires AWS CLI with an authorized READ-ONLY local session. This does NOT
modify Terraform, ECS, RDS, EC2, ECR or any other AWS resources.
"""
from __future__ import annotations

import argparse
import calendar
import datetime as dt
import json
import re
import subprocess
import sys
from typing import Any, Callable

REGION = "ap-southeast-2"
ACCOUNT = re.compile(r"^[0-9]{12}$")
MONTH = re.compile(r"^20[0-9]{2}-(0[1-9]|1[0-2])$")

AwsCall = Callable[[str, ...], Any]


class AuditError(ValueError):
    pass


def cli(profile: str) -> AwsCall:
    if not re.fullmatch(r"[A-Za-z0-9_.-]{1,80}", profile):
        raise AuditError("Invalid AWS CLI profile")

    def call(*args: str) -> Any:
        command = ["aws", "--profile", profile, "--region", REGION, *args, "--output", "json"]
        try:
            process = subprocess.run(
                command,
                check=True,
                capture_output=True,
                text=True,
                timeout=45,
            )
            return json.loads(process.stdout)
        except (OSError, subprocess.TimeoutExpired, subprocess.CalledProcessError, json.JSONDecodeError) as exc:
            # Never echo AWS stderr: AWS provider errors can contain sensitive metadata.
            raise AuditError("A required read-only AWS inventory query failed") from exc

    return call


def month_window(value: str) -> tuple[str, str]:
    if not MONTH.fullmatch(value):
        raise AuditError("Billing month must be YYYY-MM")
    year, month = (int(x) for x in value.split("-"))
    start = dt.date(year, month, 1)
    end = dt.date(year + 1, 1, 1) if month == 12 else dt.date(year, month + 1, 1)
    return start.isoformat(), end.isoformat()


def audit(aws: AwsCall, expected_account: str, billing_month: str | None = None) -> dict[str, Any]:
    if not ACCOUNT.fullmatch(expected_account):
        raise AuditError("Expected AWS account must be 12 digits")
    identity = aws("sts", "get-caller-identity")
    if identity.get("Account") != expected_account:
        raise AuditError("Connected AWS account does not match the approved account")

    names = ["hms-dev-api", "hms-dev-worker", "hms-dev-beat", "hms-dev-certificate-engine"]
    ecs = aws("ecs", "describe-services", "--cluster", "hms-dev", "--services", *names)
    if ecs.get("failures"):
        raise AuditError("An ECS service cannot be inventoried")
    by_name = {service["serviceName"]: service for service in ecs.get("services", [])}
    if set(by_name) != set(names):
        raise AuditError("ECS inventory is incomplete; do not infer idle capacity")
    ecs_result = [
        {
            "service": name,
            "desired": int(by_name[name].get("desiredCount", 0)),
            "running": int(by_name[name].get("runningCount", 0)),
            "status": by_name[name].get("status", "UNKNOWN"),
        }
        for name in names
    ]

    rds = aws("rds", "describe-db-instances")
    databases = [x for x in rds.get("DBInstances", []) if x.get("DBInstanceIdentifier") == "hms-dev-postgres"]
    if len(databases) != 1:
        raise AuditError("Main Dev RDS instance missing or ambiguous")
    db = databases[0]

    redis = aws("elasticache", "describe-cache-clusters")
    caches = [x for x in redis.get("CacheClusters", []) if x.get("CacheClusterId") == "hms-dev-redis"]
    if len(caches) != 1:
        raise AuditError("Dev Redis cluster missing or ambiguous")

    lbs = aws("elbv2", "describe-load-balancers")
    balancers = [x for x in lbs.get("LoadBalancers", []) if x.get("LoadBalancerName") == "hms-dev-api"]
    if len(balancers) != 1:
        raise AuditError("Dev load balancer missing or ambiguous")

    hosts = aws("ec2", "describe-instances", "--filters", "Name=tag:Name,Values=hms-dev-on-demand")
    matching = [
        instance
        for group in hosts.get("Reservations", [])
        for instance in group.get("Instances", [])
        if any(t.get("Key") == "Name" and t.get("Value") == "hms-dev-on-demand" for t in instance.get("Tags", []))
    ]

    summary: dict[str, Any] = {
        "region": REGION,
        "account_verified": True,
        "note": "Read-only AWS inventory. Not an application health or backup verification.",
        "ecs": ecs_result,
        "rds": {"status": db.get("DBInstanceStatus"), "class": db.get("DBInstanceClass"),
                "storage_gib": db.get("AllocatedStorage")},
        "redis": {"status": caches[0].get("CacheClusterStatus"),
                  "class": caches[0].get("CacheNodeType")},
        "alb": {"state": balancers[0].get("State", {}).get("Code"), "type": balancers[0].get("Type")},
        "on_demand_ec2": [
            {"state": host.get("State", {}).get("Name"), "type": host.get("InstanceType")}
            for host in matching
        ],
    }
    if billing_month:
        begin, end = month_window(billing_month)
        bill = aws(
            "ce", "get-cost-and-usage",
            "--time-period", f"Start={begin},End={end}",
            "--granularity", "MONTHLY",
            "--metrics", "UnblendedCost",
            "--group-by", "Type=DIMENSION,Key=SERVICE",
        )
        service_totals: dict[str, str] = {}
        for period in bill.get("ResultsByTime", []):
            for group in period.get("Groups", []):
                name = group.get("Keys", ["Unknown"])[0]
                amount = group.get("Metrics", {}).get("UnblendedCost", {}).get("Amount")
                if amount is not None:
                    service_totals[name] = amount
        summary["account_wide_billing"] = {
            "month": billing_month,
            "units": "USD",
            "note": "All AWS account resources, NOT just HMS. Cost allocation tags need validation.",
            "by_service_usd": service_totals,
        }
    return summary


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", default="hf-dev")
    parser.add_argument("--expected-account", required=True)
    parser.add_argument("--billing-month", help="Optional YYYY-MM; account-wide by-service spend")
    args = parser.parse_args()
    try:
        result = audit(cli(args.profile), args.expected_account, args.billing_month)
    except AuditError as exc:
        print(f"BLOCKED: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(result, sort_keys=True, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
