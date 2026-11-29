#!/usr/bin/env python3
"""Read-only, exact-account baseline of the CURRENT billable HMS Dev stack.

AWS inventory ONLY; this does not query Cost Explorer and does NOT calculate
a bill. It cannot demonstrate cost savings, quiescence or stop readiness.

Queries fixed existing HMS Dev ECS, RDS, ElastiCache and ALB identities.
Does not read database rows, signing secrets, logs, public endpoints or
customer data. Never changes infrastructure.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import sys
from typing import Any, Protocol

import lifecycle_lock

REGION = "ap-southeast-2"
NAME = "hms-dev"
SERVICES = (
    "hms-dev-api",
    "hms-dev-worker",
    "hms-dev-beat",
    "hms-dev-certificate-engine",
)
ALB = "hms-dev-api"
RDS = "hms-dev-postgres"
REDIS = "hms-dev-redis"
INSTANCE_CLASS = re.compile(r"^db\.[a-z0-9.]{2,40}$")
CACHE_CLASS = re.compile(r"^cache\.[a-z0-9.]{2,40}$")


class BaselineError(ValueError):
    pass


def require(condition: bool, reason: str) -> None:
    if not condition:
        raise BaselineError(reason)


class Aws(Protocol):
    def call(self, *args: str) -> dict[str, Any]: ...


def unique(obj: Any, key: str, expected: int = 1) -> list[dict[str, Any]]:
    require(isinstance(obj, dict), "Unexpected AWS inventory response")
    items = obj.get(key)
    require(isinstance(items, list) and len(items) == expected
            and all(isinstance(item, dict) for item in items),
            "Incomplete or ambiguous AWS inventory: " + key)
    return items


def bounded(value: Any, name: str, *, max_value: int = 100000) -> int:
    require(type(value) is int and 0 <= value <= max_value,
            "Untrusted AWS numeric value: " + name)
    return value


def baseline(aws: Aws, expected_account: str, *,
             now: dt.datetime | None = None) -> dict[str, Any]:
    require(bool(lifecycle_lock.ACCOUNT.fullmatch(expected_account)),
            "Explicit reviewed 12-digit account required")
    identity = aws.call("sts", "get-caller-identity")
    require(identity.get("Account") == expected_account, "Wrong AWS account")
    base = f"arn:aws:ecs:{REGION}:{expected_account}:"
    cluster_arn = base + f"cluster/{NAME}"

    cluster_result = aws.call("ecs", "describe-clusters", "--clusters", NAME)
    require(not cluster_result.get("failures"), "ECS cluster lookup failed")
    cluster = unique(cluster_result, "clusters")[0]
    require(cluster.get("clusterName") == NAME
            and cluster.get("clusterArn") == cluster_arn
            and cluster.get("status") == "ACTIVE",
            "Unexpected HMS ECS cluster")

    svc_result = aws.call(
        "ecs", "describe-services", "--cluster", NAME,
        "--services", *SERVICES,
    )
    require(not svc_result.get("failures"), "ECS service inventory failed")
    svc_data = unique(svc_result, "services", len(SERVICES))
    services: dict[str, dict[str, Any]] = {}
    for service in svc_data:
        name = service.get("serviceName")
        require(isinstance(name, str) and name in SERVICES
                and name not in services
                and service.get("serviceArn") == base + f"service/{NAME}/{name}"
                and service.get("clusterArn") == cluster_arn
                and service.get("status") == "ACTIVE"
                and service.get("launchType") == "FARGATE",
                "Unreviewed ECS service identity or launch type")
        propagation = service.get("propagateTags")
        require(propagation in (None, "NONE", "SERVICE", "TASK_DEFINITION"),
                "Unexpected ECS task tag propagation mode")
        services[name] = {
            field: bounded(service.get(field), field)
            for field in ("desiredCount", "runningCount", "pendingCount")
        }
        services[name]["task_tag_propagation"] = (
            propagation if propagation is not None else "UNKNOWN"
        )
        services[name]["historic_task_cost_tagging_verified"] = False
    require(set(services) == set(SERVICES), "ECS service inventory incomplete")

    db_result = aws.call("rds", "describe-db-instances",
                         "--db-instance-identifier", RDS)
    require("Marker" not in db_result, "RDS pagination incomplete")
    db = unique(db_result, "DBInstances")[0]
    require(db.get("DBInstanceIdentifier") == RDS
            and db.get("DBInstanceArn")
            == f"arn:aws:rds:{REGION}:{expected_account}:db:{RDS}"
            and db.get("Engine") == "postgres"
            and db.get("StorageEncrypted") is True,
            "RDS is not the expected encrypted HMS PostgreSQL instance")
    db_class = db.get("DBInstanceClass")
    db_state = db.get("DBInstanceStatus")
    require(isinstance(db_class, str)
            and bool(INSTANCE_CLASS.fullmatch(db_class))
            and isinstance(db_state, str) and bool(db_state),
            "RDS capacity or status not readable")

    cache_result = aws.call("elasticache", "describe-cache-clusters",
                            "--cache-cluster-id", REDIS)
    require("Marker" not in cache_result, "ElastiCache pagination incomplete")
    cache = unique(cache_result, "CacheClusters")[0]
    require(cache.get("CacheClusterId") == REDIS
            and cache.get("ARN") ==
            f"arn:aws:elasticache:{REGION}:{expected_account}:cluster:{REDIS}"
            and cache.get("Engine") == "redis",
            "ElastiCache is not the expected HMS Redis cluster")
    cache_class = cache.get("CacheNodeType")
    cache_state = cache.get("CacheClusterStatus")
    require(isinstance(cache_class, str)
            and bool(CACHE_CLASS.fullmatch(cache_class))
            and isinstance(cache_state, str) and bool(cache_state),
            "ElastiCache capacity or status not readable")

    alb_result = aws.call("elbv2", "describe-load-balancers",
                          "--names", ALB)
    require("NextMarker" not in alb_result, "ALB pagination incomplete")
    load_balancer = unique(alb_result, "LoadBalancers")[0]
    require(load_balancer.get("LoadBalancerName") == ALB
            and isinstance(load_balancer.get("LoadBalancerArn"), str)
            and load_balancer["LoadBalancerArn"].startswith(
                f"arn:aws:elasticloadbalancing:{REGION}:{expected_account}:"
                f"loadbalancer/app/{ALB}/"
            )
            and load_balancer.get("Type") == "application",
            "Unexpected or missing HMS Dev application load balancer")
    alb_state = load_balancer.get("State", {}).get("Code")
    require(isinstance(alb_state, str) and bool(alb_state),
            "Unknown ALB status")

    current = now or dt.datetime.now(dt.timezone.utc)
    require(current.tzinfo is not None, "UTC timestamp required")
    return {
        "schema": 1,
        "observed_at": current.astimezone(dt.timezone.utc).isoformat(),
        "account_verified": True,
        "region": REGION,
        "resource_inventory": {
            "ecs_cluster": NAME,
            "ecs_services": services,
            "rds": {
                "id": RDS, "instance_class": db_class,
                "allocated_storage_gib": bounded(
                    db.get("AllocatedStorage"), "RDS allocated storage",
                ),
                "backup_retention_days": bounded(
                    db.get("BackupRetentionPeriod"), "RDS backup retention",
                    max_value=365,
                ),
                "status": db_state,
            },
            "elasticache": {
                "id": REDIS, "node_type": cache_class,
                "nodes": bounded(cache.get("NumCacheNodes"), "Redis nodes",
                                 max_value=1000),
                "status": cache_state,
            },
            "application_load_balancer": {
                "name": ALB, "state": alb_state,
            },
        },
        "cost_usd": None,
        "costs_verified": False,
        "savings_realized": False,
        "stop_authorized": False,
        "retirement_authorized": False,
        "scope_note": (
            "Read-only resource capacity inventory, NOT per-resource AWS "
            "billing or proof of cost savings. CloudFront/S3/PKI are retained."
        ),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--expected-account", required=True)
    parser.add_argument("--profile", default="hf-dev")
    args = parser.parse_args()
    try:
        report = baseline(
            lifecycle_lock.AwsCli(args.profile), args.expected_account,
        )
    except (BaselineError, lifecycle_lock.LockError, TypeError, ValueError,
            OSError, OverflowError):
        print("BLOCKED: HMS Dev baseline not independently verified",
              file=sys.stderr)
        return 1
    print(json.dumps(report, sort_keys=True))
    # A read-only inventory is useful but never an approval to decommission.
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
