#!/usr/bin/env python3
"""Manually set the on-demand synthetic Dev API write fence, atomically.

Host-only; no Docker, Terraform, SQL, network or AWS calls.
Requires root-owned private directory and explicit operator confirmation.
Must NOT be treated as proof of drained in-flight requests or Celery work.
"""
from __future__ import annotations

import argparse
import os
import secrets
import stat
import sys
from pathlib import Path


class FenceError(ValueError):
    pass


def require(condition: bool, why: str) -> None:
    if not condition:
        raise FenceError(why)


def set_state(directory: Path, mode: str, *, owner_uid: int = 0) -> None:
    require(mode in ("open", "blocked"), "Unsupported fence state")
    require(directory.is_absolute() and directory.is_dir() and
            not directory.is_symlink(), "Maintenance directory invalid")
    info = directory.stat()
    require(info.st_uid == owner_uid and
            stat.S_IMODE(info.st_mode) & 0o022 == 0,
            "Maintenance directory ownership or permissions are unsafe")

    marker = directory / "state"
    if marker.is_symlink():
        raise FenceError("Marker is a symlink")
    if marker.exists():
        require(marker.is_file(), "Marker must be a regular file")
        existing = marker.read_bytes()
        require(existing in (b"open\n", b"blocked\n"),
                "Existing marker has unknown contents")
        require(marker.stat().st_uid == owner_uid and
                stat.S_IMODE(marker.stat().st_mode) & 0o022 == 0,
                "Existing marker ownership or permissions are unsafe")
    else:
        # Initialization can only start in the safe blocked state.
        require(mode == "blocked", "First state must block writes")

    temp = directory / (".state-" + secrets.token_hex(16))
    fd = -1
    try:
        fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        os.write(fd, (mode + "\n").encode("ascii"))
        os.fchmod(fd, 0o644)
        os.fsync(fd)
        os.close(fd)
        fd = -1
        os.replace(temp, marker)
        dirfd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(dirfd)
        finally:
            os.close(dirfd)
    finally:
        if fd >= 0:
            os.close(fd)
        if temp.exists():
            temp.unlink()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    op = parser.add_mutually_exclusive_group(required=True)
    op.add_argument("--block", action="store_true")
    op.add_argument("--open", action="store_true")
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--confirm-synthetic-dev", action="store_true")
    parser.add_argument("--confirm-reviewed-resume", action="store_true")
    parser.add_argument("--directory", type=Path,
                        default=Path("/etc/hms-on-demand/maintenance"))
    args = parser.parse_args()

    if not args.execute or not args.confirm_synthetic_dev:
        print("BLOCKED: explicit synthetic Dev execution confirmation required",
              file=sys.stderr)
        return 2
    if args.open and not args.confirm_reviewed_resume:
        print("BLOCKED: restoring writes requires separate review and confirmation",
              file=sys.stderr)
        return 2
    try:
        set_state(args.directory, "open" if args.open else "blocked")
    except (FenceError, OSError):
        print("BLOCKED: maintenance write fence could not be updated safely",
              file=sys.stderr)
        return 1
    print("Synthetic Dev HTTP write fence set to " +
          ("OPEN" if args.open else "BLOCKED") +
          ". In-flight jobs, signer, and backup remain unverified.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
