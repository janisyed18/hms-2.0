"""Fake AWS only. Test Project-tag cost attribution without any live billing."""
import datetime as dt
import importlib.util
import json
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "cost_allocation_audit", HERE / "scripts" / "cost_allocation_audit.py"
)
assert spec is not None and spec.loader is not None
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)

ACCOUNT = "123456789012"
TAG = "Project$BAT HMS 2.0"


class FakeAws:
    def __init__(self):
        self.account = ACCOUNT
        self.tagged = True
        self.paginated = False
        self.bad_currency = False
        self.calls = []

    def call(self, *args):
        self.calls.append(args[:2])
        if args[:2] == ("sts", "get-caller-identity"):
            return {"Account": self.account}
        if args[:2] == ("ce", "get-tags"):
            return {"Tags": [module.PROJECT] if self.tagged else []}
        if args[:2] == ("ce", "get-cost-and-usage"):
            groups = []
            for tag, service, price in [
                (TAG, "Amazon ECS", "42.10"),
                ("Project$", "Amazon ECS", "70.08"),
                ("Project$Other", "Amazon RDS", "3.00"),
                (TAG, "Amazon RDS", "8.33"),
            ]:
                groups.append({
                    "Keys": [tag, service],
                    "Metrics": {"UnblendedCost": {
                        "Amount": price,
                        "Unit": "EUR" if self.bad_currency else "USD",
                    }},
                })
            answer = {"ResultsByTime": [{
                "Estimated": True, "Groups": groups,
                "Total": {},
            }]}
            if self.paginated:
                answer["NextPageToken"] = "more"
            return answer
        raise AssertionError("Unexpected or mutating AWS request")


class AttributionTests(unittest.TestCase):
    def test_project_tag_is_partial_not_hms_only_bill(self):
        fake = FakeAws()
        x = module.audit(fake, ACCOUNT, "2026-11-01", "2026-11-29")
        self.assertEqual(x["hms_tagged_observed_usd"], "50.43")
        self.assertEqual(x["account_wide_observed_usd"], "123.51")
        self.assertEqual(x["untagged_observed_usd"], "70.08")
        self.assertEqual(x["hms_tagged_by_service_usd"]["Amazon ECS"], "42.10")
        self.assertTrue(x["cost_explorer_estimated"])
        self.assertFalse(x["hms_only_full_cost_verified"])
        self.assertEqual(fake.calls, [
            ("sts", "get-caller-identity"),
            ("ce", "get-tags"), ("ce", "get-cost-and-usage"),
        ])

    def test_wrong_account_never_reads_costs(self):
        fake = FakeAws()
        fake.account = "000000000000"
        with self.assertRaises(module.CostAuditError):
            module.audit(fake, ACCOUNT, "2026-11-01", "2026-11-29")
        self.assertEqual(fake.calls, [("sts", "get-caller-identity")])

    def test_inactive_or_missing_cost_allocation_tags_refused(self):
        fake = FakeAws()
        fake.tagged = False
        with self.assertRaises(module.CostAuditError):
            module.audit(fake, ACCOUNT, "2026-11-01", "2026-11-29")

    def test_pagination_never_reports_incomplete_sum(self):
        fake = FakeAws()
        fake.paginated = True
        with self.assertRaises(module.CostAuditError):
            module.audit(fake, ACCOUNT, "2026-11-01", "2026-11-29")

    def test_currency_mismatch_is_not_usd(self):
        fake = FakeAws()
        fake.bad_currency = True
        with self.assertRaises(module.CostAuditError):
            module.audit(fake, ACCOUNT, "2026-11-01", "2026-11-29")

    def test_invalid_future_and_long_intervals_denied(self):
        for start, end in [
            ("2026-11-02", "2026-11-01"),
            ("2026-01-01", "2026-11-01"),
            ("2035-11-01", "2035-11-29"),
        ]:
            with self.assertRaises(module.CostAuditError):
                module.period(start, end)
