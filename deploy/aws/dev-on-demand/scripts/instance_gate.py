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
    zone = instance.get("Placement", {}).get("AvailabilityZone", "")
    if not isinstance(zone, str) or re.fullmatch(r"ap-southeast-2[a-z]", zone) is None:
        raise GateError("Instance is not in an approved Sydney availability zone")
    if instance.get("InstanceType") not in {"t3a.large", "t3a.medium"}:
        raise GateError("EC2 instance type is not on the reviewed cost-limited list")
    if instance.get("Architecture") != "x86_64" or instance.get("RootDeviceType") != "ebs":
        raise GateError("Instance architecture or root storage is not approved")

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

    # An attached Elastic IP may retain a public DNS name while stopped.
    # Its presence does not make the SG unsafe; ingress is Terraform-controlled.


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
