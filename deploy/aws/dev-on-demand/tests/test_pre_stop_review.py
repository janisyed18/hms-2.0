"""Protected pre-stop review flow; fake AWS only, no EC2/SSM mutations."""
import importlib.util
import sys
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE / "scripts"))
spec = importlib.util.spec_from_file_location(
    "pre_stop_review", HERE / "scripts" / "pre_stop_review.py"
)
assert spec is not None and spec.loader is not None
review = importlib.util.module_from_spec(spec)
spec.loader.exec_module(review)

ARGS = dict(account="123456789012", instance_id="i-0123456789abcdef0",
            lock_owner="a" * 32, bucket="hms-synthetic-private",
            key="hms/dev-on-demand/backups/example.dump", version="abc",
            sha256="f" * 64)


class FakeAws:
    def __init__(self):
        self.calls = []
        self.account = ARGS["account"]

    def call(self, *args):
        self.calls.append(args[:2])
        if args[:2] == ("sts", "get-caller-identity"):
            return {"Account": self.account}
        if args[:2] == ("dynamodb", "get-item"):
            return {"Item": {"LockName": {"S": "hms-dev-on-demand"},
                             "Owner": {"S": ARGS["lock_owner"]}}}
        raise AssertionError("Unknown or destructive AWS call " + str(args[:2]))


class ReviewTests(unittest.TestCase):
    def test_all_observed_checks_still_deny_stop(self):
        aws = FakeAws()
        s3 = object()
        with mock.patch.object(review.host_reconciliation, "reconcile") as host, \
             mock.patch.object(review.signer_ecs_inventory, "inventory") as signer, \
             mock.patch.object(review.verify_s3_backup, "verify") as backup:
            host.return_value = {"ec2_and_ssm_online": True,
                                 "encrypted_synthetic_data_volume": True}
            signer.return_value = {"stable_deployment": True,
                                   "running_signer_task_count": 1}
            backup.return_value = {"s3_get_checksum_verified": True}
            result = review.review(aws, s3, **ARGS)
        self.assertFalse(result["stop_authorized"])
        self.assertFalse(result["sufficient_to_stop_ec2"])
        self.assertIn("independent_business_data_restore_attestation",
                      result["still_required"])
        self.assertEqual(aws.calls, [
            ("sts", "get-caller-identity"), ("dynamodb", "get-item"),
        ])

    def test_incomplete_verified_source_fails_closed(self):
        with mock.patch.object(review.host_reconciliation, "reconcile") as host, \
             mock.patch.object(review.signer_ecs_inventory, "inventory") as signer, \
             mock.patch.object(review.verify_s3_backup, "verify") as backup:
            host.return_value = {"ec2_and_ssm_online": True,
                                 "encrypted_synthetic_data_volume": True}
            signer.return_value = {"stable_deployment": True,
                                   "running_signer_task_count": 1}
            backup.return_value = {"s3_get_checksum_verified": False}
            with self.assertRaises(ValueError):
                review.review(FakeAws(), object(), **ARGS)

    def test_wrong_final_lock_owner_blocks_review(self):
        fake = FakeAws()
        with mock.patch.object(review.host_reconciliation, "reconcile") as host, \
             mock.patch.object(review.signer_ecs_inventory, "inventory") as signer, \
             mock.patch.object(review.verify_s3_backup, "verify") as backup:
            host.return_value = {"ec2_and_ssm_online": True,
                                 "encrypted_synthetic_data_volume": True}
            signer.return_value = {"stable_deployment": True,
                                   "running_signer_task_count": 1}
            backup.return_value = {"s3_get_checksum_verified": True}
            fake.account = "000000000000"
            with self.assertRaises(review.lifecycle_lock.LockError):
                review.review(fake, object(), **ARGS)

    def test_no_stop_or_ssm_command_defined(self):
        self.assertFalse(hasattr(review, "stop_instance"))
        self.assertFalse(hasattr(review, "send_ssm_command"))

    def test_cli_evidence_positive_still_exits_no_go(self):
        from unittest import mock

        with mock.patch.object(review, "review", return_value={
            "stop_authorized": False, "sufficient_to_stop_ec2": False,
        }), mock.patch.object(review.lifecycle_lock, "AwsCli"), \
             mock.patch.object(review.verify_s3_backup, "AwsReadOnly"), \
             mock.patch.object(review.sys, "argv", [
                "pre_stop_review.py",
                "--expected-account", ARGS["account"],
                "--instance-id", ARGS["instance_id"],
                "--lock-owner", ARGS["lock_owner"],
                "--bucket", ARGS["bucket"], "--key", ARGS["key"],
                "--version-id", ARGS["version"],
                "--sha256", ARGS["sha256"],
             ]):
            self.assertEqual(review.main(), 3)
