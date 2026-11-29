"""Unit tests for the no-AWS side-effect instance admission gate."""
import importlib.util
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("hms_instance_gate", HERE / "scripts" / "instance_gate.py")
assert spec is not None and spec.loader is not None
gate = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gate)

ID = "i-0123456789abcdef0"


def good_description():
    return {
        "InstanceId": ID,
        "State": {"Name": "stopped"},
        "Placement": {"AvailabilityZone": "ap-southeast-2a"},
        "InstanceType": "t3a.large",
        "Architecture": "x86_64",
        "RootDeviceType": "ebs",
        "MetadataOptions": {"HttpTokens": "required", "HttpPutResponseHopLimit": 1},
        "EbsOptimized": True,
        "PublicDnsName": "",
        "Tags": [
            {"Key": "RuntimeState", "Value": "ready"},
            {"Key": "Purpose", "Value": "synthetic-dev-only"},
            {"Key": "ManagedBy", "Value": "terraform"},
            {"Key": "Environment", "Value": "dev-on-demand"},
        ],
    }


class InstanceGateTests(unittest.TestCase):
    def test_ready_stopped_instance_allowed(self):
        gate.validate(good_description(), ID)

    def test_unconfigured_instance_refused(self):
        x = good_description()
        x["Tags"][0]["Value"] = "unconfigured"
        with self.assertRaises(gate.GateError):
            gate.validate(x, ID)

    def test_wrong_instance_refused(self):
        with self.assertRaises(gate.GateError):
            gate.validate(good_description(), "i-00000000000000000")

    def test_running_instance_refused(self):
        x = good_description()
        x["State"]["Name"] = "running"
        with self.assertRaises(gate.GateError):
            gate.validate(x, ID)

    def test_wrong_region_refused(self):
        x = good_description()
        x["Placement"]["AvailabilityZone"] = "us-east-1a"
        with self.assertRaises(gate.GateError):
            gate.validate(x, ID)

    def test_unreviewed_size_refused(self):
        x = good_description()
        x["InstanceType"] = "m7i.48xlarge"
        with self.assertRaises(gate.GateError):
            gate.validate(x, ID)

    def test_non_ebs_root_refused(self):
        x = good_description()
        x["RootDeviceType"] = "instance-store"
        with self.assertRaises(gate.GateError):
            gate.validate(x, ID)

    def test_retained_eip_public_dns_is_not_false_positive(self):
        x = good_description()
        x["PublicDnsName"] = "ec2.example.invalid"
        gate.validate(x, ID)

    def test_weak_metadata_refused(self):
        x = good_description()
        x["MetadataOptions"]["HttpTokens"] = "optional"
        with self.assertRaises(gate.GateError):
            gate.validate(x, ID)

    def test_hop_limit_too_high_refused(self):
        x = good_description()
        x["MetadataOptions"]["HttpPutResponseHopLimit"] = 2
        with self.assertRaises(gate.GateError):
            gate.validate(x, ID)

    def test_duplicate_tag_refused(self):
        x = good_description()
        x["Tags"].append({"Key": "RuntimeState", "Value": "ready"})
        with self.assertRaises(gate.GateError):
            gate.validate(x, ID)


if __name__ == "__main__":
    unittest.main()
