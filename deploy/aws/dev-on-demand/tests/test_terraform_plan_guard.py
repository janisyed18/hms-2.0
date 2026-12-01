"""Fail-closed non-mutating Terraform plan review; no AWS/terraform calls."""
import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "terraform_plan_guard", HERE / "scripts" / "terraform_plan_guard.py"
)
assert spec is not None and spec.loader is not None
guard = importlib.util.module_from_spec(spec)
spec.loader.exec_module(guard)


def plan(*actions, address="aws_instance.dev", type_name="aws_instance",
         name="dev"):
    return {
        "format_version": "1.2",
        "resource_changes": [{
            "address": address, "type": type_name, "name": name,
            "mode": "managed", "change": {"actions": list(actions)},
        }],
        "resource_drift": [],
    }


class TerraformPlanGuardTests(unittest.TestCase):
    def blocked(self, payload):
        with self.assertRaises(guard.PlanError):
            guard.validate(payload)

    def test_new_host_candidate_is_still_not_apply_authority(self):
        result = guard.validate(plan("create"))
        self.assertEqual(result["candidate_non_destructive_actions"]["create"], 1)
        self.assertFalse(result["apply_authorized"])
        self.assertFalse(result["retirement_authorized"])

    def test_delete_and_replace_denied_everywhere(self):
        for actions in (("delete",), ("delete", "create"),
                        ("create", "delete"), ("forget",)):
            self.blocked(plan(*actions))

    def test_read_only_aws_data_sources_are_allowed_but_not_trusted(self):
        item = plan("read", address="data.aws_subnet.dev",
                    type_name="aws_subnet", name="dev")
        item["resource_changes"][0]["mode"] = "data"
        result = guard.validate(item)
        self.assertEqual(result["candidate_non_destructive_actions"]["read"], 1)
        self.assertFalse(result["apply_authorized"])
        item["resource_changes"][0]["change"]["actions"] = ["update"]
        self.blocked(item)

    def test_unreviewed_ec2_resources_or_foundation_updates_blocked(self):
        self.blocked(plan(
            "create", address="aws_instance.shadow",
            type_name="aws_instance", name="shadow",
        ))
        self.blocked(plan(
            "create", address="aws_instance.dev[4]",
            type_name="aws_instance", name="dev",
        ))
        self.blocked(plan(
            "update", address="aws_instance.dev",
            type_name="aws_instance", name="dev",
        ))

    def test_optional_count_one_resources_are_allowed_as_creations_only(self):
        created = plan(
            "create", address="aws_dynamodb_table.lifecycle_lock[0]",
            type_name="aws_dynamodb_table", name="lifecycle_lock",
        )
        result = guard.validate(created)
        self.assertFalse(result["apply_authorized"])
        created["resource_changes"][0]["change"]["actions"] = ["update"]
        self.blocked(created)

    def test_existing_rds_update_or_delete_never_passes(self):
        for actions in (("update",), ("create",), ("delete",)):
            self.blocked(plan(
                *actions, address="aws_db_instance.postgres",
                type_name="aws_db_instance", name="postgres",
            ))

    def test_signing_key_and_history_modifications_denied(self):
        for type_name, name in [
            ("aws_secretsmanager_secret", "pki_signer"),
            ("aws_s3_bucket", "history"),
            ("aws_ecs_service", "certificate_engine"),
        ]:
            self.blocked(plan(
                "update", address=f"{type_name}.{name}",
                type_name=type_name, name=name,
            ))

    def test_detects_unexpected_existing_resource_drift(self):
        payload = plan("no-op")
        payload["resource_drift"] = [{
            "address": "aws_db_instance.postgres",
            "change": {"actions": ["update"]},
        }]
        self.blocked(payload)

    def test_unknown_or_duplicate_records_fail(self):
        self.blocked({"resource_changes": [], "format_version": "99"})
        payload = plan("create")
        payload["resource_changes"].append(payload["resource_changes"][0])
        self.blocked(payload)
        self.blocked(plan("create", type_name="google_compute_instance"))

    def test_valid_json_cli_still_exits_no_go(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "tf-plan.json"
            path.write_text(json.dumps(plan("create")))
            with mock.patch.object(sys, "argv", [
                "terraform_plan_guard.py", "--plan-json", str(path),
            ]):
                self.assertEqual(guard.main(), 3)
