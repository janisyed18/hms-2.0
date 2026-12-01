"""Synthetic S3 backup verification tests. No network or AWS writes."""
import hashlib
import importlib.util
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "hms_verify_s3", ROOT / "scripts" / "verify_s3_backup.py"
)
assert spec is not None and spec.loader is not None
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)

ACCOUNT = "123456789012"
BUCKET = "hms-private-backups"
KEY = "hms/dev-on-demand/backups/2026-11-29/postgres.dump"
VERSION = "nX4wm-fake-s3-version"
PAYLOAD = b"PGDMP" + b"x" * 4000
DIGEST = hashlib.sha256(PAYLOAD).hexdigest()


class FakeS3:
    def __init__(self):
        self.payload = PAYLOAD
        self.head = {
            "ContentLength": len(PAYLOAD), "VersionId": VERSION,
            "ServerSideEncryption": "AES256", "Metadata": {"sha256": DIGEST},
        }
        self.versioning = {"Status": "Enabled"}
        self.account = ACCOUNT
        self.calls = []

    def json(self, *args):
        self.calls.append(args)
        if args[:2] == ("sts", "get-caller-identity"):
            return {"Account": self.account}
        if args[:2] == ("s3api", "get-bucket-location"):
            return {"LocationConstraint": "ap-southeast-2"}
        if args[:2] == ("s3api", "get-bucket-versioning"):
            return self.versioning
        if args[:2] == ("s3api", "head-object"):
            return self.head
        raise AssertionError("Unexpected AWS call")

    def download(self, bucket, key, version, account, path):
        self.calls.append(("s3api", "get-object"))
        path.write_bytes(self.payload)


class S3BackupTests(unittest.TestCase):
    def check(self, s3=None, **overrides):
        inputs = dict(account=ACCOUNT, bucket=BUCKET, key=KEY,
                      version=VERSION, expected_sha=DIGEST)
        inputs.update(overrides)
        return mod.verify(s3 or FakeS3(), **inputs)

    def assert_blocked(self, s3=None, **overrides):
        with self.assertRaises(mod.BackupVerificationError):
            self.check(s3, **overrides)

    def test_real_bytes_are_hashed_not_just_metadata(self):
        result = self.check()
        self.assertTrue(result["s3_get_checksum_verified"])
        self.assertEqual(result["bytes"], len(PAYLOAD))

    def test_rejects_wrong_aws_account(self):
        s3 = FakeS3()
        s3.account = "000000000000"
        self.assert_blocked(s3)

    def test_rejects_unapproved_prefix(self):
        self.assert_blocked(key="customer-uploads/private.dump")

    def test_rejects_nonversioned_bucket(self):
        s3 = FakeS3()
        s3.versioning = {"Status": "Suspended"}
        self.assert_blocked(s3)

    def test_rejects_wrong_s3_version(self):
        s3 = FakeS3()
        s3.head["VersionId"] = "different"
        self.assert_blocked(s3)

    def test_rejects_unencrypted_object(self):
        s3 = FakeS3()
        del s3.head["ServerSideEncryption"]
        self.assert_blocked(s3)

    def test_rejects_metadata_checksum_mismatch(self):
        s3 = FakeS3()
        s3.head["Metadata"]["sha256"] = "0" * 64
        self.assert_blocked(s3)

    def test_rejects_tampered_backup_bytes(self):
        s3 = FakeS3()
        s3.payload = b"PGDMP" + b"y" * 4000
        self.assert_blocked(s3)

    def test_rejects_truncated_backup(self):
        s3 = FakeS3()
        s3.payload = PAYLOAD[:1000]
        self.assert_blocked(s3)

    def test_invalid_digest_and_owner_are_rejected_before_aws(self):
        self.assert_blocked(expected_sha="wrong")
        self.assert_blocked(account="bogus")


if __name__ == "__main__":
    unittest.main()
