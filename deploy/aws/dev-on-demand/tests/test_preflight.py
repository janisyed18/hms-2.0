"""Fail-closed config tests; no Docker daemon or AWS account required."""
import importlib.util
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("hms_ondemand_preflight", HERE / "scripts" / "preflight.py")
assert spec and spec.loader
preflight = importlib.util.module_from_spec(spec)
spec.loader.exec_module(preflight)


def valid_images() -> dict[str, str]:
    return {key: "example.registry/hms@sha256:" + "a" * 64 for key in preflight.PINNED_IMAGES}


def valid_app() -> dict[str, str]:
    staff = "https://staff.test.example.org"
    inspector = "https://inspector.test.example.org"
    app = {
        "DATABASE_URL": "postgresql+asyncpg://hms:pppppppppppppppppppppppppppppppp@postgres:5432/hms",
        "REDIS_URL": "redis://:rrrrrrrrrrrrrrrrrrrrrrrrrrrrrrrr@redis:6379/0",
        "CERTIFICATE_SERVICE_ADDRESS": "certificate-engine.internal:50051",
        "OBJECT_STORAGE_S3_BUCKET": "synthetic-media",
        "HISTORY_OBJECT_STORAGE_S3_BUCKET": "synthetic-history",
        "PUBLIC_BASE_URL": staff,
        "AUTH_BROWSER_STAFF_PUBLIC_URL": staff,
        "AUTH_BROWSER_ALLOWED_ORIGINS": '["' + staff + '","' + inspector + '"]',
    }
    app.update({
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
    })
    for key in preflight.PRIVATE_KEYS:
        app[key] = "CI_SYNTHETIC_FAKE_SECRET_" + "x" * 50
    return app


class PreflightTests(unittest.TestCase):
    def test_clean_structure(self):
        preflight.check_values(valid_images(), valid_app())

    def test_unexpected_multiworker_override_refused(self):
        for name in ("WEB_CONCURRENCY", "UVICORN_WORKERS", "GUNICORN_CMD_ARGS"):
            app = valid_app()
            app[name] = "4"
            with self.assertRaises(preflight.PreflightError):
                preflight.check_values(valid_images(), app)

    def test_unpinned_images_refused(self):
        images = valid_images()
        images["HMS_BACKEND_IMAGE"] = "example.registry/backend:latest"
        with self.assertRaises(preflight.PreflightError):
            preflight.check_values(images, valid_app())

    def test_dev_auth_refused(self):
        app = valid_app()
        app["AUTH_DEV_HEADERS_ENABLED"] = "true"
        with self.assertRaises(preflight.PreflightError):
            preflight.check_values(valid_images(), app)

    def test_inline_trust_anchor_override_refused(self):
        app = valid_app()
        app["CERTIFICATE_TRUST_ANCHOR_PEM"] = "FAKE_CA"
        with self.assertRaises(preflight.PreflightError):
            preflight.check_values(valid_images(), app)

    def test_weak_signing_secret_refused(self):
        app = valid_app()
        app["SECURITY_EDGE_SHARED_SECRET"] = "local-only-default"
        with self.assertRaises(preflight.PreflightError):
            preflight.check_values(valid_images(), app)

    def test_insecure_cookie_refused(self):
        app = valid_app()
        app["AUTH_BROWSER_COOKIE_SECURE"] = "false"
        with self.assertRaises(preflight.PreflightError):
            preflight.check_values(valid_images(), app)

    def test_origin_not_in_allowlist_refused(self):
        app = valid_app()
        app["PUBLIC_BASE_URL"] = "https://outside.test.example.org"
        with self.assertRaises(preflight.PreflightError):
            preflight.check_values(valid_images(), app)

    def test_unisolated_signer_refused(self):
        app = valid_app()
        app["CERTIFICATE_SERVICE_ADDRESS"] = "certificate-engine:50051"
        with self.assertRaises(preflight.PreflightError):
            preflight.check_values(valid_images(), app)

    def test_environment_parser_rejects_shell(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "file.env"
            p.write_text("SOME_KEY=$(unsafe command)\n")
            with self.assertRaises(preflight.PreflightError):
                preflight.parse_env(p)

    def test_environment_parser_rejects_duplicate(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "file.env"
            p.write_text("SOME_KEY=one\nSOME_KEY=two\n")
            with self.assertRaises(preflight.PreflightError):
                preflight.parse_env(p)

    def test_missing_data_mount_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = Path(tmp) / "config"
            data = Path(tmp) / "data"
            config.mkdir()
            data.mkdir()
            with self.assertRaises(preflight.PreflightError):
                preflight.check_host(config, data)

    def test_private_credentials_match_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = Path(tmp) / "config"
            data = Path(tmp) / "data"
            config.mkdir()
            data.mkdir()
            (config / "tls").mkdir()
            (config / "maintenance").mkdir()
            (config / "maintenance" / "state").write_bytes(b"blocked\n")
            for filename, payload in (
                ("app.env", "ENVIRONMENT=dev\n"),
                ("images.env", "HMS_CONFIG_DIR=somewhere\n"),
                ("postgres_password", "p" * 32 + "\n"),
                ("redis.conf", "requirepass " + "r" * 32 + "\n"),
            ):
                p = config / filename
                p.write_text(payload)
                p.chmod(0o600)
            (config / "root-ca.cert.pem").write_text("TEST ONLY")
            for n in ("fullchain.pem", "privkey.pem"):
                (config / "tls" / n).write_text("TEST ONLY")
            with mock.patch.object(preflight.os.path, "ismount", return_value=True):
                preflight.check_host(config, data, valid_app())
                bad = valid_app()
                bad["REDIS_URL"] = "redis://:" + "w" * 32 + "@redis:6379/0"
                with self.assertRaises(preflight.PreflightError):
                    preflight.check_host(config, data, bad)

    def test_world_readable_secret_file_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = Path(tmp) / "config"
            data = Path(tmp) / "data"
            config.mkdir()
            data.mkdir()
            p = config / "app.env"
            p.write_text("ENVIRONMENT=dev\n")
            p.chmod(0o644)
            with self.assertRaises(preflight.PreflightError):
                preflight.check_host(config, data)


if __name__ == "__main__":
    unittest.main()
