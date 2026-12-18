"""Host fence atomic state-change tests; no AWS or Docker."""
import importlib.util
import os
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "hms_write_fence", HERE / "scripts" / "set_write_fence.py"
)
assert spec and spec.loader
gate = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gate)


class FenceControlTests(unittest.TestCase):
    def test_block_initialization_and_explicit_resume(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp) / "maintenance"
            directory.mkdir()
            gate.set_state(directory, "blocked", owner_uid=os.getuid())
            self.assertEqual((directory / "state").read_bytes(), b"blocked\n")
            gate.set_state(directory, "open", owner_uid=os.getuid())
            self.assertEqual((directory / "state").read_bytes(), b"open\n")
            gate.set_state(directory, "blocked", owner_uid=os.getuid())
            self.assertEqual((directory / "state").read_bytes(), b"blocked\n")
            self.assertEqual(list(directory.iterdir()), [directory / "state"])

    def test_initial_state_cannot_be_open(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(gate.FenceError):
                gate.set_state(Path(tmp), "open", owner_uid=os.getuid())

    def test_unknown_marker_contents_refuse_replacement(self):
        with tempfile.TemporaryDirectory() as tmp:
            marker = Path(tmp) / "state"
            marker.write_bytes(b"corrupted\n")
            with self.assertRaises(gate.FenceError):
                gate.set_state(Path(tmp), "blocked", owner_uid=os.getuid())
            self.assertEqual(marker.read_bytes(), b"corrupted\n")

    def test_marker_symlink_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            target = directory / "safe"
            target.write_bytes(b"blocked\n")
            (directory / "state").symlink_to(target)
            with self.assertRaises(gate.FenceError):
                gate.set_state(directory, "open", owner_uid=os.getuid())

    def test_writable_directory_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            directory.chmod(0o777)
            try:
                with self.assertRaises(gate.FenceError):
                    gate.set_state(directory, "blocked", owner_uid=os.getuid())
            finally:
                directory.chmod(0o700)

    def test_wrong_owner_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(gate.FenceError):
                gate.set_state(Path(tmp), "blocked", owner_uid=os.getuid() + 1)
