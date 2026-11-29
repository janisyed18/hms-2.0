#!/usr/bin/env python3
"""Offline on-demand scenarios using explicitly reviewed Sydney USD prices.

No built-in price constants: AWS prices, discounts, hours, taxes and existing
resource attribution are not verified by code. The estimates are CONDITIONAL
and never claim actual savings or authorization to retire resources.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import sys
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path
from typing import Any

HOURS = (20, 80, 160, 730)
FIELDS = {
    "ec2_hourly_usd", "runtime_variable_hourly_usd",
    "persistent_ebs_monthly_usd", "public_ipv4_monthly_usd",
    "signer_fargate_monthly_usd", "other_retained_monthly_usd",
}
REQUIRED = FIELDS | {"schema", "region", "currency", "pricing_source",
                     "pricing_checked_at"}
MONEY = Decimal("0.01")


class ScenarioError(ValueError):
    pass


def require(ok: bool, reason: str) -> None:
    if not ok:
        raise ScenarioError(reason)


def price(value: Any, name: str) -> Decimal:
    require(isinstance(value, str), "Price must be an explicit decimal string: " + name)
    try:
        amount = Decimal(value)
    except InvalidOperation as exc:
        raise ScenarioError("Malformed price: " + name) from exc
    require(amount.is_finite() and 0 <= amount < Decimal("1000000"),
            "Invalid or unbounded price: " + name)
    return amount


def estimate(values: Any) -> dict[str, Any]:
    require(isinstance(values, dict) and set(values) == REQUIRED,
            "Pricing assumptions must have exact reviewed fields")
    require(type(values["schema"]) is int and values["schema"] == 1
            and values["region"] == "ap-southeast-2"
            and values["currency"] == "USD",
            "Incorrect price region or schema")
    source = values["pricing_source"]
    require(isinstance(source, str) and 8 <= len(source) <= 400
            and (source.startswith("https://") or source.startswith("AWS")),
            "Pricing source must be a reviewed URL or AWS cost worksheet")
    when = values["pricing_checked_at"]
    require(isinstance(when, str) and bool(re.fullmatch(r"\d{4}-\d{2}-\d{2}", when)),
            "Pricing review date missing")
    try:
        date = dt.date.fromisoformat(when)
    except ValueError as exc:
        raise ScenarioError("Invalid pricing review date") from exc
    today = dt.datetime.now(dt.timezone.utc).date()
    require(dt.timedelta(0) <= today - date <= dt.timedelta(days=90),
            "Prices must be recently verified")
    rates = {key: price(values[key], key) for key in FIELDS}
    hourly = rates["ec2_hourly_usd"] + rates["runtime_variable_hourly_usd"]
    fixed = sum((
        rates["persistent_ebs_monthly_usd"],
        rates["public_ipv4_monthly_usd"],
        rates["signer_fargate_monthly_usd"],
        rates["other_retained_monthly_usd"],
    ), Decimal(0))
    scenarios = []
    for hours in HOURS:
        variable = hourly * hours
        scenarios.append({
            "monthly_runtime_hours": hours,
            "ec2_runtime_component_usd": str(
                (rates["ec2_hourly_usd"] * hours).quantize(
                    MONEY, rounding=ROUND_HALF_UP
                )
            ),
            "monthly_fixed_retained_usd": str(
                fixed.quantize(MONEY, rounding=ROUND_HALF_UP)
            ),
            "total_conditional_usd": str(
                (fixed + variable).quantize(MONEY, rounding=ROUND_HALF_UP)
            ),
        })
    return {
        "schema": 1, "region": "ap-southeast-2", "currency": "USD",
        "assumption_source": source, "pricing_checked_at": when,
        "scenarios": scenarios,
        "includes_existing_legacy_stack": False,
        "includes_taxes_or_unmodeled_usage": False,
        "hms_existing_cost_verified": False,
        "actual_savings_verified": False,
        "no_retirement_authorization": True,
        "warning": (
            "Conditional future-state model only. During parallel running, "
            "existing ECS/RDS/Redis/ALB costs are ADDITIONAL. No savings can "
            "be claimed without independently attributed full costs."
        ),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--reviewed-prices", type=Path, required=True)
    args = parser.parse_args()
    try:
        file = args.reviewed_prices
        require(file.is_file() and not file.is_symlink()
                and 0 < file.stat().st_size <= 4096,
                "Missing or untrusted reviewed assumptions")
        result = estimate(json.loads(file.read_text(encoding="utf-8")))
    except (ScenarioError, ValueError, OSError, TypeError, OverflowError):
        print("BLOCKED: reviewed Sydney pricing assumptions are missing",
              file=sys.stderr)
        return 1
    print(json.dumps(result, sort_keys=True))
    # Estimates are permitted output, but never approval to spend or retire.
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
