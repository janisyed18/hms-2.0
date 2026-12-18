"""Tests for shutdown evidence checks. No AWS/EC2/Docker access required."""
import datetime as dt
import importlib.util
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "admission", ROOT / "scripts" / "shutdown_admission.py"
)
assert spec is not None and spec.loader is not None
gate = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gate)

NOW = dt.datetime(2026, 11, 29, 5, 0, tzinfo=dt.timezone.utc)
INSTANCE = "i-0123456789abcdef0"
ACCOUNT = "123456789012"


def moment(seconds=0, days=0):
    return (NOW - dt.timedelta(seconds=seconds, days=days)).isoformat()


def valid_report():
    return {
        "schema": 1,
        "instance_id": INSTANCE,
        "account_id": ACCOUNT,
        "region": "ap-southeast-2",
        "observed_at": moment(10),
        "quiescence": {
            "drained_at": moment(100),
            **{name: True for name in gate.REQUIRED_TRUE},
            **{name: 0 for name in gate.REQUIRED_ZERO},
        },
        "backup": {
            "account_id": ACCOUNT, "region": "ap-southeast-2",
            "s3_key": "hms/dev-on-demand/backups/2026-11-29/postgres.dump",
            "s3_bucket": "private-synthetic-backups",
            "version_id": "3Hl57dY9",
            "bytes": 65536,
            "sha256": "a" * 64,
            "s3_head_metadata_sha256": "a" * 64,
            "s3_get_checksum_verified": True,
            "s3_encryption": "AES256",
            "pg_restore_list_passed": True,
            "dump_completed_at": moment(70),
            "s3_verified_at": moment(20),
            "restore_drill_passed": True,
            "restore_drill_ref": "restore-drill-20261122",
            "restore_drill_at": moment(days=7),
        },
    }


class ShutdownAdmissionTests(unittest.TestCase):
    def reject(self, report):
        with self.assertRaises(gate.AdmissionError):
            gate.validate(report, instance_id=INSTANCE, account_id=ACCOUNT, now=NOW)

    def test_structurally_consistent_report(self):
        gate.validate(valid_report(), instance_id=INSTANCE, account_id=ACCOUNT, now=NOW)

    def test_missing_nonzero_and_boolean_counters_fail(self):
        for name in gate.REQUIRED_ZERO:
            for action in ("missing", "one", "boolean"):
                report = valid_report()
                if action == "missing":
                    report["quiescence"].pop(name)
                else:
                    report["quiescence"][name] = 1 if action == "one" else False
                self.reject(report)

    def test_missing_quiescence_flags_fail(self):
        for name in gate.REQUIRED_TRUE:
            report = valid_report()
            report["quiescence"][name] = False
            self.reject(report)

    def test_wrong_account_instance_and_region_fail(self):
        for field, value in (
            ("account_id", "000000000000"),
            ("instance_id", "i-00000000000000000"),
            ("region", "us-east-1"),
        ):
            report = valid_report()
            report[field] = value
            self.reject(report)

    def test_stale_and_future_report_fail(self):
        for age in (301, -31):
            report = valid_report()
            report["observed_at"] = moment(age)
            self.reject(report)

    def test_dump_before_drain_fails(self):
        report = valid_report()
        report["backup"]["dump_completed_at"] = moment(101)
        self.reject(report)

    def test_unversioned_s3_object_fails(self):
        report = valid_report()
        report["backup"]["version_id"] = "null"
        self.reject(report)

    def test_backup_checksum_mismatch_fails(self):
        report = valid_report()
        report["backup"]["s3_head_metadata_sha256"] = "b" * 64
        self.reject(report)

    def test_remote_verification_missing_fails(self):
        report = valid_report()
        report["backup"]["s3_get_checksum_verified"] = False
        self.reject(report)

    def test_restore_drill_missing_or_expired_fails(self):
        report = valid_report()
        report["backup"]["restore_drill_passed"] = False
        self.reject(report)
        report = valid_report()
        report["backup"]["restore_drill_at"] = moment(days=31)
        self.reject(report)

    def test_no_aws_stop_action_is_exposed(self):
        self.assertFalse(hasattr(gate, "stop_instance"))
        self.assertFalse(hasattr(gate, "aws_stop_instance"))

    def test_even_consistent_json_cannot_exit_success(self):
        import json
        import tempfile
        from unittest import mock
        from pathlib import Path

        with tempfile.TemporaryDirectory() as temp:
            file = Path(temp) / "evidence.json"
            file.write_text(json.dumps(valid_report()))
            with mock.patch.object(gate.sys, "argv", [
                "shutdown_admission.py",
                "--evidence", str(file),
                "--instance-id", INSTANCE,
                "--expected-account", ACCOUNT,
            ]), mock.patch.object(gate.dt, "datetime", wraps=dt.datetime) as clock:
                clock.now.return_value = NOW
                self.assertEqual(gate.main(), 3)


if __name__ == "__main__":
    unittest.main()
