"""Pure Docker compose-state shutdown probe regression tests (no Docker daemon)."""
import importlib.util
import json
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "docker_shutdown_probe", ROOT / "scripts" / "docker_shutdown_probe.py"
)
assert spec and spec.loader
probe = importlib.util.module_from_spec(spec)
spec.loader.exec_module(probe)


def item(service: str, state: str, health: str = "") -> dict:
    return {"Name": "hms-on-demand-" + service + "-1", "Project": "hms-on-demand",
            "Service": service, "State": state, "Health": health}


def safe_inventory() -> list[dict]:
    return [
        item("postgres", "running", "healthy"),
        item("redis", "running", "healthy"),
        item("api", "exited"),
        item("proxy", "exited"),
        item("worker", "exited"),
        item("beat", "exited"),
        item("migrate", "exited"),
    ]


class ProbeTests(unittest.TestCase):
    def test_json_lines_and_array_are_supported(self):
        records = safe_inventory()
        for raw in (
            "\n".join(json.dumps(r) for r in records),
            json.dumps(records),
        ):
            result = probe.verify_local_stop_barrier(probe.parse_ps(raw))
            self.assertTrue(result["application_containers_inactive"])
            self.assertFalse(result["sufficient_to_stop_ec2"])
            self.assertIn("active_signing_jobs", result["not_proven"])

    def test_running_workload_always_blocks(self):
        for service in probe.WANTED_STOPPED:
            records = safe_inventory()
            for record in records:
                if record["Service"] == service:
                    record["State"] = "running"
            with self.assertRaises(probe.ProbeError):
                probe.verify_local_stop_barrier(probe.parse_ps(json.dumps(records)))

    def test_database_missing_or_unhealthy_blocks(self):
        for service in probe.WANTED_HEALTHY:
            records = [r for r in safe_inventory() if r["Service"] != service]
            with self.assertRaises(probe.ProbeError):
                probe.verify_local_stop_barrier(probe.parse_ps(json.dumps(records)))
            records = safe_inventory()
            for r in records:
                if r["Service"] == service:
                    r["Health"] = "unhealthy"
            with self.assertRaises(probe.ProbeError):
                probe.verify_local_stop_barrier(probe.parse_ps(json.dumps(records)))

    def test_duplicate_service_rejected(self):
        records = safe_inventory() + [item("worker", "exited")]
        with self.assertRaises(probe.ProbeError):
            probe.parse_ps(json.dumps(records))

    def test_unknown_service_or_project_rejected(self):
        for wrong in (item("attacker", "exited"),
                      {**item("postgres", "running", "healthy"), "Project": "other"}):
            with self.assertRaises(probe.ProbeError):
                probe.parse_ps(json.dumps(safe_inventory() + [wrong]))

    def test_no_project_inventory_is_not_healthy(self):
        for raw in ("", "[]", "not-json"):
            with self.assertRaises(probe.ProbeError):
                probe.parse_ps(raw)

    def test_absent_optional_worker_is_not_proof_of_queue_drain(self):
        records = [r for r in safe_inventory() if r["Service"] != "worker"]
        result = probe.verify_local_stop_barrier(probe.parse_ps(json.dumps(records)))
        self.assertIn("redis_broker_pending", result["not_proven"])
        self.assertFalse(result["sufficient_to_stop_ec2"])

    def test_never_exposes_stop_aws_operation(self):
        self.assertFalse(hasattr(probe, "stop_instance"))
        self.assertFalse(hasattr(probe, "drain_celery"))


if __name__ == "__main__":
    unittest.main()
