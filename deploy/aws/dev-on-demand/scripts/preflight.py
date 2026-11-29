#!/usr/bin/env python3
"""Read-only fail-closed config checks for on-demand synthetic HMS Dev.

No commands are executed; no AWS API calls, secrets output, volume formatting,
or docker changes. Host startup/deploy must require all checks to pass.
"""
import argparse
import json
import os
import re
import stat
import sys
from pathlib import Path
from urllib.parse import urlsplit

PIN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9./:_-]*@sha256:[0-9a-f]{64}$")
PRIVATE_KEYS = (
    "AUTH_BEARER_HMAC_SECRET",
    "AUTH_MFA_ENCRYPTION_KEY",
    "AUTH_RECOVERY_CODE_PEPPER",
    "AUTH_PASSWORD_RESET_ENCRYPTION_KEY",
    "SECURITY_EDGE_SHARED_SECRET",
)
PINNED_IMAGES = ("HMS_BACKEND_IMAGE", "HMS_POSTGRES_IMAGE", "HMS_REDIS_IMAGE", "HMS_PROXY_IMAGE")


class PreflightError(ValueError):
    pass


def parse_env(path: Path) -> dict[str, str]:
    if not path.is_file():
        raise PreflightError("Required environment file missing")
    result: dict[str, str] = {}
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if "=" not in line:
            raise PreflightError("Malformed environment setting")
        key, value = line.split("=", 1)
        key = key.strip()
        if not re.fullmatch(r"[A-Z][A-Z0-9_]*", key) or key in result:
            raise PreflightError("Duplicate or invalid environment key")
        # No interpolation, quotes or shell commands in protected files.
        if not value or value != value.strip() or "\x00" in value or "$(" in value or "${" in value:
            raise PreflightError("Missing or unsafe environment value")
        result[key] = value
    return result


def require(condition: bool, why: str) -> None:
    if not condition:
        raise PreflightError(why)


def is_https(value: str) -> bool:
    try:
        p = urlsplit(value)
        return p.scheme == "https" and bool(p.hostname) and not p.username and not p.password
    except ValueError:
        return False


def check_values(images: dict[str, str], app: dict[str, str]) -> None:
    for key in PINNED_IMAGES:
        require(bool(PIN.fullmatch(images.get(key, ""))), f"Unpinned or missing image: {key}")
    required = {
        "DATABASE_URL", "REDIS_URL", "CERTIFICATE_SERVICE_ADDRESS",
        "OBJECT_STORAGE_S3_BUCKET", "HISTORY_OBJECT_STORAGE_S3_BUCKET",
        "PUBLIC_BASE_URL", "AUTH_BROWSER_ALLOWED_ORIGINS",
        "AUTH_BROWSER_STAFF_PUBLIC_URL",
    }
    for key in required:
        require(bool(app.get(key)), f"Missing required deployed setting: {key}")
    fixed = {
        "ENVIRONMENT": "dev",
        "AUTH_MODE": "bearer",
        "AUTH_DEV_HEADERS_ENABLED": "false",
        "AUTH_DEV_ALLOW_ROLE_FALLBACK": "false",
        "AUTH_BROWSER_COOKIE_SECURE": "true",
        "AUTH_BROWSER_LOGIN_ENABLED": "true",
        "OBJECT_STORAGE_BACKEND": "s3",
        "CERTIFICATE_TRUST_ANCHOR_PATH": "/run/hms-pki/root-ca.cert.pem",
        "SECURITY_TRUSTED_PROXY_HOPS": "2",
        "NOTIFICATION_CHANNEL_MODE": "console",
        "ON_DEMAND_WRITE_FENCE_PATH": "/run/hms-maintenance/state",
    }
    for key, value in fixed.items():
        require(app.get(key) == value, f"Unsafe/missing deployed setting: {key}")
    for key in PRIVATE_KEYS:
        value = app.get(key, "")
        require(len(value) >= 32 and not re.search(r"example|change|default|local-only|placeholder", value, re.I),
                f"Missing or placeholder secret: {key}")
    # The internal API activity meter is process-local; multiple Uvicorn
    # processes would cause the loopback probe to undercount work.
    require(not any(app.get(key) for key in
                    ("WEB_CONCURRENCY", "UVICORN_WORKERS", "GUNICORN_CMD_ARGS")),
            "Unexpected multi-process API configuration")
    require(not app.get("CERTIFICATE_TRUST_ANCHOR_PEM"), "Inline trust anchor must not override mounted CA")
    require(app["DATABASE_URL"].startswith("postgresql+asyncpg://") and
            "@postgres:5432/" in app["DATABASE_URL"], "Database must use the private Docker Postgres host")
    require(app["REDIS_URL"].startswith("redis://:") and "@redis:6379/" in app["REDIS_URL"],
            "Redis must use authenticated private Docker Redis")
    engine = app["CERTIFICATE_SERVICE_ADDRESS"]
    require(engine.endswith(":50051") and
            not engine.startswith(("localhost:", "127.0.0.1:", "certificate-engine:")),
            "Certificate engine must be the isolated external service")
    require(is_https(app["PUBLIC_BASE_URL"]) and is_https(app["AUTH_BROWSER_STAFF_PUBLIC_URL"]),
            "Public and staff URLs must use HTTPS")
    try:
        origins = json.loads(app["AUTH_BROWSER_ALLOWED_ORIGINS"])
    except (json.JSONDecodeError, ValueError) as exc:
        raise PreflightError("Invalid exact allowed origins") from exc
    require(isinstance(origins, list) and len(origins) == 2 and
            len(set(origins)) == 2 and all(isinstance(origin, str) and
            is_https(origin) and urlsplit(origin).path in ("", "/") for origin in origins),
            "Exactly two HTTPS browser origins required")
    require(app["PUBLIC_BASE_URL"].rstrip("/") in origins and
            app["AUTH_BROWSER_STAFF_PUBLIC_URL"].rstrip("/") in origins,
            "Public and staff URLs must match configured browser origins")


def check_host(config_dir: Path, data_dir: Path, app: dict[str, str] | None = None) -> None:
    require(config_dir.is_absolute() and data_dir.is_absolute(),
            "Configuration and EBS paths must be absolute")
    require(config_dir != data_dir and config_dir != Path("/") and data_dir != Path("/"),
            "Unsafe configuration/data directory")
    # Root-owned secret files are required; inspect only metadata, not contents.
    for name in ("app.env", "images.env", "postgres_password", "redis.conf"):
        path = config_dir / name
        require(path.is_file() and not path.is_symlink(), "Required private file missing or symlinked")
        mode = stat.S_IMODE(path.stat().st_mode)
        require((mode & 0o007) == 0 and (mode & 0o020) == 0,
                "Private file is writable by group or accessible by others")
    require(data_dir.is_dir() and not data_dir.is_symlink() and os.path.ismount(data_dir),
            "Encrypted data volume must be mounted at dedicated EBS path")
    require((config_dir / "root-ca.cert.pem").is_file(), "Public signing trust anchor missing")
    for name in ("fullchain.pem", "privkey.pem"):
        require((config_dir / "tls" / name).is_file(), "TLS chain/key must be installed")
    redis = (config_dir / "redis.conf").read_text(encoding="utf-8")
    require(bool(re.search(r"(?m)^requirepass\s+\S{32,}\s*$", redis)) and
            not re.search(r"REPLACE|DEFAULT|CHANGEME", redis, re.I),
            "Redis password missing or placeholder")
    if app is not None:
        maintenance_dir = config_dir / "maintenance"
        marker = maintenance_dir / "state"
        require(maintenance_dir.is_dir() and not maintenance_dir.is_symlink() and
                stat.S_IMODE(maintenance_dir.stat().st_mode) & 0o022 == 0,
                "Maintenance marker directory is absent or writable by other users")
        require(marker.is_file() and not marker.is_symlink() and
                stat.S_IMODE(marker.stat().st_mode) & 0o022 == 0,
                "Maintenance marker is absent, symlinked or writable by other users")
        require(marker.read_bytes() in (b"open\n", b"blocked\n"),
                "Maintenance marker has an invalid state")
        from urllib.parse import unquote
        db_password = unquote(urlsplit(app["DATABASE_URL"]).password or "")
        redis_password = unquote(urlsplit(app["REDIS_URL"]).password or "")
        postgres_password = (config_dir / "postgres_password").read_text(encoding="utf-8").rstrip("\n")
        match = re.search(r"(?m)^requirepass\s+(\S+)\s*$", redis)
        require(len(db_password) >= 24 and db_password == postgres_password,
                "Postgres app password does not match the private secret file")
        require(len(redis_password) >= 24 and match is not None and
                redis_password == match.group(1),
                "Redis app password does not match the private config")


def run(images: Path, app: Path, config_dir: Path | None, data_dir: Path | None) -> None:
    check_values(parse_env(images), parse_env(app))
    if config_dir is not None or data_dir is not None:
        require(config_dir is not None and data_dir is not None,
                "Host filesystem validation requires both config and data paths")
        check_host(config_dir, data_dir, parse_env(app))


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--images", type=Path, required=True)
    parser.add_argument("--app", type=Path, required=True)
    parser.add_argument("--config-dir", type=Path)
    parser.add_argument("--data-dir", type=Path)
    args = parser.parse_args()
    try:
        run(args.images, args.app, args.config_dir, args.data_dir)
    except (PreflightError, OSError, UnicodeError) as exc:
        print(f"BLOCKED: {str(exc)}", file=sys.stderr)
        return 1
    print("PASS: configuration structure and required host controls verified (no secrets printed).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
