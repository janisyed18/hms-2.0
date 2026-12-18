"""Synthetic cost calculations; no AWS rates are built in or fabricated."""
import datetime as dt
import importlib.util
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "cost_scenarios", HERE / "scripts" / "cost_scenarios.py"
)
assert spec is not None and spec.loader is not None
scenario = importlib.util.module_from_spec(spec)
spec.loader.exec_module(scenario)


def input_prices():
    return {
        "schema": 1, "region": "ap-southeast-2", "currency": "USD",
        "pricing_source": "https://aws.amazon.com/pricing/",
        "pricing_checked_at": dt.datetime.now(dt.timezone.utc).date().isoformat(),
        "ec2_hourly_usd": "0.10",
        "runtime_variable_hourly_usd": "0.02",
        "persistent_ebs_monthly_usd": "7.00",
        "public_ipv4_monthly_usd": "3.00",
        "signer_fargate_monthly_usd": "10.00",
        "other_retained_monthly_usd": "5.00",
    }


class CostScenarioTests(unittest.TestCase):
    def test_estimate_is_conditional_and_legacy_excluded(self):
        result = scenario.estimate(input_prices())
        self.assertEqual(
            [v["monthly_runtime_hours"] for v in result["scenarios"]],
            [20, 80, 160, 730],
        )
        self.assertEqual(result["scenarios"][0]["total_conditional_usd"], "27.40")
        self.assertEqual(result["scenarios"][-1]["total_conditional_usd"], "112.60")
        self.assertFalse(result["actual_savings_verified"])
        self.assertFalse(result["includes_existing_legacy_stack"])
        self.assertTrue(result["no_retirement_authorization"])

    def test_invalid_or_missing_rates_rejected(self):
        for name, value in [
            ("ec2_hourly_usd", "-1"), ("ec2_hourly_usd", "nan"),
            ("ec2_hourly_usd", "0.1foo"),
            ("persistent_ebs_monthly_usd", 7.0),
            ("currency", "INR"), ("region", "us-east-1"),
        ]:
            data = input_prices()
            data[name] = value
            with self.assertRaises(scenario.ScenarioError):
                scenario.estimate(data)

    def test_stale_prices_are_rejected(self):
        data = input_prices()
        data["pricing_checked_at"] = "2020-01-01"
        with self.assertRaises(scenario.ScenarioError):
            scenario.estimate(data)

    def test_unknown_fields_do_not_silently_affect_price_model(self):
        data = input_prices()
        data["surprise_discount"] = "100"
        with self.assertRaises(scenario.ScenarioError):
            scenario.estimate(data)
