#!/usr/bin/env python3
"""Read-only host-side Docker Compose state check; never authorizes shutdown.

This verifies only local container state. It cannot attest to the Redis queue,
notification outbox, signing-engine activity, external ingress, DB write
fencing, off-host backup, or SSM authentication. Those MUST be checked by
independent trusted providers before any StopInstances permission is granted.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

PROJECT = "hms-on-demand"
STOPPED = {"exited"}
WANTED_STOPPED = {"api", "proxy", "worker", "beat", "migrate"}
WANTED_HEALTHY = {"postgres", "redis"}
APP_COMPOSE = Path(__file__).resolve().parents[1] / "compose.yml"


class ProbeError(ValueError):
    pass


def require(valid: bool, reason: str) -> None:
    if not valid:
        raise ProbeError(reason)


def parse_ps(raw: str) -> dict[str, dict[str, Any]]:
    require(bool(raw.strip()), "Docker Compose returned no service inventory")
    try:
        raw_obj = json.loads(raw)
        items = raw_obj if isinstance(raw_obj, list) else [raw_obj]
    except json.JSONDecodeError:
        try:
            items = [json.loads(line) for line in raw.splitlines() if line.strip()]
        except json.JSONDecodeError as exc:
            raise ProbeError("Invalid Docker Compose ps output") from exc
    require(isinstance(items, list) and bool(items), "No container inventory")
    by_service: dict[str, dict[str, Any]] = {}
    for item in items:
        require(isinstance(item, dict), "Malformed Docker container")
        name = item.get("Name")
        service = item.get("Service")
        project = item.get("Project")
        require(isinstance(service, str) and
                service in WANTED_STOPPED | WANTED_HEALTHY,
                "Unknown Docker Compose service")
        require(project == PROJECT and isinstance(name, str) and
                name.startswith(PROJECT + "-"),
                "Unexpected Compose project/container")
        require(service not in by_service, "Multiple containers per service require review")
        by_service[service] = item
    return by_service


def verify_local_stop_barrier(by_service: dict[str, dict[str, Any]]) -> dict[str, Any]:
    for service in WANTED_HEALTHY:
        container = by_service.get(service)
        require(isinstance(container, dict), "Required data service is absent")
        require(container.get("State") == "running" and
                container.get("Health") == "healthy",
                "Data service is not healthy: " + service)
    for service in WANTED_STOPPED:
        container = by_service.get(service)
        if container is not None:
            require(container.get("State") in STOPPED,
                    "Application/worker/migration still active: " + service)
    return {
        "compose_project": PROJECT,
        "application_containers_inactive": True,
        "database_and_redis_running": True,
        "not_proven": [
            "external_writes_blocked", "active_signing_jobs",
            "redis_broker_pending", "notification_outbox_pending",
            "live_api_inflight_requests", "redis_aof_fsynced",
            "backup_verified", "restore_verified", "exclusive_lease",
        ],
        "sufficient_to_stop_ec2": False,
    }


def run_ps(images_file: Path) -> str:
    require(images_file.is_absolute() and images_file.is_file() and
            not images_file.is_symlink(), "Explicit private image settings are missing")
    try:
        output = subprocess.run([
            "docker", "compose", "--env-file", str(images_file), "-f",
            str(APP_COMPOSE), "--profile", "background", "--profile",
            "release", "ps", "--all", "--format", "json",
        ], check=True, capture_output=True, text=True, timeout=45)
        return output.stdout
    except (OSError, subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
        raise ProbeError("Docker Compose ps failed or timed out") from exc


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--images-file", type=Path, default=Path("/etc/hms-on-demand/images.env"))
    args = parser.parse_args()
    try:
        result = verify_local_stop_barrier(parse_ps(run_ps(args.images_file)))
    except (ProbeError, OSError, TypeError):
        print("BLOCKED: local Docker host is not quiescent", file=sys.stderr)
        return 1
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
