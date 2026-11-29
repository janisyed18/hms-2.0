"""Exact synthetic Dev Fargate inventory; fake AWS only, no write operations."""
import importlib.util
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "signer_ecs_inventory", HERE / "scripts" / "signer_ecs_inventory.py"
)
assert spec and spec.loader
probe = importlib.util.module_from_spec(spec)
spec.loader.exec_module(probe)

ACCOUNT = "123456789012"
ARN = f"arn:aws:ecs:ap-southeast-2:{ACCOUNT}:"
CLUSTER = ARN + "cluster/hms-dev"
SERVICE = ARN + "service/hms-dev/hms-dev-certificate-engine"
DEF = ARN + "task-definition/hms-dev-certificate-engine:24"
TASK = ARN + "task/hms-dev/0123456789abcdef0123456789abcdef"


class FakeAws:
    def __init__(self):
        self.account = ACCOUNT
        self.desired = 1
        self.extra_task = False
        self.stopping_task = False
        self.rollout = "COMPLETED"
        self.failed = False
        self.calls = []

    def call(self, *args):
        self.calls.append(args[:2])
        op = args[:2]
        if op == ("sts", "get-caller-identity"):
            return {"Account": self.account}
        if op == ("ecs", "describe-services"):
            return {"services": [{
                "serviceName": "hms-dev-certificate-engine",
                "serviceArn": SERVICE, "clusterArn": CLUSTER,
                "taskDefinition": DEF, "status": "ACTIVE",
                "desiredCount": self.desired, "runningCount": 1,
                "pendingCount": 0,
                "deployments": [{
                    "status": "PRIMARY", "rolloutState": self.rollout,
                    "taskDefinition": DEF, "desiredCount": 1,
                    "runningCount": 1, "pendingCount": 0,
                }],
            }]}
        if op == ("ecs", "list-tasks"):
            flags = dict(zip(args[2::2], args[3::2]))
            if flags.get("--desired-status") == "PENDING":
                return {"taskArns": []}
            if flags.get("--desired-status") == "STOPPED":
                return {"taskArns": [TASK[:-1] + "2"] if self.stopping_task else []}
            if flags.get("--family") and self.extra_task:
                return {"taskArns": [TASK, TASK[:-1] + "1"]}
            return {"taskArns": [TASK]}
        if op == ("ecs", "describe-tasks"):
            if self.stopping_task and len(args) == 7 and args[-1].endswith("2"):
                return {"tasks": [{
                    "taskArn": TASK[:-1] + "2",
                    "lastStatus": "RUNNING",
                }]}
            return {"tasks": [{
                "taskArn": TASK, "clusterArn": CLUSTER,
                "taskDefinitionArn": DEF,
                "group": "service:hms-dev-certificate-engine",
                "lastStatus": "RUNNING", "desiredStatus": "RUNNING",
                "launchType": "FARGATE",
                "containers": [{"name": "certificate-engine",
                                "lastStatus": "RUNNING"}],
            }]}
        raise AssertionError("Unexpected AWS operation: " + str(op))


class SignerInventoryTests(unittest.TestCase):
    def blocked(self, fake):
        with self.assertRaises(probe.SignerInventoryError):
            probe.inventory(fake, ACCOUNT)

    def test_one_stable_approved_signer_task_is_only_an_observation(self):
        fake = FakeAws()
        report = probe.inventory(fake, ACCOUNT)
        self.assertEqual(report["running_signer_task_count"], 1)
        self.assertFalse(report["sufficient_to_stop_ec2"])
        self.assertEqual([x for x in fake.calls if x[0] == "ecs"], [
            ("ecs", "describe-services"),
            ("ecs", "list-tasks"),
            ("ecs", "list-tasks"),
            ("ecs", "list-tasks"),
            ("ecs", "list-tasks"),
            ("ecs", "describe-tasks"),
        ])

    def test_wrong_account_denied_before_ecs(self):
        fake = FakeAws()
        fake.account = "000000000000"
        self.blocked(fake)
        self.assertNotIn(("ecs", "describe-services"), fake.calls)

    def test_zero_desired_or_scaling_blocks(self):
        fake = FakeAws()
        fake.desired = 0
        self.blocked(fake)

    def test_rollout_in_progress_blocks(self):
        fake = FakeAws()
        fake.rollout = "IN_PROGRESS"
        self.blocked(fake)

    def test_untracked_extra_standalone_task_blocks(self):
        fake = FakeAws()
        fake.extra_task = True
        self.blocked(fake)

    def test_transitional_stopped_desired_task_is_not_ignored(self):
        fake = FakeAws()
        fake.stopping_task = True
        self.blocked(fake)

    def test_no_ec2_stop_operation_or_secret_read(self):
        self.assertFalse(hasattr(probe, "stop_instance"))
        fake = FakeAws()
        probe.inventory(fake, ACCOUNT)
        self.assertFalse(any(x[0] in ("ec2", "secretsmanager")
                             for x in fake.calls))
