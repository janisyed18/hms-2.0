"""Isolated restore drill tests: fake Docker, no AWS or container actions."""
import importlib.util
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("hms_restore_drill", HERE / "scripts" / "restore_drill.py")
assert spec is not None and spec.loader is not None
drill = importlib.util.module_from_spec(spec)
spec.loader.exec_module(drill)
IMAGE = "registry.invalid/postgres@sha256:" + "a" * 64
CID = "f" * 64


class FakeDocker:
    def __init__(self):
        self.calls = []
        self.fail = ""
        self.table_count = 18
        self.row_counts = {"assets": 7, "inspections": 4}
        self.engine_version = "psql (PostgreSQL) 16.7"

    def start(self, image):
        self.calls.append("start")
        if self.fail == "start":
            raise drill.RestoreError("start")
        return CID

    def ready(self, cid):
        self.calls.append("ready")
        return self.fail != "ready"

    def version(self, cid):
        self.calls.append("version")
        return self.engine_version

    def restore(self, cid, archive):
        self.calls.append("restore")
        if self.fail == "restore":
            raise drill.RestoreError("restore")

    def public_tables(self, cid):
        self.calls.append("public_tables")
        return self.table_count

    def public_table_row_counts(self, cid):
        self.calls.append("public_table_row_counts")
        return dict(self.row_counts)

    def remove(self, cid):
        self.calls.append("remove")
        if self.fail == "remove":
            raise drill.RestoreError("remove")


class RestoreDrillTests(unittest.TestCase):
    def exercise(self, fake, image=IMAGE, payload=b"PGDMP" + b"x" * 4000,
                 expected_counts=None):
        with tempfile.TemporaryDirectory() as tmp:
            archive = Path(tmp) / "postgres.dump"
            archive.write_bytes(payload)
            return drill.rehearse(
                fake, image, archive, expected_counts=expected_counts,
            )

    def test_restore_completes_and_destroys_temporary_container(self):
        docker = FakeDocker()
        result = self.exercise(docker)
        self.assertTrue(result["local_restore_drill_passed"])
        self.assertEqual(result["public_table_count"], 18)
        self.assertFalse(result["authenticated_shutdown_evidence"])
        self.assertEqual(docker.calls, ["start", "ready", "version", "restore",
                                        "public_tables", "remove"])

    def test_every_failure_after_start_cleans_up(self):
        for step in ("ready", "restore"):
            docker = FakeDocker()
            docker.fail = step
            with self.assertRaises(drill.RestoreError):
                self.exercise(docker)
            self.assertEqual(docker.calls[-1], "remove")

    def test_unexpected_pg_major_fails_and_cleans_up(self):
        docker = FakeDocker()
        docker.engine_version = "psql (PostgreSQL) 17.2"
        with self.assertRaises(drill.RestoreError):
            self.exercise(docker)
        self.assertEqual(docker.calls[-1], "remove")

    def test_exact_source_counts_are_checked_before_success(self):
        fake = FakeDocker()
        fake.table_count = 2
        expected = {"schema": 1, "tables": dict(fake.row_counts)}
        result = self.exercise(fake, expected_counts=expected)
        self.assertTrue(result["source_manifest_row_counts_match"])
        self.assertEqual(len(result["row_counts_sha256"]), 64)
        self.assertFalse(result["authenticated_shutdown_evidence"])
        self.assertFalse(result["sufficient_to_stop_ec2"])
        self.assertEqual(fake.calls[-2:],
                         ["public_table_row_counts", "remove"])

    def test_wrong_source_count_cannot_pass_restore(self):
        fake = FakeDocker()
        fake.table_count = 2
        expected = {"schema": 1, "tables": {"assets": 8, "inspections": 4}}
        with self.assertRaises(drill.RestoreError):
            self.exercise(fake, expected_counts=expected)
        self.assertEqual(fake.calls[-1], "remove")

    def test_unknown_source_manifest_fails_before_docker(self):
        for invalid in ({"schema": 1, "tables": {"x": True}},
                        {"schema": 1, "tables": {}},
                        {"schema": 1, "tables": {"a;DROP": 0}},
                        {"schema": 2, "tables": {"assets": 1}}):
            fake = FakeDocker()
            with self.assertRaises(drill.RestoreError):
                self.exercise(fake, expected_counts=invalid)
            self.assertEqual(fake.calls, [])

    def test_empty_schema_fails_and_cleans_up(self):
        docker = FakeDocker()
        docker.table_count = 0
        with self.assertRaises(drill.RestoreError):
            self.exercise(docker)
        self.assertEqual(docker.calls[-1], "remove")

    def test_failure_to_remove_container_causes_failure(self):
        docker = FakeDocker()
        docker.fail = "remove"
        with self.assertRaises(drill.RestoreError):
            self.exercise(docker)

    def test_invalid_archive_or_image_never_starts_docker(self):
        for image, payload in ((IMAGE, b"corrupted" * 500),
                               ("postgres:16", b"PGDMP" + b"x" * 4000)):
            docker = FakeDocker()
            with self.assertRaises(drill.RestoreError):
                self.exercise(docker, image=image, payload=payload)
            self.assertEqual(docker.calls, [])

    def test_container_never_gets_network_or_persistent_database_volume(self):
        args = drill.container_args("hms-dev-restore-" + "a" * 20, IMAGE)
        self.assertIn("none", args)
        self.assertIn("--network", args)
        self.assertIn("--read-only", args)
        self.assertIn("--rm", args)
        self.assertIn("--user", args)
        self.assertIn("--tmpfs", args)
        self.assertNotIn("--publish", args)
        self.assertNotIn("-p", args)
        self.assertNotIn("-v", args)
        self.assertNotIn("--volume", args)
        self.assertNotIn("--mount", args)


if __name__ == "__main__":
    unittest.main()
