#!/usr/bin/env python3
"""Read-only, fail-closed inventory of the dedicated HMS Dev Fargate signer.

Checks exact AWS account, task family, ECS service, deployment and task
identity. This does NOT inspect Render RPC activity or certify that new
signing calls cannot arrive. NEVER authorize EC2 StopInstances from this.
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from typing import Any, Protocol

REGION = "ap-southeast-2"
CLUSTER = "hms-dev"
SERVICE = "hms-dev-certificate-engine"
CONTAINER = "certificate-engine"
ACCOUNT = re.compile(r"^[0-9]{12}$")
PROFILE = re.compile(r"^[A-Za-z0-9_.-]{1,80}$")


class SignerInventoryError(ValueError):
    pass


def require(ok: bool, reason: str) -> None:
    if not ok:
        raise SignerInventoryError(reason)


class ReadOnlyAws(Protocol):
    def call(self, *args: str) -> dict[str, Any]: ...


class AwsCli:
    def __init__(self, profile: str) -> None:
        require(bool(PROFILE.fullmatch(profile)), "Invalid CLI profile")
        self.profile = profile

    def call(self, *args: str) -> dict[str, Any]:
        # Only the hardcoded STS/ECS list/describe operations below use this.
        try:
            result = subprocess.run(
                ["aws", "--profile", self.profile, "--region", REGION,
                 *args, "--output", "json"],
                text=True, capture_output=True, check=True, timeout=45,
            )
            value = json.loads(result.stdout)
        except (OSError, subprocess.TimeoutExpired, subprocess.CalledProcessError,
                json.JSONDecodeError) as exc:
            # Do not leak CLI stderr, account metadata or task environment.
            raise SignerInventoryError("AWS signer inventory request failed") from exc
        require(isinstance(value, dict), "Invalid AWS response")
        return value


def inventory(aws: ReadOnlyAws, expected_account: str) -> dict[str, Any]:
    require(bool(ACCOUNT.fullmatch(expected_account)), "Invalid approved account")
    who = aws.call("sts", "get-caller-identity")
    require(who.get("Account") == expected_account, "Wrong AWS account")

    base = f"arn:aws:ecs:{REGION}:{expected_account}:"
    service_arn = base + f"service/{CLUSTER}/{SERVICE}"
    cluster_arn = base + f"cluster/{CLUSTER}"
    task_definition_prefix = base + f"task-definition/{SERVICE}:"

    listed = aws.call("ecs", "describe-services", "--cluster", CLUSTER,
                      "--services", SERVICE)
    require(not listed.get("failures"), "ECS service lookup failed")
    services = listed.get("services")
    require(isinstance(services, list) and len(services) == 1,
            "Missing/ambiguous ECS signer service")
    service = services[0]
    require(
        service.get("serviceArn") == service_arn
        and service.get("clusterArn") == cluster_arn
        and service.get("serviceName") == SERVICE
        and service.get("status") == "ACTIVE",
        "Unreviewed ECS signer service identity",
    )
    for name, expected in (("desiredCount", 1), ("runningCount", 1),
                           ("pendingCount", 0)):
        require(type(service.get(name)) is int and service[name] == expected,
                "ECS signer service capacity is not exactly one")

    definition = service.get("taskDefinition")
    require(isinstance(definition, str) and
            definition.startswith(task_definition_prefix) and
            definition[len(task_definition_prefix):].isdigit(),
            "Unreviewed signer task definition")
    deployments = service.get("deployments")
    require(isinstance(deployments, list) and len(deployments) == 1,
            "Fargate signer deploy/rollout not stable")
    deployment = deployments[0]
    require(
        deployment.get("status") == "PRIMARY"
        and deployment.get("rolloutState") == "COMPLETED"
        and deployment.get("taskDefinition") == definition
        and deployment.get("desiredCount") == 1
        and deployment.get("runningCount") == 1
        and deployment.get("pendingCount") == 0,
        "Signer deployment is not stable and complete",
    )

    def tasks(*args: str) -> list[str]:
        reply = aws.call("ecs", "list-tasks", "--cluster", CLUSTER, *args)
        require("nextToken" not in reply, "ECS task pagination incomplete")
        arns = reply.get("taskArns")
        require(isinstance(arns, list) and
                all(isinstance(v, str) for v in arns), "Invalid ECS task list")
        require(len(set(arns)) == len(arns), "Duplicate ECS task ARN")
        return arns

    running_service = tasks("--service-name", SERVICE,
                            "--desired-status", "RUNNING")
    running_family = tasks("--family", SERVICE, "--desired-status", "RUNNING")
    pending_family = tasks("--family", SERVICE, "--desired-status", "PENDING")
    stopping_family = tasks("--family", SERVICE, "--desired-status", "STOPPED")
    require(len(stopping_family) <= 100,
            "Too many recently stopping/stopped signer tasks to verify")
    if stopping_family:
        # ECS desired-status STOPPED can include tasks still shutting down.
        # Verify the last actual status, not merely desired status.
        stopping_details = aws.call(
            "ecs", "describe-tasks", "--cluster", CLUSTER,
            "--tasks", *stopping_family,
        )
        found = stopping_details.get("tasks")
        require(
            not stopping_details.get("failures")
            and isinstance(found, list)
            and len(found) == len(stopping_family)
            and all(isinstance(item, dict) for item in found)
            and {item.get("taskArn") for item in found} == set(stopping_family),
            "Stopping signer task inventory is incomplete",
        )
        require(all(task.get("lastStatus") == "STOPPED" for task in found),
                "A signer task may still be shutting down")
    require(len(running_service) == 1 and
            running_service == running_family and pending_family == [],
            "Unaccounted-for, pending or duplicate signer tasks")
    task_arn = running_service[0]
    require(task_arn.startswith(base + f"task/{CLUSTER}/"),
            "Signer task ARN is not from the approved cluster/account")

    response = aws.call("ecs", "describe-tasks", "--cluster", CLUSTER,
                        "--tasks", task_arn)
    require(not response.get("failures"), "ECS signer task lookup failed")
    described = response.get("tasks")
    require(isinstance(described, list) and len(described) == 1,
            "Missing or ambiguous signer task")
    task = described[0]
    require(
        task.get("taskArn") == task_arn
        and task.get("clusterArn") == cluster_arn
        and task.get("taskDefinitionArn") == definition
        and task.get("group") == f"service:{SERVICE}"
        and task.get("launchType") == "FARGATE"
        and task.get("lastStatus") == "RUNNING"
        and task.get("desiredStatus") == "RUNNING",
        "Signer task metadata is not the deployed expected identity",
    )
    containers = task.get("containers")
    require(isinstance(containers, list) and len(containers) == 1 and
            containers[0].get("name") == CONTAINER and
            containers[0].get("lastStatus") == "RUNNING",
            "Expected signing container is not running")
    return {
        "schema": 1,
        "account_verified": True,
        "region": REGION,
        "service": SERVICE,
        "running_signer_task_count": 1,
        "task_arn": task_arn,
        "task_definition_arn": definition,
        "stable_deployment": True,
        "sufficient_to_stop_ec2": False,
        "unverified": [
            "private_rpc_activity", "future_signing_calls",
            "other_clusters_and_accounts", "new_ECS_deployment_after_snapshot",
            "api_and_celery_write_barrier", "backup_and_restore_evidence",
        ],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", default="hf-dev")
    parser.add_argument("--expected-account", required=True)
    args = parser.parse_args()
    try:
        result = inventory(AwsCli(args.profile), args.expected_account)
    except (SignerInventoryError, TypeError):
        print("BLOCKED: trusted Fargate signer inventory is incomplete",
              file=sys.stderr)
        return 1
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
