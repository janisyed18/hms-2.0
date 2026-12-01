"""Regression gates for the isolated, non-operational on-demand AWS Dev foundation.

Static assertions intentionally fail if somebody makes this first slice capable
of exposing ports or fetching signing secrets. Real Terraform validate is still
required in a future pinned-tool CI job.
"""

from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[3]
BASE = ROOT / "infra" / "terraform" / "envs" / "dev-on-demand"


class OnDemandDevFoundationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.main = (BASE / "main.tf").read_text(encoding="utf-8")
        cls.backend = (BASE / "backend.tf").read_text(encoding="utf-8")
        cls.vars = (BASE / "variables.tf").read_text(encoding="utf-8")

    def test_separate_state_key_and_locking(self):
        self.assertIn('key            = "hms/dev-on-demand/terraform.tfstate"', self.backend)
        self.assertNotIn('key            = "hms/dev/terraform.tfstate"', self.backend)
        self.assertIn('dynamodb_table = "hms-dev-terraform-locks"', self.backend)
        self.assertIn('encrypt        = true', self.backend)

    def test_no_public_ssh_database_redis_grpc_or_api_ingress(self):
        self.assertIn('com.amazonaws.global.cloudfront.origin-facing', self.main)
        self.assertIn('prefix_list_ids = [data.aws_ec2_managed_prefix_list.cloudfront.id]', self.main)
        self.assertIn('from_port       = 443', self.main)
        for banned in ('from_port   = 22', 'from_port   = 5432',
                       'from_port   = 6379', 'from_port   = 50051',
                       'from_port   = 8000', 'cidr_blocks = ["0.0.0.0/0"]\n    description'):
            self.assertNotIn(banned, self.main)

    def test_protected_encrypted_persistent_storage(self):
        self.assertIn('volume_type           = "gp3"', self.main)
        self.assertIn('encrypted             = true', self.main)
        self.assertIn('resource "aws_ebs_volume" "data"', self.main)
        self.assertGreaterEqual(self.main.count("prevent_destroy = true"), 2)
        self.assertRegex(self.main, r"(?m)^\s*disable_api_termination\s*=\s*true\s*$")
        self.assertNotRegex(self.main, r"(?m)^\s*user_data\s*=")

    def test_no_secret_value_access_by_instance(self):
        self.assertIn('DenySigningAndOtherSecretValues', self.main)
        self.assertIn('"secretsmanager:GetSecretValue"', self.main)
        self.assertIn('Effect   = "Deny"', self.main)
        self.assertNotIn('Effect   = "Allow"\n        Action   = ["secretsmanager:GetSecretValue"]', self.main)
        self.assertIn('AmazonSSMManagedInstanceCore', self.main)

    def test_isolated_certificate_engine_network_opt_in_only(self):
        old_main = (ROOT / "infra" / "terraform" / "envs" / "dev" / "main.tf").read_text(encoding="utf-8")
        old_vars = (ROOT / "infra" / "terraform" / "envs" / "dev" / "variables.tf").read_text(encoding="utf-8")
        self.assertIn('variable "on_demand_origin_security_group_id"', old_vars)
        self.assertIn('default     = ""', old_vars)
        self.assertIn('for_each = var.on_demand_origin_security_group_id == "" ? []', old_main)
        self.assertIn('security_groups = [ingress.value]', old_main)
        self.assertIn('description     = "Approved on-demand Dev EC2 to dedicated signing engine"', old_main)

    def test_lifecycle_mutex_defaults_to_disabled_and_has_no_stop_role(self):
        source = (BASE / "lifecycle-lock.tf").read_text(encoding="utf-8")
        self.assertIn('variable "enable_lifecycle_lock"', source)
        self.assertIn('default     = false', source)
        self.assertIn('billing_mode                = "PAY_PER_REQUEST"', source)
        self.assertIn('deletion_protection_enabled = true', source)
        self.assertIn('server_side_encryption {', source)
        self.assertIn('prevent_destroy = true', source)
        self.assertNotIn('ttl {', source)
        self.assertNotIn('"ec2:StopInstances"', source)
        self.assertIn('RuntimeState = "unconfigured"', self.main)

    def test_reviewed_account_region_and_ami_required(self):
        self.assertIn('data.aws_caller_identity.current.account_id == var.expected_account_id', self.main)
        self.assertIn('data.aws_subnet.dev.vpc_id == var.vpc_id', self.main)
        self.assertIn('http_tokens                 = "required"', self.main)
        self.assertIn('http_put_response_hop_limit = 1', self.main)
        self.assertIn('cpu_credits = "standard"', self.main)
        self.assertIn('"ap-southeast-2"', self.vars)
        self.assertIn('variable "reviewed_ami_id"', self.vars)


if __name__ == "__main__":
    unittest.main()
