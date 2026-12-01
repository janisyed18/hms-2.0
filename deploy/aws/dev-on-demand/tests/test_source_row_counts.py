"""Unit checks for synthetic table-count manifests; no PostgreSQL or AWS."""
import importlib.util
import json
import os
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "source_row_counts", HERE / "scripts" / "source_row_counts.py"
)
assert spec and spec.loader
import sys
sys.path.insert(0, str(HERE / "scripts"))
source = importlib.util.module_from_spec(spec)
spec.loader.exec_module(source)


class SourceManifestTests(unittest.TestCase):
    def test_collects_actual_table_row_counts(self):
        def sql(query):
            self.assertEqual(query, source.SNAPSHOT_SQL)
            return "assets|24\ninspections|0\nnotifications|9"
        counts = source.count_public_tables(sql)
        self.assertEqual(counts, {
            "assets": 24, "inspections": 0, "notifications": 9,
        })

    def test_refuses_unknown_or_dangerous_identifiers(self):
        for raw in ("", "assets|1\nassets|2", "assets;DROP TABLE|1",
                    "BadCase|1", "foo|1\nother-name|1", "a" * 64 + "|0",
                    "assets|1|extra", "COMMAND", "COMMIT",
                    "a|1\n" * 257):
            with self.assertRaises(source.ManifestError):
                source.count_public_tables(lambda _: raw)

    def test_refuses_invalid_row_count(self):
        for value in ("-1", "3.5", "not-a-number", "18446744073709551616"):
            with self.assertRaises(source.ManifestError):
                source.count_public_tables(
                    lambda _query: "assets|" + value
                )

    def test_query_uses_one_read_only_repeatable_read_snapshot(self):
        script = source.SNAPSHOT_SQL
        self.assertIn("REPEATABLE READ READ ONLY", script)
        self.assertIn(r"\gexec", script)
        self.assertIn("COMMIT;", script)
        self.assertIn("information_schema.tables", script)

    def test_single_query_failure_never_becomes_partial_manifest(self):
        def missing(_script):
            raise source.ManifestError("Postgres offline")
        with self.assertRaises(source.ManifestError):
            source.count_public_tables(missing)

    def test_single_psql_session_receives_full_read_only_script(self):
        from unittest import mock

        obj = source.ComposeSource(Path("/tmp/reviewed-images.env"))
        with mock.patch.object(source.subprocess, "run") as execute:
            execute.return_value.stdout = "assets|2\ninspections|5\n"
            self.assertEqual(source.count_public_tables(obj.query), {
                "assets": 2, "inspections": 5,
            })
        execute.assert_called_once()
        command = execute.call_args.args[0]
        self.assertIn("-f", command)
        self.assertEqual(command[-1], "-")
        self.assertNotIn("-c", command)
        self.assertEqual(execute.call_args.kwargs["input"],
                         source.SNAPSHOT_SQL)

    def test_failed_file_write_never_publishes_a_partial_manifest(self):
        from unittest import mock

        with tempfile.TemporaryDirectory() as tmp:
            destination = Path(tmp) / "counts.json"
            with mock.patch.object(source.os, "write",
                                   side_effect=OSError("synthetic I/O failure")):
                with self.assertRaises(OSError):
                    source.record({"schema": 1, "tables": {"assets": 1}},
                                  destination)
            self.assertFalse(destination.exists())
            self.assertEqual(list(Path(tmp).iterdir()), [])

    def test_private_record_is_atomic_exclusive(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "counts.json"
            source.record({"schema": 1, "tables": {"assets": 0}}, path)
            self.assertEqual(json.loads(path.read_text())["tables"]["assets"], 0)
            self.assertEqual(os.stat(path).st_mode & 0o077, 0)
            with self.assertRaises(FileExistsError):
                source.record({"schema": 1, "tables": {}}, path)
