#!/usr/bin/env python3
"""Read-only AWS pre-stop review across EC2/SSM/DDB, Fargate and S3.

This is deliberately NOT a shutdown controller. Even a fully successful
review MUST report stop_authorized=False. It cannot establish an authenticated
cross-service write barrier, host task-drain evidence or a PostgreSQL restore.
It has no StopInstances or SendCommand implementation or IAM permissions.
"""
from __future__ import annotations

import argparse
import json
import sys
from typing import Any, Protocol

import host_reconciliation
import lifecycle_lock
import signer_ecs_inventory
import verify_s3_backup


class AwsControl(Protocol):
    def call(self, *args: str) -> dict[str, Any]: ...


class BackupReader(Protocol):
    def json(self, *args: str) -> dict[str, Any]: ...

    def download(
        self, bucket: str, key: str, version: str, owner: str, path: Any
    ) -> None: ...


def review(
    aws: AwsControl, backup_reader: BackupReader, *, account: str,
    instance_id: str, lock_owner: str,
    bucket: str, key: str, version: str, sha256: str,
) -> dict[str, Any]:
    """Verify actual AWS control-plane state, preserving fail-closed order."""
    host = host_reconciliation.reconcile(
        aws, account=account, instance_id=instance_id, lock_owner=lock_owner,
    )
    signer = signer_ecs_inventory.inventory(aws, account)
    backup = verify_s3_backup.verify(
        backup_reader, account=account, bucket=bucket, key=key,
        version=version, expected_sha=sha256,
    )
    # Check ownership again AFTER potentially lengthy S3 exact-version GET.
    lifecycle_lock.LifecycleMutex(aws, account).assert_owned(lock_owner)

    if not (host.get("ec2_and_ssm_online") is True
            and host.get("encrypted_synthetic_data_volume") is True
            and signer.get("stable_deployment") is True
            and signer.get("running_signer_task_count") == 1
            and backup.get("s3_get_checksum_verified") is True):
        raise ValueError("One or more review observations incomplete")

    return {
        "schema": 1,
        "observed": {
            "aws_host_identity_ssm_and_encrypted_volume": True,
            "exclusive_lock_owner_rechecked": True,
            "single_stable_fargate_signer_task": True,
            "remote_s3_object_version_sha256_readback": True,
        },
        # A trustworthy AWS control-plane snapshot is NOT an authenticated
        # SSM host-operation attestation or a proof of durable business state.
        "still_required": [
            "globally_enforced_ingress_and_database_write_fence",
            "authenticated_ssm_issued_host_workload_and_drain_receipt",
            "all_worker_migrations_outbox_and_api_requests_quiescent",
            "signing_engine_idle_with_new_render_admission_blocked",
            "post_fence_pg_dump_verified_and_readback_consistent",
            "independent_business_data_restore_attestation",
            "lifecycle_lock_fence_valid_at_mutation_time",
            "dedicated_opt_in_stop_role_and_approved_workflow",
            "tested_ec2_stop_start_recovery_and_rollback",
        ],
        "stop_authorized": False,
        "sufficient_to_stop_ec2": False,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", default="hf-dev")
    parser.add_argument("--expected-account", required=True)
    parser.add_argument("--instance-id", required=True)
    parser.add_argument("--lock-owner", required=True)
    parser.add_argument("--bucket", required=True)
    parser.add_argument("--key", required=True)
    parser.add_argument("--version-id", required=True)
    parser.add_argument("--sha256", required=True)
    args = parser.parse_args()
    try:
        report = review(
            lifecycle_lock.AwsCli(args.profile),
            verify_s3_backup.AwsReadOnly(args.profile),
            account=args.expected_account, instance_id=args.instance_id,
            lock_owner=args.lock_owner, bucket=args.bucket, key=args.key,
            version=args.version_id, sha256=args.sha256,
        )
    except (
        host_reconciliation.ReconciliationError,
        signer_ecs_inventory.SignerInventoryError,
        verify_s3_backup.BackupVerificationError,
        lifecycle_lock.LockError, ValueError, TypeError, OSError,
    ):
        print("BLOCKED: AWS read-only pre-stop checks did not complete",
              file=sys.stderr)
        return 1
    print(json.dumps(report, sort_keys=True))
    # A positive read-only observation is still NO-GO for EC2 stop.
    # Deliberately nonzero so CI/shell users cannot treat it as authority.
    return 3


if __name__ == "__main__":
    raise SystemExit(main())
