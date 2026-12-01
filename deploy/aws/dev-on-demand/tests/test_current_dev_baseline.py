"""Current HMS Dev cost-driver inventory, tested with fake AWS only."""
import datetime as dt
import importlib.util
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
spec = importlib.util.spec_from_file_location(
    "current_dev_baseline", ROOT / "scripts" / "current_dev_baseline.py"
)
assert spec is not None and spec.loader is not None
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)

ACCOUNT = "123456789012"
NOW = dt.datetime(2026, 11, 29, tzinfo=dt.timezone.utc)


class FakeAws:
    def __init__(self):
        self.account = ACCOUNT
        self.calls = []
        self.services = list(module.SERVICES)
        self.db_encrypted = True
        self.redis_engine = "redis"
        self.alb_name = module.ALB

    def call(self, *args):
        self.calls.append(args[:2])
        identity = args[:2]
        if identity == ("sts", "get-caller-identity"):
            return {"Account": self.account}
        base = f"arn:aws:ecs:ap-southeast-2:{ACCOUNT}:"
        if identity == ("ecs", "describe-clusters"):
            return {"clusters": [{
                "clusterName": "hms-dev", "clusterArn": base + "cluster/hms-dev",
                "status": "ACTIVE",
            }]}
        if identity == ("ecs", "describe-services"):
            return {"services": [{
                "serviceName": name, "clusterArn": base + "cluster/hms-dev",
                "serviceArn": base + f"service/hms-dev/{name}",
                "status": "ACTIVE", "launchType": "FARGATE",
                "desiredCount": 1, "runningCount": 1, "pendingCount": 0,
                "propagateTags": "NONE",
            } for name in self.services]}
        if identity == ("rds", "describe-db-instances"):
            return {"DBInstances": [{
                "DBInstanceIdentifier": "hms-dev-postgres",
                "DBInstanceArn":
                    f"arn:aws:rds:ap-southeast-2:{ACCOUNT}:db:hms-dev-postgres",
                "Engine": "postgres", "StorageEncrypted": self.db_encrypted,
                "DBInstanceClass": "db.t4g.micro",
                "AllocatedStorage": 20, "BackupRetentionPeriod": 7,
                "DBInstanceStatus": "available",
            }]}
        if identity == ("elasticache", "describe-cache-clusters"):
            return {"CacheClusters": [{
                "CacheClusterId": "hms-dev-redis",
                "ARN":
                    f"arn:aws:elasticache:ap-southeast-2:{ACCOUNT}:cluster:hms-dev-redis",
                "Engine": self.redis_engine, "CacheNodeType": "cache.t4g.micro",
                "NumCacheNodes": 1, "CacheClusterStatus": "available",
            }]}
        if identity == ("elbv2", "describe-load-balancers"):
            return {"LoadBalancers": [{
                "LoadBalancerName": self.alb_name,
                "LoadBalancerArn":
                    f"arn:aws:elasticloadbalancing:ap-southeast-2:{ACCOUNT}:"
                    "loadbalancer/app/hms-dev-api/1111111111111111",
                "Type": "application", "State": {"Code": "active"},
            }]}
        raise AssertionError("Unsupported or destructive AWS call: " + str(args))


class ExistingDevInventoryTests(unittest.TestCase):
    def run_it(self, aws):
        return module.baseline(aws, ACCOUNT, now=NOW)

    def test_inventory_records_capacity_without_inventing_costs(self):
        fake = FakeAws()
        report = self.run_it(fake)
        self.assertEqual(
            set(report["resource_inventory"]["ecs_services"]),
            set(module.SERVICES),
        )
        self.assertEqual(
            report["resource_inventory"]["rds"]["allocated_storage_gib"], 20,
        )
        self.assertEqual(
            report["resource_inventory"]["ecs_services"]["hms-dev-api"][
                "task_tag_propagation"
            ], "NONE",
        )
        self.assertFalse(report["costs_verified"])
        self.assertIsNone(report["cost_usd"])
        self.assertFalse(report["retirement_authorized"])
        self.assertFalse(report["stop_authorized"])
        self.assertEqual(fake.calls, [
            ("sts", "get-caller-identity"),
            ("ecs", "describe-clusters"), ("ecs", "describe-services"),
            ("rds", "describe-db-instances"),
            ("elasticache", "describe-cache-clusters"),
            ("elbv2", "describe-load-balancers"),
        ])

    def test_service_tag_propagation_is_observed_but_not_proven(self):
        fake = FakeAws()
        original = fake.call

        def with_propagation(*args):
            result = original(*args)
            if args[:2] == ("ecs", "describe-services"):
                result["services"][0]["propagateTags"] = "SERVICE"
            return result

        fake.call = with_propagation
        info = self.run_it(fake)
        item = info["resource_inventory"]["ecs_services"]["hms-dev-api"]
        self.assertEqual(item["task_tag_propagation"], "SERVICE")
        self.assertFalse(item["historic_task_cost_tagging_verified"])

    def test_unknown_propagation_mode_blocks_misleading_report(self):
        fake = FakeAws()
        original = fake.call

        def altered(*args):
            result = original(*args)
            if args[:2] == ("ecs", "describe-services"):
                result["services"][0]["propagateTags"] = "UNREVIEWED"
            return result

        fake.call = altered
        with self.assertRaises(module.BaselineError):
            self.run_it(fake)

    def test_wrong_account_blocks_resource_queries(self):
        fake = FakeAws()
        fake.account = "000000000000"
        with self.assertRaises(module.BaselineError):
            self.run_it(fake)
        self.assertEqual(fake.calls, [("sts", "get-caller-identity")])

    def test_missing_or_duplicate_service_is_rejected(self):
        for names in (list(module.SERVICES[:-1]),
                      list(module.SERVICES[:-1]) + [module.SERVICES[0]]):
            fake = FakeAws()
            fake.services = names
            with self.assertRaises(module.BaselineError):
                self.run_it(fake)

    def test_rds_must_be_encrypted(self):
        fake = FakeAws()
        fake.db_encrypted = False
        with self.assertRaises(module.BaselineError):
            self.run_it(fake)

    def test_redis_engine_identity_must_match(self):
        fake = FakeAws()
        fake.redis_engine = "memcached"
        with self.assertRaises(module.BaselineError):
            self.run_it(fake)

    def test_mismatched_alb_refused(self):
        fake = FakeAws()
        fake.alb_name = "unrelated"
        with self.assertRaises(module.BaselineError):
            self.run_it(fake)

    def test_rejects_boolean_task_count(self):
        fake = FakeAws()
        original = fake.call

        def altered(*args):
            result = original(*args)
            if args[:2] == ("ecs", "describe-services"):
                result["services"][0]["desiredCount"] = True
            return result

        fake.call = altered
        with self.assertRaises(module.BaselineError):
            self.run_it(fake)
