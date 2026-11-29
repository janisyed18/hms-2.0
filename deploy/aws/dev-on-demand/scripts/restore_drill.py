#!/usr/bin/env python3
"""Explicit, synthetic-only isolated PostgreSQL 16 restore rehearsal.

Runs a temporary Docker container with --network none, no published ports,
no external DB volume, read-only root and tmpfs PostgreSQL storage. Restores a
custom pg_dump to a NEW database, checks table count, then removes the entire
temporary container. This is NOT an authenticated restore attestation and
does NOT authorize EC2 shutdown.
"""
from __future__ import annotations

import argparse
import json
import re
import stat
import subprocess
import sys
import time
import uuid
from pathlib import Path
from typing import Any

IMAGE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9./:_-]*@sha256:[a-f0-9]{64}$")
CID = re.compile(r"^[a-f0-9]{64}$")
MAX_BYTES = 1024 * 1024 * 1024


class RestoreError(ValueError):
    pass


def require(ok: bool, reason: str) -> None:
    if not ok:
        raise RestoreError(reason)


def container_args(name: str, image: str) -> list[str]:
    require(bool(re.fullmatch(r"hms-dev-restore-[a-f0-9]{20}", name)),
            "Invalid ephemeral restore container name")
    require(bool(IMAGE.fullmatch(image)), "PostgreSQL image must be digest-pinned")
    return [
        "docker", "run", "--detach", "--rm", "--name", name,
        "--network", "none", "--read-only", "--user", "999:999",
        "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
        "--shm-size", "64m",
        "--tmpfs", "/var/lib/postgresql/data:rw,nosuid,uid=999,gid=999,mode=0700,size=805306368",
        "--tmpfs", "/var/run/postgresql:rw,nosuid,uid=999,gid=999,mode=0770,size=16777216",
        "--tmpfs", "/tmp:rw,nosuid,noexec,size=33554432",
        "--env", "POSTGRES_USER=hms", "--env", "POSTGRES_DB=hms",
        "--env", "POSTGRES_HOST_AUTH_METHOD=trust",
        image,
    ]


class DockerRestore:
    def command(self, args: list[str], *, stdin: Any = None,
                timeout: int = 120) -> str:
        try:
            answer = subprocess.run(
                args, stdin=stdin, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                check=True, timeout=timeout,
            )
            return answer.stdout.decode("utf-8", errors="replace").strip()
        except (OSError, subprocess.TimeoutExpired, subprocess.CalledProcessError) as exc:
            # Never show SQL content, credentials, or Docker diagnostics to users.
            raise RestoreError("Isolated PostgreSQL restore command failed") from exc

    def start(self, image: str) -> str:
        name = "hms-dev-restore-" + uuid.uuid4().hex[:20]
        result = self.command(container_args(name, image), timeout=120)
        require(bool(CID.fullmatch(result)), "Docker returned invalid container ID")
        return result

    def ready(self, cid: str) -> bool:
        for _ in range(40):
            try:
                self.command(["docker", "exec", cid, "pg_isready", "-U", "hms",
                              "-d", "hms"], timeout=10)
                return True
            except RestoreError:
                time.sleep(0.5)
        return False

    def version(self, cid: str) -> str:
        return self.command(["docker", "exec", cid, "psql", "--version"], timeout=15)

    def restore(self, cid: str, archive: Path) -> None:
        with archive.open("rb") as stream:
            self.command(["docker", "exec", "-i", cid, "pg_restore", "-U", "hms",
                          "-d", "hms", "--no-owner", "--no-acl",
                          "--exit-on-error"], stdin=stream, timeout=900)

    def public_tables(self, cid: str) -> int:
        value = self.command([
            "docker", "exec", cid, "psql", "-U", "hms", "-d", "hms",
            "-A", "-t", "-c",
            "SELECT count(*) FROM information_schema.tables WHERE table_schema='public' AND table_type='BASE TABLE'",
        ], timeout=30)
        try:
            return int(value)
        except ValueError as exc:
            raise RestoreError("Unable to verify restored schema") from exc

    def remove(self, cid: str) -> None:
        self.command(["docker", "rm", "--force", cid], timeout=60)


def rehearse(docker: Any, image: str, archive: Path) -> dict[str, Any]:
    require(bool(IMAGE.fullmatch(image)), "Digest-pinned image required")
    require(archive.is_file() and not archive.is_symlink(),
            "Regular non-symlink archive required")
    size = archive.stat().st_size
    require(1024 <= size <= MAX_BYTES, "Restore input outside synthetic Dev size limit")
    with archive.open("rb") as stream:
        require(stream.read(5) == b"PGDMP", "Not a custom-format PostgreSQL dump")

    cid = None
    try:
        cid = docker.start(image)
        require(bool(CID.fullmatch(cid)), "Invalid isolated container identity")
        require(docker.ready(cid), "Isolated PostgreSQL was not ready")
        require(bool(re.search(r"psql\s+\(PostgreSQL\)\s+16\.", docker.version(cid))),
                "Restore engine must be PostgreSQL major version 16")
        docker.restore(cid, archive)
        tables = docker.public_tables(cid)
        require(type(tables) is int and tables > 0,
                "Restored database has no verifiable public tables")
        result = {"local_restore_drill_passed": True, "public_table_count": tables,
                  "isolated_network": True, "ephemeral_storage": True,
                  "authenticated_shutdown_evidence": False}
    finally:
        # If cleaning up fails, report failure; never leave a test database
        # mistaken for a fully validated restore.
        if cid is not None:
            docker.remove(cid)
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--confirm-synthetic-only", action="store_true")
    parser.add_argument("--image", required=True, help="Reviewed PostgreSQL 16 image digest")
    parser.add_argument("--archive", type=Path, required=True)
    parser.add_argument("--data-dir", type=Path, default=Path("/srv/hms-data"))
    args = parser.parse_args()
    if not (args.execute and args.confirm_synthetic_only):
        print("BLOCKED: explicit execution and synthetic-data confirmation required",
              file=sys.stderr)
        return 2
    try:
        require(args.data_dir.is_absolute() and args.data_dir.is_mount(),
                "Encrypted EBS staging volume must be mounted")
        require(args.archive.is_absolute() and args.archive.resolve().is_relative_to(
                args.data_dir.resolve()), "Archive must be staged within EBS")
        require(stat.S_IMODE(args.archive.stat().st_mode) & 0o077 == 0,
                "Archive permissions must prohibit group/other access")
        receipt = rehearse(DockerRestore(), args.image, args.archive)
    except (RestoreError, OSError, ValueError, TypeError):
        print("BLOCKED: isolated PostgreSQL restoration was not verified",
              file=sys.stderr)
        return 1
    print(json.dumps(receipt, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
