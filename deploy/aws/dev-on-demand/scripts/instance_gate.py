#!/usr/bin/env python3
"""Validate AWS EC2 DescribeInstances output before a manual Dev host start.

Read-only; deterministic; does NOT make AWS API calls or change instance state.
"""
import argparse
import json
import re
import sys
from typing import Any

INSTANCE_RE = re.compile(r"^i-[0-9a-f]{8,17}$")


class GateError(ValueError):
    pass


def validate(instance: dict[str, Any], expected_id: str) -> None:
    if not INSTANCE_RE.fullmatch(expected_id):
        raise GateError("Expected instance ID is malformed")
    if not isinstance(instance, dict) or instance.get("InstanceId") != expected_id:
        raise GateError("AWS instance identity does not match the reviewed ID")
    if instance.get("State", {}).get("Name") != "stopped":
        raise GateError("Instance is not stopped; refuse new power-on request")
    if instance.get("Placement", {}).get("AvailabilityZone", "").startswith("ap-southeast-2") is False:
        raise GateError("Instance is not in the approved Sydney AWS region")

    tags = instance.get("Tags")
    if not isinstance(tags, list):
        raise GateError("Instance has no verifiable tags")
    verified: dict[str, str] = {}
    for tag in tags:
        if not isinstance(tag, dict) or not isinstance(tag.get("Key"), str) or not isinstance(tag.get("Value"), str):
            raise GateError("Malformed instance tag")
        if tag["Key"] in verified:
            raise GateError("Ambiguous duplicate instance tag")
        verified[tag["Key"]] = tag["Value"]
    for key, value in {
        "RuntimeState": "ready",
        "Purpose": "synthetic-dev-only",
        "ManagedBy": "terraform",
        "Environment": "dev-on-demand",
    }.items():
        if verified.get(key) != value:
            raise GateError(f"Required runtime tag is not approved: {key}")

    if instance.get("MetadataOptions", {}).get("HttpTokens") != "required":
        raise GateError("IMDSv2 tokens must be required")
    if instance.get("MetadataOptions", {}).get("HttpPutResponseHopLimit") != 1:
        raise GateError("IMDS hop limit must remain 1")
    if not instance.get("EbsOptimized", False):
        raise GateError("EBS optimization is missing")

    if instance.get("PublicDnsName"):
        raise GateError("Unexpected public DNS while instance is stopped")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--instance-id", required=True)
    parser.add_argument("--description", type=argparse.FileType("r"), required=True)
    args = parser.parse_args()
    try:
        description = json.load(args.description)
        validate(description, args.instance_id)
    except (ValueError, TypeError, json.JSONDecodeError):
        print("BLOCKED: EC2 inventory does not meet approved start gates", file=sys.stderr)
        return 1
    print("PASS: approved synthetic Dev host is eligible for explicit power-on")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
