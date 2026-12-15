"""The independent bore column preserves legacy rows and their fitting sizes."""

from pathlib import Path

import pytest
from alembic.config import Config
from sqlalchemy import create_engine, inspect

from alembic import command
from hms_backend.app.core.config import settings

BACKEND_ROOT = Path(__file__).resolve().parents[1]
BEFORE = "20261113_0031"
AFTER = "20261215_0032"


def test_hose_bore_migration_preserves_existing_assets(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = tmp_path / "hms.db"
    monkeypatch.setattr(settings, "database_url", f"sqlite+aiosqlite:///{db_path}")
    config = Config(str(BACKEND_ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(BACKEND_ROOT / "alembic"))
    command.upgrade(config, BEFORE)

    engine = create_engine(f"sqlite:///{db_path}")
    try:
        with engine.begin() as db:
            db.exec_driver_sql(
                "INSERT INTO assets (id, customer_id, product_id, asset_number, "
                "lifecycle_status, version, created_at, updated_at) "
                "VALUES ('asset', 'customer', 'product', 'B-01', 'IN_SERVICE', 1, "
                "CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
            )
            db.exec_driver_sql(
                "INSERT INTO asset_end_configurations "
                "(id, asset_id, end, nominal_bore_id, version, created_at, updated_at) "
                "VALUES ('fitting', 'asset', 'A', 'bore', 1, "
                "CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
            )

        command.upgrade(config, AFTER)
        columns = {col["name"]: col for col in inspect(engine).get_columns("assets")}
        assert columns["hose_nominal_bore_id"]["nullable"] is True
        assert any(
            fk["constrained_columns"] == ["hose_nominal_bore_id"]
            and fk["referred_table"] == "nominal_bores"
            for fk in inspect(engine).get_foreign_keys("assets")
        )
        with engine.connect() as db:
            assert db.exec_driver_sql(
                "SELECT asset_number, hose_nominal_bore_id FROM assets"
            ).one() == ("B-01", None)
            assert db.exec_driver_sql(
                "SELECT nominal_bore_id FROM asset_end_configurations"
            ).scalar_one() == "bore"

        command.downgrade(config, BEFORE)
        assert "hose_nominal_bore_id" not in {
            col["name"] for col in inspect(engine).get_columns("assets")
        }
    finally:
        engine.dispose()
