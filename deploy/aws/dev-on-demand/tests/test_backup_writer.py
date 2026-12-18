"""Synthetic backup producer tests: in-memory AWS, no Docker, no S3 writes."""
import datetime as dt
import hashlib
import importlib.util
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
spec = importlib.util.spec_from_file_location("backup_writer", ROOT / "scripts" / "backup_writer.py")
assert spec is not None and spec.loader is not None
backup = importlib.util.module_from_spec(spec)
spec.loader.exec_module(backup)

ACCOUNT = "123456789012"
BUCKET = "approved-private-hms-backups"
NOW = dt.datetime(2026, 11, 29, 5, 0, tzinfo=dt.timezone.utc)
NONCE = "a" * 32
PAYLOAD = b"PGDMP" + b"x" * 4000


class FakeDumper:
    def __init__(self):
        self.listed = False
        self.payload = PAYLOAD

    def dump(self, path):
        path.write_bytes(self.payload)

    def list_archive(self, path):
        if not path.read_bytes().startswith(b"PGDMP"):
            raise backup.BackupError("Malformed archive")
        self.listed = True


class FakeAws:
    def __init__(self):
        self.account = ACCOUNT
        self.versioned = True
        self.public_blocked = True
        self.stored = None
        self.head = None
        self.operations = []
        self.corrupt_readback = False
        self.suppress_version = False

    def json(self, *args):
        self.operations.append(tuple(args[:2]))
        if args[:2] == ("sts", "get-caller-identity"):
            return {"Account": self.account}
        if args[:2] == ("s3api", "get-bucket-location"):
            return {"LocationConstraint": "ap-southeast-2"}
        if args[:2] == ("s3api", "get-bucket-versioning"):
            return {"Status": "Enabled" if self.versioned else "Suspended"}
        if args[:2] == ("s3api", "get-public-access-block"):
            names = ("BlockPublicAcls", "IgnorePublicAcls", "BlockPublicPolicy", "RestrictPublicBuckets")
            return {"PublicAccessBlockConfiguration": {n: self.public_blocked for n in names}}
        if args[:2] == ("s3api", "head-object"):
            return self.head
        raise AssertionError("Unexpected AWS API call: " + str(args))

    def put(self, bucket, key, account, path, digest):
        self.operations.append(("s3api", "put-object"))
        self.stored = path.read_bytes()
        self.head = {
            "ContentLength": len(self.stored),
            "VersionId": "v-123456",
            "ServerSideEncryption": "AES256",
            "Metadata": {"sha256": digest},
        }
        return {"VersionId": None if self.suppress_version else "v-123456"}

    def download(self, bucket, key, version, account, path):
        self.operations.append(("s3api", "get-object"))
        path.write_bytes(b"corrupted" if self.corrupt_readback else self.stored)


class BackupWriterTests(unittest.TestCase):
    def do_backup(self, aws=None, dumper=None):
        with tempfile.TemporaryDirectory() as temp:
            return backup.write_verified_backup(
                aws or FakeAws(), dumper or FakeDumper(),
                account=ACCOUNT, bucket=BUCKET, data_dir=Path(temp),
                now=NOW, nonce=NONCE,
            )

    def test_synthetic_roundtrip_and_no_shutdown_claim(self):
        aws = FakeAws()
        dumper = FakeDumper()
        result = self.do_backup(aws, dumper)
        self.assertTrue(dumper.listed)
        self.assertEqual(result["sha256"], hashlib.sha256(PAYLOAD).hexdigest())
        self.assertTrue(result["exact_s3_version_readback_passed"])
        self.assertFalse(result["restored_to_isolated_db"])
        self.assertFalse(result["sufficient_to_stop_ec2"])
        self.assertIn(("s3api", "put-object"), aws.operations)
        self.assertIn(("s3api", "get-object"), aws.operations)

    def test_no_write_when_wrong_aws_account(self):
        aws = FakeAws()
        aws.account = "000000000000"
        with self.assertRaises(backup.BackupError):
            self.do_backup(aws)
        self.assertNotIn(("s3api", "put-object"), aws.operations)

    def test_no_write_when_versioning_disabled(self):
        aws = FakeAws()
        aws.versioned = False
        with self.assertRaises(backup.BackupError):
            self.do_backup(aws)
        self.assertNotIn(("s3api", "put-object"), aws.operations)

    def test_no_write_when_public_access_not_blocked(self):
        aws = FakeAws()
        aws.public_blocked = False
        with self.assertRaises(backup.BackupError):
            self.do_backup(aws)
        self.assertNotIn(("s3api", "put-object"), aws.operations)

    def test_no_write_on_invalid_pg_archive(self):
        aws = FakeAws()
        dumper = FakeDumper()
        dumper.payload = b"broken" * 2000
        with self.assertRaises(backup.BackupError):
            self.do_backup(aws, dumper)
        self.assertNotIn(("s3api", "put-object"), aws.operations)

    def test_missing_s3_version_fails_closed(self):
        aws = FakeAws()
        aws.suppress_version = True
        with self.assertRaises(backup.BackupError):
            self.do_backup(aws)

    def test_corrupt_s3_readback_fails_closed(self):
        aws = FakeAws()
        aws.corrupt_readback = True
        with self.assertRaises(backup.verify_s3_backup.BackupVerificationError):
            self.do_backup(aws)

    def test_empty_archive_does_not_upload(self):
        aws = FakeAws()
        dumper = FakeDumper()
        dumper.payload = b""
        with self.assertRaises(backup.BackupError):
            self.do_backup(aws, dumper)
        self.assertNotIn(("s3api", "put-object"), aws.operations)


if __name__ == "__main__":
    unittest.main()
