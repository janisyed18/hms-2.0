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
from pathlib import Path
from typing import Any, Callable

import preflight

COMPOSE = Path(__file__).resolve().parents[1] / "compose.yml"
NAME = re.compile(r"^[a-z_][a-z0-9_]{0,62}$")
QUERY = ("SELECT table_name FROM information_schema.tables "
         "WHERE table_schema='public' AND table_type='BASE TABLE' "
         "ORDER BY table_name")


class ManifestError(ValueError):
    pass


def require(ok: bool, error: str) -> None:
    if not ok:
        raise ManifestError(error)


def count_public_tables(sql: Callable[[str], str]) -> dict[str, int]:
    names = sql(QUERY).splitlines()
    require(0 < len(names) <= 256 and len(set(names)) == len(names),
            "Invalid public table list")
    require(all(bool(NAME.fullmatch(n)) for n in names),
            "Unreviewed PostgreSQL table identifier")
    counts: dict[str, int] = {}
    for name in names:
        # SQL names are sanitized to conventional identifiers, no interpolation
        # of untrusted row contents or administrator-supplied SQL permitted.
        value = sql('SELECT count(*) FROM public."' + name + '"')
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
            "-d", "hms", "-At", "-v", "ON_ERROR_STOP=1", "-c",
        ]

    def query(self, sql: str) -> str:
        try:
            result = subprocess.run(
                self.base + [sql],
                check=True, capture_output=True, text=True, timeout=60,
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
    fd = -1
    try:
        fd = os.open(destination,
                     os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                     0o600)
        os.write(fd, payload)
        os.fsync(fd)
    finally:
        if fd >= 0:
            os.close(fd)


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
