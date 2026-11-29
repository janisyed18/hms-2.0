#!/usr/bin/env python3
"""Read-only Dev EC2/SSM/EBS/lock reconciliation. Never authorizes EC2 stop.

Do not confuse SSM Online with attested host process state. This code only
checks AWS control-plane inventory and a strongly consistent DDB owner read.
No SSM commands, EC2 mutations, backup upload or permission grants.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import sys
from typing import Any, Protocol

import lifecycle_lock

INSTANCE = re.compile(r"^i-[0-9a-f]{8,17}$")
UTC = dt.timezone.utc
SSM_MAX_AGE = dt.timedelta(minutes=5)


class ReconciliationError(ValueError):
    pass


def require(ok: bool, message: str) -> None:
    if not ok:
        raise ReconciliationError(message)


class Aws(Protocol):
    def call(self, *args: str) -> dict[str, Any]: ...


def ping_date(value: Any) -> dt.datetime:
    if type(value) in (int, float):
        parsed = dt.datetime.fromtimestamp(value, UTC)
    elif isinstance(value, str):
        try:
            parsed = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError as exc:
            raise ReconciliationError("SSM ping timestamp invalid") from exc
        require(parsed.tzinfo is not None, "SSM ping timestamp has no timezone")
        parsed = parsed.astimezone(UTC)
    else:
        raise ReconciliationError("Missing SSM ping timestamp")
    return parsed


def reconcile(
    aws: Aws, *, account: str, instance_id: str, lock_owner: str,
    now: dt.datetime | None = None,
) -> dict[str, Any]:
    require(bool(lifecycle_lock.ACCOUNT.fullmatch(account)), "Invalid AWS account")
    require(bool(INSTANCE.fullmatch(instance_id)), "Invalid EC2 instance ID")
    require(bool(lifecycle_lock.OWNER.fullmatch(lock_owner)), "Invalid lock owner")
    now = now or dt.datetime.now(UTC)
    require(now.tzinfo is not None, "Timezone-aware time required")
    now = now.astimezone(UTC)

    who = aws.call("sts", "get-caller-identity")
    require(who.get("Account") == account, "Wrong AWS account")
    mutex = lifecycle_lock.LifecycleMutex(aws, account)
    try:
        mutex.assert_owned(lock_owner)
    except lifecycle_lock.LockError as exc:
        raise ReconciliationError("Lifecycle mutex absent or not owned") from exc

    result = aws.call("ec2", "describe-instances", "--instance-ids", instance_id)
    reservations = result.get("Reservations")
    require(isinstance(reservations, list) and len(reservations) == 1,
            "No unique EC2 reservation")
    instances = reservations[0].get("Instances")
    require(isinstance(instances, list) and len(instances) == 1,
            "No unique EC2 instance")
    host = instances[0]
    require(host.get("InstanceId") == instance_id and
            host.get("State", {}).get("Name") == "running" and
            host.get("Architecture") == "x86_64" and
            host.get("RootDeviceType") == "ebs" and
            host.get("InstanceType") in ("t3a.large", "t3a.medium"),
            "EC2 instance is not the approved running Dev host")
    az = host.get("Placement", {}).get("AvailabilityZone")
    require(isinstance(az, str) and bool(re.fullmatch(r"ap-southeast-2[a-z]", az)),
            "Instance not in Sydney AZ")
    metadata = host.get("MetadataOptions")
    require(isinstance(metadata, dict) and
            metadata.get("HttpTokens") == "required" and
            metadata.get("HttpPutResponseHopLimit") == 1,
            "Host IMDSv2 safeguards missing")

    tags = host.get("Tags")
    require(isinstance(tags, list) and
            all(isinstance(item, dict) and
                isinstance(item.get("Key"), str) and
                isinstance(item.get("Value"), str) for item in tags),
            "Host tags malformed")
    indexed = {item["Key"]: item["Value"] for item in tags}
    require(len(indexed) == len(tags), "Ambiguous EC2 tags")
    for key, expected in {
        "Name": "hms-dev-on-demand",
        "RuntimeState": "ready",
        "Environment": "dev-on-demand",
        "Purpose": "synthetic-dev-only",
        "ManagedBy": "terraform",
    }.items():
        require(indexed.get(key) == expected, "Unexpected EC2 tag: " + key)

    statuses = aws.call(
        "ec2", "describe-instance-status", "--instance-ids", instance_id,
    )
    entries = statuses.get("InstanceStatuses")
    require(isinstance(entries, list) and len(entries) == 1 and
            entries[0].get("InstanceId") == instance_id and
            entries[0].get("InstanceStatus", {}).get("Status") == "ok" and
            entries[0].get("SystemStatus", {}).get("Status") == "ok",
            "Instance or system status checks are unhealthy")

    block_devices = host.get("BlockDeviceMappings")
    root = host.get("RootDeviceName")
    require(isinstance(block_devices, list) and isinstance(root, str),
            "Block device inventory missing")
    data_disks = [
        item for item in block_devices
        if isinstance(item, dict) and item.get("DeviceName") == "/dev/sdf"
        and item.get("Ebs", {}).get("Status") == "attached"
    ]
    require(len(data_disks) == 1 and root != "/dev/sdf",
            "Separate attached data disk missing")
    volume_id = data_disks[0]["Ebs"].get("VolumeId")
    require(isinstance(volume_id, str) and
            bool(re.fullmatch(r"vol-[a-f0-9]{8,17}", volume_id)),
            "Invalid data EBS volume identity")
    detail = aws.call("ec2", "describe-volumes", "--volume-ids", volume_id)
    volumes = detail.get("Volumes")
    require(isinstance(volumes, list) and len(volumes) == 1, "Data EBS missing")
    volume = volumes[0]
    require(volume.get("VolumeId") == volume_id and
            volume.get("Encrypted") is True and
            volume.get("State") == "in-use" and
            volume.get("AvailabilityZone") == az,
            "Data EBS not encrypted, attached or in approved AZ")
    attachments = volume.get("Attachments")
    require(isinstance(attachments, list) and len(attachments) == 1 and
            attachments[0].get("InstanceId") == instance_id and
            attachments[0].get("Device") == "/dev/sdf" and
            attachments[0].get("State") == "attached",
            "Data EBS attachment is not unique")
    vtags = volume.get("Tags")
    require(isinstance(vtags, list) and any(
        isinstance(item, dict) and item.get("Key") == "DataClass"
        and item.get("Value") == "synthetic-only" for item in vtags
    ), "Volume not explicitly classified as synthetic")

    ssm = aws.call(
        "ssm", "describe-instance-information",
        "--filters", f"Key=InstanceIds,Values={instance_id}",
    )
    require("NextToken" not in ssm, "SSM inventory pagination incomplete")
    nodes = ssm.get("InstanceInformationList")
    require(isinstance(nodes, list) and len(nodes) == 1,
            "SSM agent is not uniquely registered")
    node = nodes[0]
    require(node.get("InstanceId") == instance_id and
            node.get("PingStatus") == "Online" and
            node.get("PlatformType") == "Linux" and
            node.get("ResourceType") == "EC2Instance",
            "SSM agent is not the expected online EC2 node")
    age = now - ping_date(node.get("LastPingDateTime"))
    require(-dt.timedelta(seconds=30) <= age <= SSM_MAX_AGE,
            "SSM agent ping is stale or in the future")
    mutex.assert_owned(lock_owner)

    return {
        "schema": 1, "account_id": account, "instance_id": instance_id,
        "region": lifecycle_lock.REGION,
        "lifecycle_lock_owned": True,
        "ec2_and_ssm_online": True,
        "encrypted_synthetic_data_volume": True,
        "sufficient_to_stop_ec2": False,
        "unverified": [
            "host_filesystem_mount_and_fsck", "docker_app_and_worker_state",
            "external_ingress_write_barrier", "authenticated_ssm_host_commands",
            "fargate_signer_activity", "off_host_backup_and_restore",
            "future_state_change_after_read",
        ],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", default="hf-dev")
    parser.add_argument("--expected-account", required=True)
    parser.add_argument("--instance-id", required=True)
    parser.add_argument("--lock-owner", required=True)
    args = parser.parse_args()
    try:
        report = reconcile(
            lifecycle_lock.AwsCli(args.profile),
            account=args.expected_account, instance_id=args.instance_id,
            lock_owner=args.lock_owner,
        )
    except (ReconciliationError, lifecycle_lock.LockError, ValueError,
            TypeError, OSError, OverflowError):
        print("BLOCKED: live host/SSM/lock inventory is incomplete",
              file=sys.stderr)
        return 1
    print(json.dumps(report, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
