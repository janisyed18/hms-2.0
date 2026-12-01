#!/usr/bin/env python3
"""Fail-closed, *offline* safety review for HMS Dev Terraform JSON plans.

This local file validator never authenticates to AWS or applies a plan.
A passing structural check is NOT permission to apply Terraform or retire
existing resources. Destruction and protected existing Dev modifications
require a separate, authenticated, explicit retirement review not provided
by this tool.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

MAX_PLAN_BYTES = 16 * 1024 * 1024
ALLOWED_ACTIONS = (("no-op",), ("create",), ("read",))
# This is the isolated dev-on-demand Terraform root, NOT the existing dev root.
# New resources must match the reviewed source exactly. Optional resources
# use count=1 and therefore have the exact [0] address.
FOUNDATION_RESOURCES = {
    "aws_security_group.origin",
    "aws_iam_role.instance",
    "aws_iam_role_policy_attachment.ssm",
    "aws_iam_role_policy.pull_images_only",
    "aws_iam_instance_profile.instance",
    "aws_instance.dev",
    "aws_eip.dev",
    "aws_eip_association.dev",
    "aws_ebs_volume.data",
    "aws_volume_attachment.data",
    "aws_dynamodb_table.lifecycle_lock[0]",
    "aws_iam_role.runtime_start[0]",
    "aws_iam_role_policy.runtime_start[0]",
}
FOUNDATION_DATA = {
    "data.aws_caller_identity.current",
    "data.aws_subnet.dev",
    "data.aws_ec2_managed_prefix_list.cloudfront",
    "data.aws_ecr_repository.backend",
    "data.aws_ecr_repository.certificate_engine",
    "data.aws_iam_openid_connect_provider.github_actions",
}
PROTECTED_EXISTING = {
    ("aws_db_instance", "postgres"),
    ("aws_elasticache_cluster", "redis"),
    ("aws_ecs_cluster", "this"),
    ("aws_ecs_service", "api"),
    ("aws_ecs_service", "worker"),
    ("aws_ecs_service", "beat"),
    ("aws_ecs_service", "certificate_engine"),
    ("aws_lb", "api"),
    ("aws_s3_bucket", "history"),
    ("aws_cloudfront_distribution", "staff"),
    ("aws_cloudfront_distribution", "inspector"),
    ("aws_secretsmanager_secret", "pki_signer"),
    ("aws_secretsmanager_secret", "pki_root_ca_key"),
    ("aws_secretsmanager_secret", "pki_root_ca_cert"),
}


class PlanError(ValueError):
    pass


def require(ok: bool, reason: str) -> None:
    if not ok:
        raise PlanError(reason)


def validate(plan: Any) -> dict[str, Any]:
    require(isinstance(plan, dict) and
            isinstance(plan.get("format_version"), str) and
            bool(re.fullmatch(r"1\.[0-9]+", plan["format_version"])),
            "Unknown Terraform plan format version")
    changes = plan.get("resource_changes")
    require(isinstance(changes, list) and len(changes) <= 10000,
            "Missing or ambiguous Terraform resource changes")
    observed: set[str] = set()
    counts = {"create": 0, "read": 0, "update": 0, "no-op": 0}
    for record in changes:
        require(isinstance(record, dict), "Malformed Terraform resource change")
        address = record.get("address")
        type_name = record.get("type")
        resource_name = record.get("name")
        change = record.get("change")
        require(isinstance(address, str) and bool(address) and
                address not in observed and
                isinstance(type_name, str) and type_name.startswith("aws_") and
                isinstance(resource_name, str) and resource_name and
                isinstance(change, dict), "Unknown Terraform resource identity")
        observed.add(address)
        actions = change.get("actions")
        require(isinstance(actions, list) and all(
            isinstance(action, str) for action in actions
        ), "Unknown Terraform actions")
        action = tuple(actions)
        mode = record.get("mode", "managed")
        require(mode in ("managed", "data"), "Unknown Terraform resource mode")
        require(action in ALLOWED_ACTIONS,
                "Destructive, replacement or unrecognized Terraform action")
        require(mode != "data" or action in (("read",), ("no-op",)),
                "Terraform data source cannot be modified")
        expected = ("data." if mode == "data" else "") + (
            type_name + "." + resource_name
        )
        allowed = FOUNDATION_DATA if mode == "data" else FOUNDATION_RESOURCES
        require(address in allowed and
                (address == expected or address == expected + "[0]"),
                "Unknown or non-foundation Terraform resource address")
        require(mode == "data" or action in (("create",), ("no-op",)),
                "Existing foundation resource modifications are not reviewed")
        # Existing Terraform owns RDS/Redis/Fargate/PKI/history. This script
        # must not quietly validate updates or imports as safe.
        require(not (
            mode == "managed" and action != ("no-op",)
            and (type_name, resource_name) in PROTECTED_EXISTING
        ), "Protected existing HMS resource cannot change in this review")
        counts[action[0]] += 1

    drift = plan.get("resource_drift", [])
    require(isinstance(drift, list), "Unknown Terraform resource drift")
    require(len(drift) == 0,
            "Unexpected resource drift must be reviewed independently")

    return {
        "schema": 1,
        "format": plan["format_version"],
        "candidate_non_destructive_actions": counts,
        "destructive_changes_detected": False,
        "protected_existing_changes_detected": False,
        "apply_authorized": False,
        "retirement_authorized": False,
        "sufficient_for_aws_apply": False,
        "limitations": [
            "plan_json_source_and_identity_not_authenticated",
            "terraform_state_and_remote_lock_not_verified",
            "provider_permissions_and_live_aws_not_verified",
            "network_data_migration_and_rollback_not_verified",
            "manual_protected_review_still_required",
        ],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan-json", type=Path, required=True)
    args = parser.parse_args()
    try:
        path = args.plan_json
        require(path.is_file() and not path.is_symlink() and
                0 < path.stat().st_size <= MAX_PLAN_BYTES,
                "Plan JSON file invalid or too large")
        result = validate(json.loads(path.read_text(encoding="utf-8")))
    except (PlanError, OSError, ValueError, TypeError, UnicodeError):
        print("BLOCKED: Terraform plan is destructive or unverified",
              file=sys.stderr)
        return 1
    print(json.dumps(result, sort_keys=True))
    # A benign plan is still untrusted and NOT authorization to apply.
    return 3


if __name__ == "__main__":
    raise SystemExit(main())
