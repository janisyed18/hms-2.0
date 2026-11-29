#!/usr/bin/env python3
"""Read-only count manifest from the CURRENT synthetic PostgreSQL host.

Run only after independently blocking all writers and draining Celery/API;
a sampled marker state DOES NOT prove global quiescence. This script reads
public table row counts, stores no row values, and writes owner-only JSON
on encrypted EBS. It is NOT a trusted stop or restore attestation.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import stat
import subprocess
import sys
import uuid
from pathlib import Path
from typing import Any, Callable

import preflight

COMPOSE = Path(__file__).resolve().parents[1] / "compose.yml"
NAME = re.compile(r"^[a-z_][a-z0-9_]{0,62}$")
# psql runs ALL table counts under one MVCC snapshot. The \gexec generated
# SELECT statements run in the SAME read-only repeatable-read transaction;
# independent psql -c calls would not provide a consistent source manifest.
SNAPSHOT_SQL = r"""BEGIN TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY;
SELECT format('SELECT %L, count(*)::bigint FROM %I.%I;',
              table_name, table_schema, table_name)
FROM information_schema.tables
WHERE table_schema = 'public' AND table_type = 'BASE TABLE'
ORDER BY table_name
LIMIT 257
\gexec
COMMIT;
"""


class ManifestError(ValueError):
    pass


def require(ok: bool, error: str) -> None:
    if not ok:
        raise ManifestError(error)


def count_public_tables(sql: Callable[[str], str]) -> dict[str, int]:
    rows = sql(SNAPSHOT_SQL).splitlines()
    require(0 < len(rows) <= 256, "Invalid public table count")
    counts: dict[str, int] = {}
    for row in rows:
        pieces = row.split("|")
        require(len(pieces) == 2, "Invalid snapshot row")
        name, value = pieces
        require(bool(NAME.fullmatch(name)) and name not in counts,
                "Unreviewed or duplicate PostgreSQL table identifier")
        require(bool(re.fullmatch(r"[0-9]{1,20}", value)),
                "PostgreSQL table count is malformed")
        count = int(value)
        require(count <= 2**63 - 1, "PostgreSQL count overflow")
        counts[name] = count
    return counts


class ComposeSource:
    def __init__(self, images: Path) -> None:
        self.base = [
            "docker", "compose", "--env-file", str(images), "-f", str(COMPOSE),
            "exec", "-T", "postgres", "psql", "-X", "-U", "hms",
            "-d", "hms", "-Atq", "-F", "|", "-v", "ON_ERROR_STOP=1",
            "-f", "-",
        ]

    def query(self, sql: str) -> str:
        try:
            result = subprocess.run(
                self.base, input=sql,
                check=True, capture_output=True, text=True, timeout=900,
            )
            return result.stdout.strip()
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired,
                OSError) as exc:
            raise ManifestError("Synthetic PostgreSQL row-count query failed") from exc


def record(manifest: dict[str, Any], destination: Path) -> None:
    require(destination.is_absolute() and not destination.is_symlink(),
            "Absolute private manifest path required")
    payload = json.dumps(manifest, separators=(",", ":"), sort_keys=True).encode()
    require(len(payload) < 32768, "Manifest too large")
    # Publish only a fully written and fsynced file; do not expose a partial
    # JSON manifest to an operator or a concurrent restore rehearsal.
    temp = destination.with_name(
        "." + destination.name + "." + uuid.uuid4().hex + ".tmp"
    )
    fd = -1
    try:
        fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                     0o600)
        offset = 0
        while offset < len(payload):
            written = os.write(fd, payload[offset:])
            require(written > 0, "Manifest write did not progress")
            offset += written
        os.fsync(fd)
        os.close(fd)
        fd = -1
        # An exclusive hardlink publishes the complete file without ever
        # overwriting a previous manifest (including an existing symlink).
        os.link(temp, destination, follow_symlinks=False)
        os.unlink(temp)
        parent_fd = os.open(
            destination.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
        )
        try:
            os.fsync(parent_fd)
        finally:
            os.close(parent_fd)
    finally:
        if fd >= 0:
            os.close(fd)
        if temp.exists():
            temp.unlink()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--confirm-synthetic-only", action="store_true")
    parser.add_argument("--confirm-external-writes-fenced", action="store_true")
    parser.add_argument("--config-dir", type=Path, default=Path("/etc/hms-on-demand"))
    parser.add_argument("--data-dir", type=Path, default=Path("/srv/hms-data"))
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if not (args.confirm_synthetic_only and args.confirm_external_writes_fenced):
        print("BLOCKED: synthetic-only and external-write-fence review required",
              file=sys.stderr)
        return 2
    try:
        preflight.run(
            args.config_dir / "images.env", args.config_dir / "app.env",
            args.config_dir, args.data_dir,
        )
        require(args.data_dir.is_mount(), "Encrypted EBS not mounted")
        marker = args.config_dir / "maintenance" / "state"
        require(marker.is_file() and not marker.is_symlink()
                and marker.read_bytes() == b"blocked\n",
                "HTTP write-fence is not blocked")
        require(args.output.is_absolute()
                and args.output.parent.resolve().is_relative_to(
                    args.data_dir.resolve()
                ), "Manifest must reside on approved encrypted EBS")
        require(args.output.parent.is_dir()
                and not args.output.parent.is_symlink()
                and stat.S_IMODE(args.output.parent.stat().st_mode) & 0o022 == 0,
                "Manifest output directory unsafe")
        counts = count_public_tables(ComposeSource(args.config_dir / "images.env").query)
        record({"schema": 1, "tables": counts}, args.output)
    except (ManifestError, preflight.PreflightError, ValueError, OSError,
            TypeError, UnicodeError):
        print("BLOCKED: source table counts cannot be captured safely",
              file=sys.stderr)
        return 1
    print("Saved owner-only synthetic row-count manifest; provenance "
          "and global quiescence NOT authenticated.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
