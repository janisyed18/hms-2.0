"""A Staff booking, Inspector sync, and Staff review must share the same report."""

from __future__ import annotations

import pytest
from certificate_support import SigningFakeEngine
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from test_core_records_api import (  # noqa: F401
    api_client,
    seeded_session,
    session_factory,
)
from test_inspection_form import INSPECTOR, complete, pressure_test, work_context
from test_rc_product_flow_postgres import issuing  # noqa: F401
from test_sync_lifecycle_v3 import native, push_as

from hms_backend.app.core.rbac import Principal, Role
from hms_backend.app.modules.identity.models import AccountStatus, User
from hms_backend.app.modules.inspections.models import Inspection


@pytest.mark.asyncio
async def test_booked_inspector_report_is_reviewable_and_certifiable_by_hms_admin(
    session_factory: async_sessionmaker[AsyncSession],  # noqa: F811
    seeded_session: dict[str, str],  # noqa: F811
    issuing: SigningFakeEngine,  # noqa: F811
) -> None:
    admin = Principal("booking-admin", frozenset({Role.HMS_ADMIN}), frozenset())
    review_admin = Principal("review-admin", frozenset({Role.HMS_ADMIN}), frozenset())
    async with session_factory() as session:
        session.add(
            User(
                id=INSPECTOR.user_id,
                oidc_subject="local:inspector-1",
                email="client-handoff-inspector@example.test",
                role=Role.INSPECTOR.value,
                account_status=AccountStatus.ACTIVE.value,
            )
        )
        await session.commit()

    customer_id = seeded_session["vopak_id"]
    location_id = seeded_session["vopak_location_id"]
    async with api_client(session_factory, admin) as staff:
        slots = await staff.get(
            "/api/v1/inspection-availability",
            params={
                "customer_id": customer_id,
                "location_id": location_id,
                "local_date": "2027-10-06",
                "duration_minutes": 60,
            },
        )
        assert slots.status_code == 200, slots.text
        booked = await staff.post(
            "/api/v1/inspection-bookings",
            json={
                "customer_id": customer_id,
                "location_id": location_id,
                "asset_ids": [seeded_session["vopak_asset_id"]],
                "availability_quote_id": slots.json()["items"][0]["quote_id"],
            },
        )
        assert booked.status_code == 201, booked.text
        booking_id = booked.json()["id"]
        assigned = await staff.post(
            f"/api/v1/inspection-bookings/{booking_id}/approve",
            json={"inspector_user_id": INSPECTOR.user_id},
        )
        assert assigned.status_code == 200, assigned.text

    async with session_factory() as session:
        inspection = await session.scalar(
            select(Inspection).where(Inspection.booking_id == booking_id)
        )
        assert inspection is not None and inspection.status == "DRAFT"
        inspection_id, version = inspection.id, inspection.version

    measurement = pressure_test(
        complete(
            notes="Witnessed test; no leaks.",
            ohms_end_a="NA",
            ohms_end_b=0.2,
            ohms_total="N/A",
        )
    )
    async with api_client(session_factory, INSPECTOR) as inspector:
        context = await work_context(inspector)
        (submission,) = await push_as(
            inspector,
            3,
            context,
            native(
                "booked-handoff-report",
                inspection_id,
                context,
                ["start", "submit"],
                op="update",
                base_version=version,
                result="PASS",
                pressure_test=measurement,
            ),
        )
        assert submission["status"] == "applied", submission

    url = f"/api/v1/inspections/{inspection_id}"
    async with api_client(session_factory, review_admin) as staff:
        listing = await staff.get("/api/v1/inspections", params={"status": "SUBMITTED"})
        assert listing.status_code == 200, listing.text
        record = await staff.get(url)
        assert record.status_code == 200, record.text
        listed = next(
            item for item in listing.json()["items"] if item["id"] == inspection_id
        )
        for item in (record.json(), listed):
            assert item["status"] == "SUBMITTED" and item["result"] == "PASS"
            assert {
                key: item["pressure_test"][key] for key in measurement
            } == measurement

        premature = await staff.post(f"{url}/certificate", json={})
        assert premature.status_code == 409, premature.text
        approved = await staff.post(f"{url}/approve")
        assert approved.status_code == 200, approved.text
        assert approved.json()["status"] == "APPROVED"
        issued = await staff.post(f"{url}/certificate", json={})
        assert issued.status_code == 201, issued.text
        assert issued.json()["status"] == "ISSUED"
        assert issuing.calls == 1
        duplicate = await staff.post(f"{url}/certificate", json={})
        assert duplicate.status_code == 409, duplicate.text
        assert issuing.calls == 1
