"""Read-only account inventory: check exact account, resources, and billing scope."""
import importlib.util
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("hms_inventory", HERE / "scripts" / "read_only_inventory.py")
assert spec is not None and spec.loader is not None
inventory = importlib.util.module_from_spec(spec)
spec.loader.exec_module(inventory)

ACCOUNT = "123456789012"


def fake_aws(*cmd):
    verb = tuple(cmd[:2])
    if verb == ("sts", "get-caller-identity"):
        return {"Account": ACCOUNT}
    if verb == ("ecs", "describe-services"):
        return {"services": [
            {"serviceName": name, "desiredCount": 0, "runningCount": 0, "status": "ACTIVE"}
            for name in ("hms-dev-api", "hms-dev-worker", "hms-dev-beat", "hms-dev-certificate-engine")
        ]}
    if verb == ("rds", "describe-db-instances"):
        return {"DBInstances": [{"DBInstanceIdentifier": "hms-dev-postgres",
                                  "DBInstanceStatus": "available", "DBInstanceClass": "db.t4g.micro",
                                  "AllocatedStorage": 20}]}
    if verb == ("elasticache", "describe-cache-clusters"):
        return {"CacheClusters": [{"CacheClusterId": "hms-dev-redis",
                                   "CacheClusterStatus": "available", "CacheNodeType": "cache.t4g.micro"}]}
    if verb == ("elbv2", "describe-load-balancers"):
        return {"LoadBalancers": [{"LoadBalancerName": "hms-dev-api",
                                   "Type": "application", "State": {"Code": "active"}}]}
    if verb == ("ec2", "describe-instances"):
        return {"Reservations": []}
    if verb == ("ce", "get-cost-and-usage"):
        return {"ResultsByTime": [{"Groups": [{"Keys": ["Amazon Elastic Compute Cloud - Compute"],
                                              "Metrics": {"UnblendedCost": {"Amount": "12.34"}}}]}]}
    raise AssertionError(f"Unexpected AWS call: {cmd}")


class InventoryTests(unittest.TestCase):
    def test_only_read_only_apis_are_invoked(self):
        invoked = []

        def recorder(*args):
            invoked.append(args[:2])
            return fake_aws(*args)

        data = inventory.audit(recorder, ACCOUNT, "2026-10")
        self.assertTrue(data["account_verified"])
        self.assertEqual(len(data["ecs"]), 4)
        self.assertEqual(data["account_wide_billing"]["by_service_usd"]["Amazon Elastic Compute Cloud - Compute"], "12.34")
        self.assertEqual(invoked, [
            ("sts", "get-caller-identity"),
            ("ecs", "describe-services"),
            ("rds", "describe-db-instances"),
            ("elasticache", "describe-cache-clusters"),
            ("elbv2", "describe-load-balancers"),
            ("ec2", "describe-instances"),
            ("ce", "get-cost-and-usage"),
        ])

    def test_wrong_account_blocks_before_inventory(self):
        with self.assertRaises(inventory.AuditError):
            inventory.audit(fake_aws, "000000000000")

    def test_invalid_billing_month_rejected(self):
        for month in ("2026-00", "2026-13", "2026-1", "oops"):
            with self.assertRaises(inventory.AuditError):
                inventory.month_window(month)

    def test_missing_rds_blocks_instead_of_understating_cost(self):
        def missing(*args):
            if args[:2] == ("rds", "describe-db-instances"):
                return {"DBInstances": []}
            return fake_aws(*args)

        with self.assertRaises(inventory.AuditError):
            inventory.audit(missing, ACCOUNT)

    def test_december_billing_window(self):
        self.assertEqual(inventory.month_window("2026-12"), ("2026-12-01", "2027-01-01"))


if __name__ == "__main__":
    unittest.main()
