"""Regression check: prospective on-demand Dev resources use existing Dev cost tag.

This is a repository-only static check, not a Cost Explorer allocation test.
"""
import re
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[4]


def project_tag(terraform: Path) -> str:
    source = terraform.read_text(encoding="utf-8")
    found = re.findall(r'^\s*Project\s*=\s*"([^"]+)"\s*$', source, flags=re.M)
    if len(found) != 1:
        raise AssertionError("Expected exactly one constant Project default tag")
    return found[0]


class TerraformProjectTagsTests(unittest.TestCase):
    def test_dev_and_on_demand_have_same_project_cost_tag(self):
        old = project_tag(REPO / "infra/terraform/envs/dev/main.tf")
        new = project_tag(REPO / "infra/terraform/envs/dev-on-demand/versions.tf")
        self.assertEqual(old, "BAT HMS 2.0")
        self.assertEqual(new, old)
