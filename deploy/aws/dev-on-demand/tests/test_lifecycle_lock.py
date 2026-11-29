"""DynamoDB exclusive lifecycle ownership tests. No live AWS credentials."""
import datetime as dt
import importlib.util
import json
import unittest
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("lock", BASE / "scripts" / "lifecycle_lock.py")
assert spec and spec.loader
lock = importlib.util.module_from_spec(spec)
spec.loader.exec_module(lock)

ACCOUNT = "123456789012"
OWNER1 = "a" * 32
OWNER2 = "b" * 32
NOW = dt.datetime(2026, 11, 29, 5, 0, tzinfo=dt.timezone.utc)


class FakeDynamo:
    def __init__(self):
        self.account = ACCOUNT
        self.item = None
        self.fail = None
        self.calls = []

    def call(self, *args):
        self.calls.append(args)
        if self.fail == args[:2]:
            raise lock.LockError("simulated AWS failure")
        if args[:2] == ("sts", "get-caller-identity"):
            return {"Account": self.account}
        if args[:2] == ("dynamodb", "put-item"):
            if self.item is not None:
                raise lock.LockError("conditional write refused")
            item = json.loads(args[args.index("--item") + 1])
            self.item = item
            return {}
        if args[:2] == ("dynamodb", "get-item"):
            assert "--consistent-read" in args
            return {"Item": self.item} if self.item is not None else {}
        if args[:2] == ("dynamodb", "delete-item"):
            incoming = json.loads(args[args.index("--expression-attribute-values") + 1])
            owner = incoming[":owner"]["S"]
            if self.item is None or self.item["Owner"]["S"] != owner:
                raise lock.LockError("conditional delete refused")
            self.item = None
            return {}
        raise AssertionError("Unexpected AWS query " + str(args[:2]))


class LockTests(unittest.TestCase):
    def test_one_owner_acquires_checks_and_releases(self):
        client = FakeDynamo()
        actor = lock.LifecycleMutex(client, ACCOUNT)
        actor.acquire(OWNER1, NOW)
        actor.assert_owned(OWNER1)
        actor.release(OWNER1)
        self.assertIsNone(client.item)
        self.assertEqual([x[:2] for x in client.calls].count(
            ("dynamodb", "delete-item")), 1)

    def test_second_actor_cannot_acquire_occupied_lock(self):
        client = FakeDynamo()
        a = lock.LifecycleMutex(client, ACCOUNT)
        a.acquire(OWNER1, NOW)
        with self.assertRaises(lock.LockError):
            a.acquire(OWNER2, NOW + dt.timedelta(days=100))
        self.assertEqual(client.item["Owner"]["S"], OWNER1)

    def test_wrong_owner_cannot_release(self):
        client = FakeDynamo()
        a = lock.LifecycleMutex(client, ACCOUNT)
        a.acquire(OWNER1, NOW)
        with self.assertRaises(lock.LockError):
            a.release(OWNER2)
        self.assertEqual(client.item["Owner"]["S"], OWNER1)

    def test_conditional_delete_survives_check_to_release_race(self):
        class RacyFake(FakeDynamo):
            def call(self, *args):
                if args[:2] == ("dynamodb", "delete-item"):
                    self.item["Owner"]["S"] = OWNER2
                return super().call(*args)
        client = RacyFake()
        a = lock.LifecycleMutex(client, ACCOUNT)
        a.acquire(OWNER1, NOW)
        with self.assertRaises(lock.LockError):
            a.release(OWNER1)
        self.assertEqual(client.item["Owner"]["S"], OWNER2)

    def test_wrong_account_denies_writes(self):
        client = FakeDynamo()
        client.account = "000000000000"
        with self.assertRaises(lock.LockError):
            lock.LifecycleMutex(client, ACCOUNT).acquire(OWNER1, NOW)
        self.assertIsNone(client.item)

    def test_missing_owner_blocks(self):
        with self.assertRaises(lock.LockError):
            lock.LifecycleMutex(FakeDynamo(), ACCOUNT).assert_owned(OWNER1)

    def test_aws_failure_blocks_lock(self):
        client = FakeDynamo()
        client.fail = ("dynamodb", "put-item")
        with self.assertRaises(lock.LockError):
            lock.LifecycleMutex(client, ACCOUNT).acquire(OWNER1, NOW)

    def test_no_expiry_or_implicit_lock_stealing(self):
        client = FakeDynamo()
        a = lock.LifecycleMutex(client, ACCOUNT)
        a.acquire(OWNER1, NOW)
        self.assertNotIn("ExpiresAt", client.item)
        with self.assertRaises(lock.LockError):
            a.acquire(OWNER2, NOW + dt.timedelta(days=900))

    def test_no_ec2_stop_or_ssm_actions_exist(self):
        self.assertFalse(hasattr(lock, "stop_instance"))
        self.assertFalse(hasattr(lock, "send_ssm_command"))


if __name__ == "__main__":
    unittest.main()
