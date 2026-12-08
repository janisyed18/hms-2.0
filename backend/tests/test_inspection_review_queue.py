from datetime import UTC, datetime

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from test_core_records_api import (  # noqa: F401
    api_client,
    seeded_session,
    session_factory,
)

from hms_backend.app.core.rbac import Principal, Role
from hms_backend.app.modules.inspections.models import Inspection


@pytest.mark.asyncio
async def test_review_search_filters_before_pagination(
    session_factory: async_sessionmaker[AsyncSession],  # noqa: F811
    seeded_session: dict[str, str],  # noqa: F811
) -> None:
    async with session_factory() as session:
        asset_id = seeded_session["vopak_asset_id"]
        session.add_all([
            Inspection(
                id=f"draft-{index:02d}",
                asset_id=asset_id,
                created_at=datetime(2026, 10, 10, tzinfo=UTC),
                status="DRAFT",
                inspection_type="SERVICE",
                result=None,
            )
            for index in range(51)
        ])
        session.add(Inspection(
            id="waiting-for-review",
            asset_id=asset_id,
            created_at=datetime(2026, 10, 9, tzinfo=UTC),
            status="SUBMITTED",
            inspection_type="SERVICE",
            result="PASS",
        ))
        await session.commit()

    principal = Principal("admin-1", frozenset({Role.HMS_ADMIN}), frozenset())
    async with api_client(session_factory, principal) as client:
        url = "/api/v1/inspections"
        first = await client.get(url, params={"sort": "-created_at"})
        assert first.status_code == 200, first.text
        assert first.json()["total"] == 52
        assert len(first.json()["items"]) == 50
        assert all(row["status"] == "DRAFT" for row in first.json()["items"])

        waiting = await client.get(url, params={
            "status": "SUBMITTED",
            "inspection_type": "SERVICE",
            "result": "PASS",
            "search": "  Fuelflex GREEN ",
        })
        assert waiting.status_code == 200, waiting.text
        assert waiting.json()["total"] == 1
        assert waiting.json()["items"][0]["id"] == "waiting-for-review"

        pending = await client.get(url, params={
            "result": "PENDING", "offset": 50, "sort": "-created_at"
        })
        assert pending.status_code == 200, pending.text
        assert pending.json()["total"] == 51
        assert [row["id"] for row in pending.json()["items"]] == ["draft-50"]

        literal = await client.get(url, params={"search": "%"})
        assert literal.status_code == 200, literal.text
        assert literal.json()["total"] == 0
