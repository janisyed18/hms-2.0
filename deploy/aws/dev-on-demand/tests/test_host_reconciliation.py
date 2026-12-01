"""AWS identity, SSM and data EBS test matrix; all read-only fake calls."""
import datetime as dt
import importlib.util
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "host_reconciliation", HERE / "scripts" / "host_reconciliation.py"
)
assert spec is not None and spec.loader is not None
import sys
sys.path.insert(0, str(HERE / "scripts"))
gate = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gate)

ACCOUNT = "123456789012"
INSTANCE = "i-0123456789abcdef0"
VOLUME = "vol-0123456789abcdef0"
OWNER = "a" * 32
NOW = dt.datetime(2026, 11, 29, 10, 30, tzinfo=dt.timezone.utc)


class FakeAws:
    def __init__(self):
        self.account = ACCOUNT
        self.lock_owner = OWNER
        self.state = "running"
        self.ssm_online = True
        self.ssm_ping_ago = 10
        self.encrypted = True
        self.volume_attached = True
        self.calls = []

    def call(self, *args):
        op = args[:2]
        self.calls.append(op)
        if op == ("sts", "get-caller-identity"):
            return {"Account": self.account}
        if op == ("dynamodb", "get-item"):
            return {"Item": {"LockName": {"S": "hms-dev-on-demand"},
                             "Owner": {"S": self.lock_owner}}}
        if op == ("ec2", "describe-instances"):
            return {"Reservations": [{"Instances": [{
                "InstanceId": INSTANCE, "State": {"Name": self.state},
                "Architecture": "x86_64", "RootDeviceType": "ebs",
                "InstanceType": "t3a.large",
                "Placement": {"AvailabilityZone": "ap-southeast-2a"},
                "MetadataOptions": {
                    "HttpTokens": "required", "HttpPutResponseHopLimit": 1,
                },
                "Tags": [
                    {"Key": key, "Value": value} for key, value in {
                        "Name": "hms-dev-on-demand", "RuntimeState": "ready",
                        "Environment": "dev-on-demand",
                        "Purpose": "synthetic-dev-only", "ManagedBy": "terraform",
                    }.items()
                ],
                "RootDeviceName": "/dev/xvda",
                "BlockDeviceMappings": [
                    {"DeviceName": "/dev/xvda", "Ebs": {
                        "VolumeId": "vol-aaaaaaaaaaaaaaaaa", "Status": "attached",
                    }},
                    {"DeviceName": "/dev/sdf", "Ebs": {
                        "VolumeId": VOLUME, "Status": "attached",
                    }},
                ],
            }]}]}
        if op == ("ec2", "describe-instance-status"):
            return {"InstanceStatuses": [{
                "InstanceId": INSTANCE, "InstanceStatus": {"Status": "ok"},
                "SystemStatus": {"Status": "ok"},
            }]}
        if op == ("ec2", "describe-volumes"):
            return {"Volumes": [{
                "VolumeId": VOLUME, "Encrypted": self.encrypted,
                "AvailabilityZone": "ap-southeast-2a", "State": "in-use",
                "Attachments": [{
                    "InstanceId": INSTANCE, "Device": "/dev/sdf",
                    "State": "attached" if self.volume_attached else "attaching",
                }],
                "Tags": [{"Key": "DataClass", "Value": "synthetic-only"}],
            }]}
        if op == ("ssm", "describe-instance-information"):
            return {"InstanceInformationList": [{
                "InstanceId": INSTANCE,
                "PingStatus": "Online" if self.ssm_online else "ConnectionLost",
                "ResourceType": "EC2Instance", "PlatformType": "Linux",
                "LastPingDateTime": (NOW - dt.timedelta(
                    seconds=self.ssm_ping_ago
                )).timestamp(),
            }]}
        raise AssertionError("Unexpected AWS action: " + str(op))


class HostReconciliationTests(unittest.TestCase):
    def verify(self, fake):
        return gate.reconcile(
            fake, account=ACCOUNT, instance_id=INSTANCE, lock_owner=OWNER, now=NOW,
        )

    def reject(self, fake):
        with self.assertRaises((gate.ReconciliationError, gate.lifecycle_lock.LockError)):
            self.verify(fake)

    def test_good_inventory_is_observational_not_stop_authority(self):
        fake = FakeAws()
        result = self.verify(fake)
        self.assertTrue(result["ec2_and_ssm_online"])
        self.assertFalse(result["sufficient_to_stop_ec2"])
        self.assertFalse(any(op[0] in ("secretsmanager", "s3") for op in fake.calls))
        self.assertTrue(all(op[1] in (
            "get-caller-identity", "get-item", "describe-instances",
            "describe-instance-status", "describe-volumes",
            "describe-instance-information",
        ) for op in fake.calls))

    def test_other_aws_account_fails_before_ec2(self):
        fake = FakeAws()
        fake.account = "000000000000"
        self.reject(fake)
        self.assertNotIn(("ec2", "describe-instances"), fake.calls)

    def test_foreign_or_missing_lock_fails_before_ec2(self):
        fake = FakeAws()
        fake.lock_owner = "b" * 32
        self.reject(fake)
        self.assertNotIn(("ec2", "describe-instances"), fake.calls)

    def test_host_stopped_fails(self):
        fake = FakeAws()
        fake.state = "stopped"
        self.reject(fake)

    def test_unencrypted_data_volume_fails(self):
        fake = FakeAws()
        fake.encrypted = False
        self.reject(fake)

    def test_detaching_data_volume_fails(self):
        fake = FakeAws()
        fake.volume_attached = False
        self.reject(fake)

    def test_ssm_offline_fails(self):
        fake = FakeAws()
        fake.ssm_online = False
        self.reject(fake)

    def test_stale_or_future_agent_ping_fails(self):
        for seconds in (301, -31):
            fake = FakeAws()
            fake.ssm_ping_ago = seconds
            self.reject(fake)

    def test_lock_changed_during_inventory_fails(self):
        class RacyFake(FakeAws):
            def call(self, *args):
                if args[:2] == ("ssm", "describe-instance-information"):
                    self.lock_owner = "b" * 32
                return super().call(*args)
        self.reject(RacyFake())


if __name__ == "__main__":
    unittest.main()
