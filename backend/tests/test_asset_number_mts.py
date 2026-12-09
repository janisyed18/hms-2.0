"""Automatic Staff asset numbers use their own bounded MTS sequence."""

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from test_core_records_api import (  # noqa: F401
    api_client,
    seeded_session,
    session_factory,
)

from hms_backend.app.core.rbac import Principal, Role
from hms_backend.app.models.base import utc_now
from hms_backend.app.modules.assets.models import Asset, AssetNumberCounter

STAFF = Principal("admin-1", frozenset({Role.HMS_ADMIN}), frozenset())


def asset_fields(seed: dict[str, str]) -> dict[str, str]:
    return {
        "customer_id": seed["vopak_id"],
        "location_id": seed["vopak_location_id"],
        "product_id": seed["product_id"],
    }


@pytest.mark.asyncio
async def test_mts_starts_at_one_and_keeps_legacy_and_manual_numbers(
    session_factory: async_sessionmaker[AsyncSession],  # noqa: F811
    seeded_session: dict[str, str],  # noqa: F811
) -> None:
    fields = asset_fields(seeded_session)
    async with session_factory() as session:
        session.add(AssetNumberCounter(id=1, next_number=997955))
        await session.commit()

    async with api_client(session_factory, STAFF) as client:
        manual = await client.post(
            "/api/v1/assets",
            json={
                **fields,
                "generate_asset_number": False,
                "asset_number": "PARTNER-ID",
            },
        )
        future = await client.post(
            "/api/v1/assets",
            json={**fields, "generate_asset_number": False, "asset_number": "MTS0002"},
        )
        first = await client.post("/api/v1/assets", json=fields)
        second = await client.post("/api/v1/assets", json=fields)
        assert (
            manual.status_code == 201 and manual.json()["asset_number"] == "PARTNER-ID"
        )
        assert future.status_code == 201 and future.json()["asset_number"] == "MTS0002"
        assert first.status_code == 201 and first.json()["asset_number"] == "MTS0001"
        assert second.status_code == 201 and second.json()["asset_number"] == "MTS0003"

    async with session_factory() as session:
        legacy = await session.get(Asset, seeded_session["vopak_asset_id"])
        counter = await session.get(AssetNumberCounter, 1)
        assert legacy is not None and not legacy.asset_number.startswith("MTS")
        assert counter is not None and counter.next_number == 997955


@pytest.mark.asyncio
async def test_mts_skips_a_full_batch_and_never_reuses_deleted_numbers(
    session_factory: async_sessionmaker[AsyncSession],  # noqa: F811
    seeded_session: dict[str, str],  # noqa: F811
) -> None:
    fields = asset_fields(seeded_session)
    async with session_factory() as session:
        session.add_all(
            [
                Asset(**fields, asset_number=f"MTS{number:04d}", deleted_at=utc_now())
                for number in range(1, 130)
            ]
        )
        await session.commit()

    async with api_client(session_factory, STAFF) as client:
        result = await client.post("/api/v1/assets", json=fields)
    assert result.status_code == 201, result.text
    assert result.json()["asset_number"] == "MTS0130"


@pytest.mark.asyncio
async def test_mts_last_code_exhausts_the_sequence_without_wrapping(
    session_factory: async_sessionmaker[AsyncSession],  # noqa: F811
    seeded_session: dict[str, str],  # noqa: F811
) -> None:
    fields = asset_fields(seeded_session)
    async with session_factory() as session:
        session.add(AssetNumberCounter(id=2, next_number=9999))
        await session.commit()

    async with api_client(session_factory, STAFF) as client:
        last = await client.post("/api/v1/assets", json=fields)
        exhausted = await client.post("/api/v1/assets", json=fields)
    assert last.status_code == 201 and last.json()["asset_number"] == "MTS9999"
    assert exhausted.status_code == 409
    assert "exhausted" in exhausted.json()["detail"]

    async with session_factory() as session:
        for invalid in ("MTS0000", "MTS10000"):
            asset_id = await session.scalar(
                select(Asset.id).where(Asset.asset_number == invalid)
            )
            assert asset_id is None
