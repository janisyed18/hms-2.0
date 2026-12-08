import asyncio
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime, timedelta
from typing import cast
from zoneinfo import ZoneInfo

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import delete as sa_delete
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from hms_backend.app.api.dependencies import get_current_principal, get_session
from hms_backend.app.api.records import (
    _is_allocation_conflict,
    _location_availability_slots,
)
from hms_backend.app.core.audit import verify_audit_chain
from hms_backend.app.core.config import settings
from hms_backend.app.core.rbac import Principal, Role
from hms_backend.app.main import create_app
from hms_backend.app.models.base import Base, utc_now
from hms_backend.app.models.foundation import AuditEvent, SyncChange
from hms_backend.app.modules.assets.models import (
    Asset,
    AssetEndConfiguration,
    AssetLifecycleStatus,
)
from hms_backend.app.modules.certificates.models import Certificate, CertificateStatus
from hms_backend.app.modules.customers.models import (
    Customer,
    CustomerContact,
    CustomerLocation,
)
from hms_backend.app.modules.identity.models import AccountStatus, User
from hms_backend.app.modules.inspections.models import (
    Inspection,
    InspectionAppointment,
    InspectionAppointmentRevision,
    InspectionAvailabilityQuote,
    InspectionBooking,
    InspectionBookingAsset,
    InspectionStatus,
    InspectionType,
    PressureTestResult,
)
from hms_backend.app.modules.notifications.enums import (
    NotificationCategory,
    NotificationChannel,
    NotificationStatus,
    NotificationTier,
    RecipientType,
)
from hms_backend.app.modules.notifications.models import Notification, OutboxEvent
from hms_backend.app.modules.products.models import Product
from hms_backend.app.modules.reference.models import (
    AttachMethod,
    Coupling,
    CouplingAddOn,
    Material,
    NominalBore,
    Standard,
)
from hms_backend.app.modules.scheduling.models import (
    RetestSchedule,
    RetestScheduleStatus,
)


def org_today() -> date:
    """Today in the reporting timezone: what Dashboard day counts are measured from."""
    return datetime.now(ZoneInfo(settings.reporting_timezone)).date()


def utc_today() -> date:
    """Today as the server sees it: its dates are UTC, not the machine's local date.

    ``date.today()`` differs from the server's date for part of every day wherever the
    local timezone is not UTC (for example between 00:00 and 05:30 in IST), which made
    day-count assertions fail locally while passing on UTC CI.
    """
    return datetime.now(UTC).date()


@pytest_asyncio.fixture
async def session_factory() -> AsyncGenerator[async_sessionmaker[AsyncSession]]:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)

    factory = async_sessionmaker(engine, expire_on_commit=False)
    yield factory
    await engine.dispose()


@pytest_asyncio.fixture
async def seeded_session(
    session_factory: async_sessionmaker[AsyncSession],
) -> AsyncGenerator[dict[str, str]]:
    async with session_factory() as session:
        standard = Standard(code="AS2683", name="AS2683")
        hidden_standard = Standard(code="DISABLED", name="Disabled", enabled=False)
        material = Material(code="COMPOSITE", name="Composite")
        coupling = Coupling(code="CAMLOCK", name="Camlock")
        coupling_add_on = CouplingAddOn(code="SAFETY_LOCK", name="Safety lock")
        attach_method = AttachMethod(code="CRIMP", name="Crimp")
        nominal_bore = NominalBore(code="2IN", label="2 inch")
        product = Product(
            category="Composite",
            sub_category="Petrol & Oil",
            code="1000GY",
            name="FUELFLEX GREEN",
            standard=standard,
        )
        other_product = Product(
            category="Stainless Steel",
            sub_category="Convoluted",
            code="SS1",
            name="SS1 CONV",
            standard=standard,
        )
        vopak = Customer(code="VOPA", name="Vopak")
        orica = Customer(code="ORIC", name="Orica")
        location = CustomerLocation(
            customer=vopak,
            name="Site A",
            address_1="1 Friendship Road",
            address_2="Bay 3",
            city="Port Botany",
            state="NSW",
            country="AU",
        )
        contact = CustomerContact(
            customer=vopak,
            name="Retest Coordinator",
            email="retest@example.com",
            phone="+61 2 5555 0100",
            role="Maintenance",
            receives_retest_reminders=True,
        )
        vopak_asset = Asset(
            customer=vopak,
            location=location,
            product=product,
            asset_number="997950",
            customer_serial_no="VOPA-SN-1",
            tag="HMS-997950",
            lifecycle_status=AssetLifecycleStatus.OVERDUE.value,
            manufacture_date=date(2023, 5, 2),
            next_retest_due_at=date(2023, 11, 2),
        )
        orica_asset = Asset(
            customer=orica,
            product=other_product,
            asset_number="ORIC-100",
            customer_serial_no="ORIC-SN-1",
            tag="HMS-ORIC-100",
            lifecycle_status=AssetLifecycleStatus.IN_SERVICE.value,
        )
        schedule = RetestSchedule(
            customer=vopak,
            asset=vopak_asset,
            due_at=date(2023, 11, 2),
            status=RetestScheduleStatus.OVERDUE.value,
            reminder_interval_days=30,
            escalation_interval_days=7,
        )
        session.add_all(
            [
                standard,
                hidden_standard,
                material,
                coupling,
                coupling_add_on,
                attach_method,
                nominal_bore,
                product,
                other_product,
                contact,
                vopak_asset,
                orica_asset,
                schedule,
            ]
        )
        await session.commit()

        yield {
            "vopak_id": vopak.id,
            "orica_id": orica.id,
            "product_id": product.id,
            "other_product_id": other_product.id,
            "vopak_location_id": location.id,
            "vopak_contact_id": contact.id,
            "vopak_asset_id": vopak_asset.id,
            "orica_asset_id": orica_asset.id,
            "material_id": material.id,
            "coupling_id": coupling.id,
            "coupling_add_on_id": coupling_add_on.id,
            "attach_method_id": attach_method.id,
            "nominal_bore_id": nominal_bore.id,
        }


@asynccontextmanager
async def api_client(
    session_factory: async_sessionmaker[AsyncSession],
    principal: Principal,
) -> AsyncGenerator[httpx.AsyncClient]:
    app = create_app()

    async def override_session() -> AsyncGenerator[AsyncSession]:
        async with session_factory() as session:
            yield session

    async def override_principal() -> Principal:
        return principal

    app.dependency_overrides[get_session] = override_session
    app.dependency_overrides[get_current_principal] = override_principal

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(
        transport=transport,
        base_url="http://testserver",
    ) as client:
        yield client



async def _name_asset(
    session_factory: async_sessionmaker[AsyncSession], number: str, name: str
) -> None:
    async with session_factory() as session:
        asset = (
            await session.scalars(select(Asset).where(Asset.asset_number == number))
        ).one()
        asset.asset_name = name
        await session.commit()


@pytest.mark.asyncio
async def test_reference_standards_endpoint_returns_enabled_standards_only(
    session_factory: async_sessionmaker[AsyncSession],
    seeded_session: dict[str, str],
) -> None:
    principal = Principal(
        user_id="admin-1",
        roles=frozenset({Role.HMS_ADMIN}),
        customer_ids=frozenset(),
    )

    async with api_client(session_factory, principal) as client:
        response = await client.get("/api/v1/reference/standards")
        catalog_response = await client.get("/api/v1/reference/catalog/standards")

    assert response.status_code == 200
    assert catalog_response.status_code == 200
    # The catalog adds the disabled flag its administrators manage.
    assert [
        {key: value for key, value in item.items() if key != "enabled"}
        for item in catalog_response.json()["items"]
    ] == response.json()["items"]
    assert all(item["enabled"] is True for item in catalog_response.json()["items"])
    assert response.json() == {
        "items": [
            {
                "id": response.json()["items"][0]["id"],
                "code": "AS2683",
                "name": "AS2683",
            }
        ]
    }


@pytest.mark.asyncio
async def test_reference_catalog_material_lifecycle_writes_sync_and_audit(
    session_factory: async_sessionmaker[AsyncSession],
    seeded_session: dict[str, str],
) -> None:
    principal = Principal(
        user_id="admin-1",
        roles=frozenset({Role.SUPER_ADMIN}),
        customer_ids=frozenset(),
    )

    async with api_client(session_factory, principal) as client:
        listed = await client.get("/api/v1/reference/catalog/materials")
        created = await client.post(
            "/api/v1/reference/catalog/materials",
            json={"code": "carbon_steel", "name": "Carbon steel", "enabled": True},
        )
        material_id = created.json()["id"]
        updated = await client.patch(
            f"/api/v1/reference/catalog/materials/{material_id}",
            json={"name": "Carbon steel alloy"},
        )
        deleted = await client.delete(
            f"/api/v1/reference/catalog/materials/{material_id}",
        )
        relisted = await client.get("/api/v1/reference/catalog/materials")

    assert listed.status_code == 200
    assert listed.json()["items"][0]["code"] == "COMPOSITE"
    assert created.status_code == 201
    assert created.json()["code"] == "CARBON_STEEL"
    assert updated.status_code == 200
    assert updated.json()["name"] == "Carbon steel alloy"
    assert deleted.status_code == 204
    assert all(item["id"] != material_id for item in relisted.json()["items"])

    async with session_factory() as session:
        material = await session.get(Material, material_id)
        sync_changes = (
            await session.scalars(
                select(SyncChange)
                .where(SyncChange.entity_id == material_id)
                .order_by(SyncChange.seq)
            )
        ).all()
        audit_events = (
            await session.scalars(
                select(AuditEvent)
                .where(AuditEvent.entity_id == material_id)
                .order_by(AuditEvent.sequence)
            )
        ).all()

        assert material is not None
        assert material.deleted_at is not None
        assert material.version == 3
        assert [change.op for change in sync_changes] == ["create", "update", "delete"]
        assert [event.action for event in audit_events] == [
            "material.created",
            "material.updated",
            "material.deleted",
        ]
        assert await verify_audit_chain(session)


@pytest.mark.asyncio
async def test_asset_profile_uses_customer_location_and_reference_configuration(
    session_factory: async_sessionmaker[AsyncSession],
    seeded_session: dict[str, str],
) -> None:
    principal = Principal(
        user_id="admin-1",
        roles=frozenset({Role.HMS_ADMIN}),
        customer_ids=frozenset(),
    )

    async with api_client(session_factory, principal) as client:
        lookups = await client.get("/api/v1/reference/asset-configuration")
        response = await client.post(
            "/api/v1/assets",
            json={
                "customer_id": seeded_session["vopak_id"],
                "location_id": seeded_session["vopak_location_id"],
                "product_id": seeded_session["product_id"],
                "asset_name": "Transfer Hose A",
                "serial_number": "SER-PROFILE-100",
                "description": "Install on the Bay 3 manifold.",
                "purchase_order_number": "PO-100",
                "installation_date": "2026-01-15",
                "grave_date": "2031-01-15",
                "next_inspection_date": "2026-07-15",
                "length_m": "6.100",
                "material_id": seeded_session["material_id"],
                "nominal_bore_id": seeded_session["nominal_bore_id"],
                "a_end": {
                    "coupling_id": seeded_session["coupling_id"],
                    "coupling_add_on_id": seeded_session["coupling_add_on_id"],
                    "attach_method_id": seeded_session["attach_method_id"],
                },
                "b_end": {
                    "coupling_id": seeded_session["coupling_id"],
                    "coupling_add_on_id": seeded_session["coupling_add_on_id"],
                    "attach_method_id": seeded_session["attach_method_id"],
                },
            },
        )

    assert lookups.status_code == 200
    assert lookups.json()["materials"] == [
        {"id": seeded_session["material_id"], "code": "COMPOSITE", "name": "Composite"}
    ]
    assert response.status_code == 201
    body = response.json()
    assert body["asset_name"] == "Transfer Hose A"
    assert body["customer_serial_no"] == "SER-PROFILE-100"
    assert body["description"] == "Install on the Bay 3 manifold."
    assert body["purchase_order_number"] == "PO-100"
    assert body["installation_date"] == "2026-01-15"
    assert body["grave_date"] == "2031-01-15"
    assert body["next_retest_due_at"] == "2027-01-15"
    assert body["a_end"]["material"]["name"] == "Composite"
    assert body["a_end"]["nominal_bore"]["name"] == "2 inch"
    assert body["b_end"]["coupling"]["name"] == "Camlock"


@pytest.mark.asyncio
async def test_dashboard_returns_live_operational_data_and_respects_customer_scope(
    session_factory: async_sessionmaker[AsyncSession],
    seeded_session: dict[str, str],
) -> None:
    async with session_factory() as session:
        vopak_asset = await session.get(Asset, seeded_session["vopak_asset_id"])
        orica_asset = await session.get(Asset, seeded_session["orica_asset_id"])
        assert vopak_asset is not None
        assert orica_asset is not None
        session.add_all(
            [
                RetestSchedule(
                    customer_id=seeded_session["orica_id"],
                    asset=orica_asset,
                    due_at=utc_today() + timedelta(days=3),
                    status=RetestScheduleStatus.DUE.value,
                ),
                Inspection(
                    asset=vopak_asset,
                    inspection_type=InspectionType.SERVICE.value,
                    status=InspectionStatus.SUBMITTED.value,
                    result="PASS",
                    inspector_user_id="inspector-1",
                ),
            ]
        )
        await session.commit()

    admin = Principal(
        user_id="admin-1",
        roles=frozenset({Role.HMS_ADMIN}),
        customer_ids=frozenset(),
    )
    customer_user = Principal(
        user_id="customer-1",
        roles=frozenset({Role.CUSTOMER_USER}),
        customer_ids=frozenset({seeded_session["vopak_id"]}),
    )

    async with api_client(session_factory, admin) as client:
        admin_response = await client.get("/api/v1/dashboard", params={"limit": 5})
    async with api_client(session_factory, customer_user) as client:
        scoped_response = await client.get("/api/v1/dashboard", params={"limit": 5})

    assert admin_response.status_code == 200
    admin_body = admin_response.json()
    # Snapshot metadata and the new status fields; their semantics are covered in
    # test_dashboard_reporting.py.
    assert admin_body.pop("as_of")
    assert admin_body.pop("timezone") == "Australia/Sydney"
    assert admin_body.pop("fleet_status") == {
        "on_track": 0,
        "due_soon": 1,
        "overdue": 1,
        "suspended": 0,
        "unscheduled": 0,
        "total": 2,
        "on_track_percent": 0,
    }
    assert admin_body.pop("overdue_schedules") == 1
    assert admin_body.pop("overdue_escalated") == 0
    assert admin_body.pop("escalation_eligible_total") == 1
    assert admin_body.pop("escalated_today") == 0
    assert admin_body == {
        "total_assets": 2,
        "total_customers": 2,
        "in_service_assets": 1,
        "due_soon_assets": 1,
        "overdue_assets": 1,
        "awaiting_review_inspections": 1,
        "overdue_total": 1,
        "overdue_limit": 5,
        "overdue_offset": 0,
        "overdue_retests": [
            {
                "asset_id": seeded_session["vopak_asset_id"],
                "asset_number": "997950",
                "asset_name": None,
                "customer_name": "Vopak",
                "product_name": "FUELFLEX GREEN",
                "due_at": "2023-11-02",
                "days_overdue": (org_today() - date(2023, 11, 2)).days,
                "status": "OVERDUE",
            }
        ],
        "due_this_week": [
            {
                "asset_id": seeded_session["orica_asset_id"],
                "asset_number": "ORIC-100",
                "asset_name": None,
                "customer_name": "Orica",
                "due_at": (utc_today() + timedelta(days=3)).isoformat(),
            }
        ],
        "awaiting_review": [
            {
                "inspection_id": admin_response.json()["awaiting_review"][0][
                    "inspection_id"
                ],
                "asset_id": seeded_session["vopak_asset_id"],
                "asset_number": "997950",
                "asset_name": None,
                "inspection_type": "SERVICE",
                "status": "SUBMITTED",
                "result": "PASS",
            }
        ],
    }
    assert scoped_response.status_code == 200
    assert scoped_response.json()["total_assets"] == 1
    assert scoped_response.json()["total_customers"] == 1
    assert scoped_response.json()["due_soon_assets"] == 0
    assert scoped_response.json()["due_this_week"] == []
    assert scoped_response.json()["overdue_retests"][0]["asset_number"] == "997950"


@pytest.mark.asyncio
async def test_analytics_overview_uses_live_records_and_respects_customer_scope(
    session_factory: async_sessionmaker[AsyncSession],
    seeded_session: dict[str, str],
) -> None:
    async with session_factory() as session:
        vopak_asset = await session.get(Asset, seeded_session["vopak_asset_id"])
        orica_asset = await session.get(Asset, seeded_session["orica_asset_id"])
        assert vopak_asset is not None
        assert orica_asset is not None
        approved_inspection = Inspection(
            asset=orica_asset,
            inspection_type=InspectionType.NEW_ASSET.value,
            status=InspectionStatus.APPROVED.value,
            result="PASS",
            inspector_user_id="inspector-1",
        )
        session.add_all(
            [
                RetestSchedule(
                    customer_id=seeded_session["orica_id"],
                    asset=orica_asset,
                    due_at=utc_today() + timedelta(days=3),
                    status=RetestScheduleStatus.DUE.value,
                ),
                Inspection(
                    asset=vopak_asset,
                    inspection_type=InspectionType.SERVICE.value,
                    status=InspectionStatus.SUBMITTED.value,
                    result="PASS",
                    inspector_user_id="inspector-1",
                ),
                approved_inspection,
            ]
        )
        await session.flush()
        session.add(
            Certificate(
                inspection_id=approved_inspection.id,
                asset_id=orica_asset.id,
                number="CERT-ANALYTICS-1",
                valid_until=utc_today() + timedelta(days=10),
                pdf_object_key="certificates/analytics-test.pdf",
                verification_hash="analytics-test-hash",
                public_token="analytics-test-token",
                issued_by_user_id="admin-1",
                status=CertificateStatus.ISSUED.value,
            )
        )
        await session.commit()

    admin = Principal(
        user_id="admin-1",
        roles=frozenset({Role.HMS_ADMIN}),
        customer_ids=frozenset(),
    )
    customer_user = Principal(
        user_id="customer-1",
        roles=frozenset({Role.CUSTOMER_USER}),
        customer_ids=frozenset({seeded_session["vopak_id"]}),
    )

    async with api_client(session_factory, admin) as client:
        admin_response = await client.get("/api/v1/analytics/overview")
    async with api_client(session_factory, customer_user) as client:
        scoped_response = await client.get("/api/v1/analytics/overview")

    assert admin_response.status_code == 200
    admin_data = admin_response.json()
    assert admin_data["total_assets"] == 2
    assert admin_data["in_service_assets"] == 1
    assert admin_data["overdue_assets"] == 1
    assert admin_data["due_soon_assets"] == 1
    assert admin_data["awaiting_review_inspections"] == 1
    assert admin_data["fleet_posture"] == {
        "clear": 0,
        "due_soon": 1,
        "overdue": 1,
    }
    # Coverage is measured over the eligible fleet (both assets), so the Vopak asset
    # without a certificate is missing coverage rather than being left out.
    assert admin_data["certificate_coverage"] == {
        "eligible_assets": 2,
        "covered_assets": 1,
        "unverified_assets": 0,
        "expired_assets": 0,
        "missing_assets": 1,
        "expiring_assets": 1,
        "coverage_percent": 50,
        "issued": 1,
        "expiring_soon": 1,
        "expired": 0,
        "issued_in_period": None,
    }
    assert admin_data["customer_risk"] == [
        {
            "customer_id": seeded_session["vopak_id"],
            "customer_name": "Vopak",
            "overdue": 1,
            "due_soon": 0,
            "risk": "HIGH",
        },
        {
            "customer_id": seeded_session["orica_id"],
            "customer_name": "Orica",
            "overdue": 0,
            "due_soon": 1,
            "risk": "WATCH",
        },
    ]
    assert admin_data["inspection_outcomes"] == [
        {
            "inspection_type": "NEW_ASSET",
            "submitted": 0,
            "approved": 1,
            "rejected": 0,
        },
        {
            "inspection_type": "SERVICE",
            "submitted": 1,
            "approved": 0,
            "rejected": 0,
        },
    ]
    assert scoped_response.status_code == 200
    scoped_data = scoped_response.json()
    assert scoped_data["total_assets"] == 1
    assert scoped_data["due_soon_assets"] == 0
    assert scoped_data["fleet_posture"] == {
        "clear": 0,
        "due_soon": 0,
        "overdue": 1,
    }
    assert scoped_data["customer_risk"] == [
        {
            "customer_id": seeded_session["vopak_id"],
            "customer_name": "Vopak",
            "overdue": 1,
            "due_soon": 0,
            "risk": "HIGH",
        }
    ]
    assert scoped_data["inspection_outcomes"] == [
        {
            "inspection_type": "SERVICE",
            "submitted": 1,
            "approved": 0,
            "rejected": 0,
        }
    ]


@pytest.mark.asyncio
async def test_dashboard_and_analytics_filter_to_the_requested_reporting_window(
    session_factory: async_sessionmaker[AsyncSession],
    seeded_session: dict[str, str],
) -> None:
    admin = Principal(
        user_id="admin-1",
        roles=frozenset({Role.HMS_ADMIN}),
        customer_ids=frozenset(),
    )
    future_window = {
        "start_at": "2099-01-01T00:00:00Z",
        "end_at": "2099-01-02T00:00:00Z",
    }

    async with api_client(session_factory, admin) as client:
        dashboard_response = await client.get("/api/v1/dashboard", params=future_window)
        analytics_response = await client.get(
            "/api/v1/analytics/overview", params=future_window
        )
        invalid_response = await client.get(
            "/api/v1/dashboard",
            params={
                "start_at": "2099-01-02T00:00:00Z",
                "end_at": "2099-01-01T00:00:00Z",
            },
        )

    # The period selects activity only: the fleet and overdue work are current state.
    assert dashboard_response.status_code == 200
    assert dashboard_response.json()["total_assets"] == 2
    assert len(dashboard_response.json()["overdue_retests"]) == 1
    assert dashboard_response.json()["awaiting_review"] == []
    assert analytics_response.status_code == 200
    assert analytics_response.json()["total_assets"] == 2
    assert analytics_response.json()["inspection_outcomes"] == []
    assert analytics_response.json()["certificate_coverage"]["issued_in_period"] == 0
    assert invalid_response.status_code == 422


@pytest.mark.asyncio
async def test_manual_overdue_escalation_queues_one_event_per_schedule_per_day(
    session_factory: async_sessionmaker[AsyncSession],
    seeded_session: dict[str, str],
) -> None:
    principal = Principal(
        user_id="admin-1",
        roles=frozenset({Role.HMS_ADMIN}),
        customer_ids=frozenset(),
    )

    async with api_client(session_factory, principal) as client:
        first_response = await client.post("/api/v1/retest-schedules/escalate-overdue")
        second_response = await client.post("/api/v1/retest-schedules/escalate-overdue")

    assert first_response.status_code == 200
    assert first_response.json() == {"dispatched": 1, "eligible": 1}
    assert second_response.status_code == 200
    assert second_response.json() == {"dispatched": 0, "eligible": 0}

    async with session_factory() as session:
        schedule = await session.scalar(
            select(RetestSchedule).where(
                RetestSchedule.asset_id == seeded_session["vopak_asset_id"]
            )
        )
        events = (
            await session.scalars(
                select(OutboxEvent).where(
                    OutboxEvent.aggregate_id == seeded_session["vopak_asset_id"]
                )
            )
        ).all()

    assert schedule is not None
    assert schedule.escalated_at is not None
    assert len(events) == 1
    assert events[0].event_type == "RETEST_OVERDUE"


@pytest.mark.asyncio
async def test_reference_standards_endpoint_supports_allow_listed_sorting(
    session_factory: async_sessionmaker[AsyncSession],
    seeded_session: dict[str, str],
) -> None:
    principal = Principal(
        user_id="admin-1",
        roles=frozenset({Role.HMS_ADMIN}),
        customer_ids=frozenset(),
    )
    async with session_factory() as session:
        session.add(Standard(code="ISO10380", name="ISO 10380"))
        await session.commit()

    async with api_client(session_factory, principal) as client:
        ascending_response = await client.get(
            "/api/v1/reference/standards",
            params={"sort": "code"},
        )
        descending_response = await client.get(
            "/api/v1/reference/standards",
            params={"sort": "-code"},
        )
        rejected_response = await client.get(
            "/api/v1/reference/standards",
            params={"sort": "deleted_at"},
        )

    assert ascending_response.status_code == 200
    assert [item["code"] for item in ascending_response.json()["items"]] == [
        "AS2683",
        "ISO10380",
    ]
    assert descending_response.status_code == 200
    assert [item["code"] for item in descending_response.json()["items"]] == [
        "ISO10380",
        "AS2683",
    ]
    assert rejected_response.status_code == 400
    assert rejected_response.json()["detail"] == "Unsupported sort field: deleted_at"


@pytest.mark.asyncio
async def test_products_endpoint_filters_by_category_and_search(
    session_factory: async_sessionmaker[AsyncSession],
    seeded_session: dict[str, str],
) -> None:
    principal = Principal(
        user_id="admin-1",
        roles=frozenset({Role.HMS_ADMIN}),
        customer_ids=frozenset(),
    )

    async with api_client(session_factory, principal) as client:
        response = await client.get(
            "/api/v1/products",
            params={"category": "Composite", "search": "fuel"},
        )

    assert response.status_code == 200
    assert response.json()["total"] == 1
    assert response.json()["items"][0]["code"] == "1000GY"
    assert response.json()["items"][0]["standard_code"] == "AS2683"


@pytest.mark.asyncio
async def test_products_endpoint_filters_by_standard_code_and_enabled_state(
    session_factory: async_sessionmaker[AsyncSession],
    seeded_session: dict[str, str],
) -> None:
    principal = Principal(
        user_id="admin-1",
        roles=frozenset({Role.HMS_ADMIN}),
        customer_ids=frozenset(),
    )
    async with session_factory() as session:
        standard = Standard(code="ISO10380", name="ISO 10380")
        disabled_product = Product(
            category="Rubber",
            sub_category="Water",
            code="RUB-DISABLED",
            name="Disabled Rubber Hose",
            standard=standard,
            enabled=False,
        )
        enabled_product = Product(
            category="Rubber",
            sub_category="Water",
            code="RUB-ENABLED",
            name="Enabled Rubber Hose",
            standard=standard,
            enabled=True,
        )
        session.add_all([standard, disabled_product, enabled_product])
        await session.commit()

    async with api_client(session_factory, principal) as client:
        standard_response = await client.get(
            "/api/v1/products",
            params={"standard_code": "ISO10380", "enabled": "true"},
        )
        disabled_response = await client.get(
            "/api/v1/products",
            params={"standard_code": "ISO10380", "enabled": "false"},
        )

    assert standard_response.status_code == 200
    assert [item["code"] for item in standard_response.json()["items"]] == [
        "RUB-ENABLED"
    ]
    assert disabled_response.status_code == 200
    assert [item["code"] for item in disabled_response.json()["items"]] == [
        "RUB-DISABLED"
    ]


@pytest.mark.asyncio
async def test_products_and_assets_support_allow_listed_sorting(
    session_factory: async_sessionmaker[AsyncSession],
    seeded_session: dict[str, str],
) -> None:
    principal = Principal(
        user_id="admin-1",
        roles=frozenset({Role.HMS_ADMIN}),
        customer_ids=frozenset(),
    )

    async with api_client(session_factory, principal) as client:
        product_ascending_response = await client.get(
            "/api/v1/products",
            params={"sort": "code"},
        )
        product_descending_response = await client.get(
            "/api/v1/products",
            params={"sort": "-code"},
        )
        product_rejected_response = await client.get(
            "/api/v1/products",
            params={"sort": "deleted_at"},
        )
        asset_ascending_response = await client.get(
            "/api/v1/assets",
            params={"sort": "asset_number"},
        )
        asset_descending_response = await client.get(
            "/api/v1/assets",
            params={"sort": "-asset_number"},
        )
        asset_rejected_response = await client.get(
            "/api/v1/assets",
            params={"sort": "customer_id"},
        )

    assert product_ascending_response.status_code == 200
    assert [item["code"] for item in product_ascending_response.json()["items"]] == [
        "1000GY",
        "SS1",
    ]
    assert product_descending_response.status_code == 200
    assert [item["code"] for item in product_descending_response.json()["items"]] == [
        "SS1",
        "1000GY",
    ]
    assert product_rejected_response.status_code == 400
    assert (
        product_rejected_response.json()["detail"]
        == "Unsupported sort field: deleted_at"
    )

    assert asset_ascending_response.status_code == 200
    assert [
        item["asset_number"] for item in asset_ascending_response.json()["items"]
    ] == ["997950", "ORIC-100"]
    assert asset_descending_response.status_code == 200
    assert [
        item["asset_number"] for item in asset_descending_response.json()["items"]
    ] == ["ORIC-100", "997950"]
    assert asset_rejected_response.status_code == 400
    assert asset_rejected_response.json()["detail"] == (
        "Unsupported sort field: customer_id"
    )


@pytest.mark.asyncio
async def test_assets_endpoint_searches_and_scopes_customer_user(
    session_factory: async_sessionmaker[AsyncSession],
    seeded_session: dict[str, str],
) -> None:
    principal = Principal(
        user_id="customer-user-1",
        roles=frozenset({Role.CUSTOMER_USER}),
        customer_ids=frozenset({seeded_session["vopak_id"]}),
    )

    async with api_client(session_factory, principal) as client:
        list_response = await client.get("/api/v1/assets", params={"search": "997"})
        hidden_detail_response = await client.get(
            f"/api/v1/assets/{seeded_session['orica_asset_id']}"
        )

    assert list_response.status_code == 200
    assert list_response.json()["total"] == 1
    assert list_response.json()["items"][0]["asset_number"] == "997950"
    assert hidden_detail_response.status_code == 404


@pytest.mark.asyncio
async def test_customer_user_cannot_discover_another_customer_portal_records(
    session_factory: async_sessionmaker[AsyncSession],
    seeded_session: dict[str, str],
) -> None:
    """Customer filters and guessed identifiers cannot bypass server-side scope."""
    async with session_factory() as session:
        orica = await session.get(Customer, seeded_session["orica_id"])
        orica_asset = await session.get(Asset, seeded_session["orica_asset_id"])
        assert orica is not None
        assert orica_asset is not None
        orica_location = CustomerLocation(customer=orica, name="Orica Site")
        orica_asset.location = orica_location
        booking = InspectionBooking(
            customer=orica,
            location=orica_location,
            scheduled_at=datetime.now(UTC),
            scheduled_end_at=datetime.now(UTC) + timedelta(hours=1),
            requested_by_user_id="other-customer-user",
        )
        booking.assets.append(InspectionBookingAsset(asset=orica_asset))
        inspection = Inspection(
            booking=booking,
            asset=orica_asset,
            inspection_type=InspectionType.SERVICE.value,
            status=InspectionStatus.APPROVED.value,
            result="PASS",
            inspector_user_id="inspector-2",
            reviewer_user_id="reviewer-1",
        )
        schedule = RetestSchedule(
            customer=orica,
            asset=orica_asset,
            due_at=date(2027, 1, 1),
            status=RetestScheduleStatus.UPCOMING.value,
        )
        customer_user = User(
            id="customer-user-1",
            oidc_subject="customer-user-1",
            email="customer@example.test",
            role=Role.CUSTOMER_USER.value,
            customer_id=seeded_session["vopak_id"],
        )
        session.add_all([booking, inspection, schedule, customer_user])
        await session.flush()
        certificate = Certificate.issue_from_inspection(
            inspection,
            number="CERT-ORICA-PORTAL-1",
            pdf_object_key="certificates/orica-portal-test.pdf",
            verification_hash="orica-portal-test-hash",
            public_token="orica-portal-test-token",
            issued_by_user_id="reviewer-1",
            valid_until=date(2027, 1, 1),
        )
        other_notification = Notification(
            event_ref="orica-event",
            category=NotificationCategory.CERTIFICATE_ISSUED.value,
            tier=NotificationTier.IMPORTANT.value,
            recipient_type=RecipientType.USER.value,
            recipient_id="other-customer-user",
            channel=NotificationChannel.IN_APP.value,
            template_key="certificate_issued.in_app",
            subject="Orica certificate",
            body="This belongs to Customer B.",
            status=NotificationStatus.SENT.value,
            idempotency_key="f" * 64,
            customer_id=orica.id,
            asset_id=orica_asset.id,
        )
        session.add_all([certificate, other_notification])
        await session.commit()

    principal = Principal(
        user_id="customer-user-1",
        roles=frozenset({Role.CUSTOMER_USER}),
        customer_ids=frozenset({seeded_session["vopak_id"]}),
    )
    customer_b = seeded_session["orica_id"]

    async with api_client(session_factory, principal) as client:
        filtered = await client.get(
            "/api/v1/assets", params={"customer_id": customer_b}
        )
        availability = await client.get(
            "/api/v1/inspection-availability",
            params={
                "customer_id": customer_b,
                "location_id": orica_location.id,
                "local_date": "2027-01-01",
            },
        )
        booking_create = await client.post(
            "/api/v1/inspection-bookings",
            json={
                "customer_id": customer_b,
                "location_id": orica_location.id,
                "asset_ids": [orica_asset.id],
                "availability_quote_id": "not-a-customer-b-quote",
            },
        )
        list_responses = await asyncio.gather(
            client.get(
                "/api/v1/inspection-bookings", params={"customer_id": customer_b}
            ),
            client.get("/api/v1/inspections", params={"customer_id": customer_b}),
            client.get("/api/v1/retest-schedules", params={"customer_id": customer_b}),
            client.get("/api/v1/certificates", params={"customer_id": customer_b}),
        )
        detail_responses = await asyncio.gather(
            client.get(f"/api/v1/customers/{customer_b}"),
            client.get(f"/api/v1/assets/{orica_asset.id}"),
            client.get(f"/api/v1/inspection-bookings/{booking.id}"),
            client.get(f"/api/v1/inspections/{inspection.id}"),
            client.get(f"/api/v1/retest-schedules/{schedule.id}"),
            client.get(f"/api/v1/certificates/{certificate.id}"),
            client.post(f"/api/v1/notifications/{other_notification.id}/read"),
        )

    assert filtered.status_code == 200
    assert filtered.json()["total"] == 0
    assert availability.status_code == 404
    assert booking_create.status_code == 404
    assert all(response.status_code == 200 for response in list_responses)
    assert all(response.json()["total"] == 0 for response in list_responses)
    assert all(response.status_code == 404 for response in detail_responses)


@pytest.mark.asyncio
async def test_assets_endpoint_filters_by_product_location_and_due_range(
    session_factory: async_sessionmaker[AsyncSession],
    seeded_session: dict[str, str],
) -> None:
    principal = Principal(
        user_id="admin-1",
        roles=frozenset({Role.HMS_ADMIN}),
        customer_ids=frozenset(),
    )

    async with api_client(session_factory, principal) as client:
        matching_response = await client.get(
            "/api/v1/assets",
            params={
                "customer_id": seeded_session["vopak_id"],
                "product_id": seeded_session["product_id"],
                "location_id": seeded_session["vopak_location_id"],
                "status": "OVERDUE",
                "due_from": "2023-11-01",
                "due_to": "2023-11-30",
            },
        )
        non_matching_response = await client.get(
            "/api/v1/assets",
            params={
                "customer_id": seeded_session["vopak_id"],
                "product_id": seeded_session["other_product_id"],
                "location_id": seeded_session["vopak_location_id"],
                "status": "OVERDUE",
                "due_from": "2023-11-01",
                "due_to": "2023-11-30",
            },
        )

    assert matching_response.status_code == 200
    assert matching_response.json()["total"] == 1
    assert matching_response.json()["items"][0]["asset_number"] == "997950"
    assert non_matching_response.status_code == 200
    assert non_matching_response.json()["total"] == 0


@pytest.mark.asyncio
async def test_asset_detail_includes_customer_product_location_and_retest_status(
    session_factory: async_sessionmaker[AsyncSession],
    seeded_session: dict[str, str],
) -> None:
    principal = Principal(
        user_id="admin-1",
        roles=frozenset({Role.HMS_ADMIN}),
        customer_ids=frozenset(),
    )

    async with session_factory() as session:
        asset = await session.get(Asset, seeded_session["vopak_asset_id"])
        assert asset is not None
        inspection = Inspection(
            asset=asset,
            inspection_type=InspectionType.SERVICE.value,
            status=InspectionStatus.APPROVED.value,
            result="PASS",
            inspector_user_id="inspector-1",
        )
        session.add(inspection)
        await session.flush()
        session.add(
            Certificate(
                inspection_id=inspection.id,
                asset_id=asset.id,
                number="CERT-ASSET-DETAIL-1",
                pdf_object_key="certificates/asset-detail-test.pdf",
                verification_hash="asset-detail-test-hash",
                public_token="asset-detail-test-token",
                issued_by_user_id="admin-1",
                status=CertificateStatus.ISSUED.value,
            )
        )
        await session.commit()

    async with api_client(session_factory, principal) as client:
        response = await client.get(
            f"/api/v1/assets/{seeded_session['vopak_asset_id']}"
        )

    assert response.status_code == 200
    body = response.json()
    assert body["asset_number"] == "997950"
    assert body["customer"]["code"] == "VOPA"
    assert body["product"]["code"] == "1000GY"
    assert body["location"]["name"] == "Site A"
    assert body["location"]["address_1"] == "1 Friendship Road"
    assert body["location"]["address_2"] == "Bay 3"
    assert body["retest_schedule"]["status"] == "OVERDUE"
    assert body["inspection_history"][0]["inspection_type"] == "SERVICE"
    assert body["inspection_history"][0]["result"] == "PASS"
    assert body["certificate_history"][0]["number"] == "CERT-ASSET-DETAIL-1"


@pytest.mark.asyncio
async def test_customer_user_cannot_create_reference_standard(
    session_factory: async_sessionmaker[AsyncSession],
    seeded_session: dict[str, str],
) -> None:
    principal = Principal(
        user_id="customer-user-1",
        roles=frozenset({Role.CUSTOMER_USER}),
        customer_ids=frozenset({seeded_session["vopak_id"]}),
    )

    async with api_client(session_factory, principal) as client:
        response = await client.post(
            "/api/v1/reference/standards",
            json={"code": "ISO10380", "name": "ISO 10380", "enabled": True},
        )
        catalog_response = await client.post(
            "/api/v1/reference/catalog/materials",
            json={"code": "CARBON_STEEL", "name": "Carbon steel", "enabled": True},
        )

    assert response.status_code == 403
    assert catalog_response.status_code == 403


@pytest.mark.asyncio
async def test_customers_endpoint_scopes_customer_user(
    session_factory: async_sessionmaker[AsyncSession],
    seeded_session: dict[str, str],
) -> None:
    principal = Principal(
        user_id="customer-user-1",
        roles=frozenset({Role.CUSTOMER_USER}),
        customer_ids=frozenset({seeded_session["vopak_id"]}),
    )

    async with api_client(session_factory, principal) as client:
        list_response = await client.get("/api/v1/customers")
        visible_detail_response = await client.get(
            f"/api/v1/customers/{seeded_session['vopak_id']}"
        )
        hidden_detail_response = await client.get(
            f"/api/v1/customers/{seeded_session['orica_id']}"
        )

    assert list_response.status_code == 200
    assert list_response.json()["total"] == 1
    assert list_response.json()["items"][0]["code"] == "VOPA"
    assert visible_detail_response.status_code == 200
    assert visible_detail_response.json()["locations"][0]["name"] == "Site A"
    assert visible_detail_response.json()["contacts"][0]["name"] == "Retest Coordinator"
    assert hidden_detail_response.status_code == 404


@pytest.mark.asyncio
async def test_customers_endpoint_supports_allow_listed_sorting(
    session_factory: async_sessionmaker[AsyncSession],
    seeded_session: dict[str, str],
) -> None:
    principal = Principal(
        user_id="admin-1",
        roles=frozenset({Role.HMS_ADMIN}),
        customer_ids=frozenset(),
    )

    async with api_client(session_factory, principal) as client:
        ascending_response = await client.get(
            "/api/v1/customers",
            params={"sort": "name"},
        )
        descending_response = await client.get(
            "/api/v1/customers",
            params={"sort": "-name"},
        )
        rejected_response = await client.get(
            "/api/v1/customers",
            params={"sort": "deleted_at"},
        )

    assert ascending_response.status_code == 200
    assert [item["name"] for item in ascending_response.json()["items"]] == [
        "Orica",
        "Vopak",
    ]
    assert descending_response.status_code == 200
    assert [item["name"] for item in descending_response.json()["items"]] == [
        "Vopak",
        "Orica",
    ]
    assert rejected_response.status_code == 400
    assert rejected_response.json()["detail"] == "Unsupported sort field: deleted_at"


@pytest.mark.asyncio
async def test_customer_user_cannot_create_customer(
    session_factory: async_sessionmaker[AsyncSession],
    seeded_session: dict[str, str],
) -> None:
    principal = Principal(
        user_id="customer-user-1",
        roles=frozenset({Role.CUSTOMER_USER}),
        customer_ids=frozenset({seeded_session["vopak_id"]}),
    )

    async with api_client(session_factory, principal) as client:
        response = await client.post(
            "/api/v1/customers",
            json={
                "code": "NEWC",
                "name": "New Customer",
                "locations": [{"name": "Head office"}],
            },
        )

    assert response.status_code == 403


@pytest.mark.asyncio
async def test_create_customer_writes_sync_change_and_audit_event(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    principal = Principal(
        user_id="admin-1",
        roles=frozenset({Role.HMS_ADMIN}),
        customer_ids=frozenset(),
    )

    async with api_client(session_factory, principal) as client:
        response = await client.post(
            "/api/v1/customers",
            json={
                "code": " acme ",
                "name": " ACME Mining ",
                "notes": "Preferred contact before scheduling retests.",
                "retest_enabled": True,
                "default_retest_months": 6,
                "locations": [{"name": "Head office"}],
            },
        )

    assert response.status_code == 201
    body = response.json()
    assert body["code"] == "ACME"
    assert body["name"] == "ACME Mining"
    assert body["notes"] == "Preferred contact before scheduling retests."
    assert body["retest_enabled"] is True
    assert body["default_retest_months"] == 6
    assert [item["name"] for item in body["locations"]] == ["Head office"]
    assert body["contacts"] == []

    async with session_factory() as session:
        customer = (
            await session.scalars(select(Customer).where(Customer.code == "ACME"))
        ).one()
        sync_change = (
            await session.scalars(
                select(SyncChange).where(SyncChange.entity == "Customer")
            )
        ).one()
        audit_event = (
            await session.scalars(
                select(AuditEvent).where(AuditEvent.action == "customer.created")
            )
        ).one()

        assert customer.version == 1
        assert customer.name == "ACME Mining"
        assert customer.notes == "Preferred contact before scheduling retests."
        assert sync_change.entity == "Customer"
        assert sync_change.entity_id == customer.id
        assert sync_change.op == "create"
        assert sync_change.version == 1
        assert audit_event.actor_id == "admin-1"
        assert audit_event.action == "customer.created"
        assert audit_event.entity == "Customer"
        assert audit_event.entity_id == customer.id
        assert audit_event.before is None
        assert audit_event.after is not None
        assert audit_event.after["code"] == "ACME"
        assert audit_event.after["notes"] == (
            "Preferred contact before scheduling retests."
        )
    assert await verify_audit_chain(session)


@pytest.mark.asyncio
async def test_customer_profile_create_and_update_keeps_requirements_per_location(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    principal = Principal(
        user_id="admin-1",
        roles=frozenset({Role.HMS_ADMIN}),
        customer_ids=frozenset(),
    )

    async with api_client(session_factory, principal) as client:
        create_response = await client.post(
            "/api/v1/customers",
            json={
                "name": "Summit Marine Group",
                "locations": [
                    {
                        "name": "Newcastle operations yard",
                        "ppe_requirements": ["High Vis", "Safety Boots"],
                        "additional_requirements": ["2-way radio"],
                    },
                    {
                        "name": "Kooragang workshop",
                        "ppe_requirements": ["Hard Hat"],
                        "additional_requirements": ["Vehicle Site Approval"],
                    },
                ],
            },
        )

        assert create_response.status_code == 201
        created = create_response.json()
        assert created["code"].startswith("CUST-")
        assert [location["name"] for location in created["locations"]] == [
            "Kooragang workshop",
            "Newcastle operations yard",
        ]
        locations = {location["name"]: location for location in created["locations"]}
        assert locations["Newcastle operations yard"]["ppe_requirements"] == [
            "High Vis",
            "Safety Boots",
        ]
        assert locations["Kooragang workshop"]["additional_requirements"] == [
            "Vehicle Site Approval"
        ]

        location_id = created["locations"][0]["id"]
        rename_response = await client.patch(
            f"/api/v1/customers/{created['id']}/locations/{location_id}",
            json={"name": "Kooragang service workshop"},
        )
        add_response = await client.post(
            f"/api/v1/customers/{created['id']}/locations",
            json={
                "name": "Port of Newcastle berth",
                "ppe_requirements": ["Safety Glasses"],
                "additional_requirements": ["Vehicle Site Approval"],
            },
        )
        update_response = await client.patch(
            f"/api/v1/customers/{created['id']}",
            headers={"If-Match": '"1"'},
            json={"name": "Summit Marine Services"},
        )
        nested_response = await client.patch(
            f"/api/v1/customers/{created['id']}",
            json={"locations": [{"name": "Sneaked in"}]},
        )

    assert rename_response.status_code == 200
    assert add_response.status_code == 201
    # Locations change through their own endpoints only: one path, one set of rules.
    assert nested_response.status_code == 422
    assert update_response.status_code == 200
    updated = update_response.json()
    assert updated["name"] == "Summit Marine Services"
    locations = {location["name"]: location for location in updated["locations"]}
    assert set(locations) == {
        "Kooragang service workshop",
        "Newcastle operations yard",
        "Port of Newcastle berth",
    }
    assert locations["Port of Newcastle berth"]["ppe_requirements"] == [
        "Safety Glasses"
    ]
    assert locations["Port of Newcastle berth"]["additional_requirements"] == [
        "Vehicle Site Approval"
    ]
    assert locations["Kooragang service workshop"]["ppe_requirements"] == ["Hard Hat"]
    assert locations["Kooragang service workshop"]["additional_requirements"] == [
        "Vehicle Site Approval"
    ]


@pytest.mark.asyncio
async def test_customer_profile_rejects_unknown_site_requirements(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    principal = Principal(
        user_id="admin-1",
        roles=frozenset({Role.HMS_ADMIN}),
        customer_ids=frozenset(),
    )

    async with api_client(session_factory, principal) as client:
        response = await client.post(
            "/api/v1/customers",
            json={
                "name": "Validation Test Customer",
                "locations": [
                    {
                        "name": "Validation site",
                        "ppe_requirements": ["Unapproved protective item"],
                    }
                ],
            },
        )

    assert response.status_code == 422


@pytest.mark.asyncio
async def test_update_customer_writes_sync_change_and_audit_event(
    session_factory: async_sessionmaker[AsyncSession],
    seeded_session: dict[str, str],
) -> None:
    principal = Principal(
        user_id="admin-1",
        roles=frozenset({Role.HMS_ADMIN}),
        customer_ids=frozenset(),
    )

    async with api_client(session_factory, principal) as client:
        response = await client.patch(
            f"/api/v1/customers/{seeded_session['vopak_id']}",
            json={
                "name": "Vopak Updated",
                "notes": "Retest window confirmed with site supervisor.",
                "retest_enabled": True,
                "default_retest_months": 12,
            },
        )

    assert response.status_code == 200
    assert response.json()["name"] == "Vopak Updated"
    assert response.json()["notes"] == "Retest window confirmed with site supervisor."
    assert response.json()["retest_enabled"] is True
    assert response.json()["default_retest_months"] == 12

    async with session_factory() as session:
        customer = await session.get(Customer, seeded_session["vopak_id"])
        sync_change = (await session.scalars(select(SyncChange))).one()
        audit_event = (await session.scalars(select(AuditEvent))).one()

        assert customer is not None
        assert customer.version == 2
        assert customer.name == "Vopak Updated"
        assert customer.notes == "Retest window confirmed with site supervisor."
        assert sync_change.entity == "Customer"
        assert sync_change.op == "update"
        assert sync_change.version == 2
        assert audit_event.action == "customer.updated"
        assert audit_event.before is not None
        assert audit_event.before["name"] == "Vopak"
        assert audit_event.after is not None
        assert audit_event.after["name"] == "Vopak Updated"
        assert audit_event.after["notes"] == (
            "Retest window confirmed with site supervisor."
        )
        assert await verify_audit_chain(session)


@pytest.mark.asyncio
async def test_customer_detail_returns_etag_and_patch_enforces_if_match(
    session_factory: async_sessionmaker[AsyncSession],
    seeded_session: dict[str, str],
) -> None:
    principal = Principal(
        user_id="admin-1",
        roles=frozenset({Role.HMS_ADMIN}),
        customer_ids=frozenset(),
    )

    async with api_client(session_factory, principal) as client:
        detail_response = await client.get(
            f"/api/v1/customers/{seeded_session['vopak_id']}"
        )
        stale_response = await client.patch(
            f"/api/v1/customers/{seeded_session['vopak_id']}",
            headers={"If-Match": '"0"'},
            json={"name": "Stale Name"},
        )
        update_response = await client.patch(
            f"/api/v1/customers/{seeded_session['vopak_id']}",
            headers={"If-Match": '"1"'},
            json={"name": "Vopak Matched"},
        )

    assert detail_response.status_code == 200
    assert detail_response.headers.get("etag") == '"1"'
    assert stale_response.status_code == 412
    assert stale_response.json()["detail"] == "Resource version does not match"
    assert update_response.status_code == 200
    assert update_response.headers["etag"] == '"2"'
    assert update_response.json()["name"] == "Vopak Matched"

    async with session_factory() as session:
        customer = await session.get(Customer, seeded_session["vopak_id"])
        sync_change = (await session.scalars(select(SyncChange))).one()
        audit_event = (await session.scalars(select(AuditEvent))).one()

        assert customer is not None
        assert customer.version == 2
        assert customer.name == "Vopak Matched"
        assert sync_change.op == "update"
        assert sync_change.version == 2
        assert audit_event.action == "customer.updated"
        assert audit_event.after is not None
        assert audit_event.after["name"] == "Vopak Matched"


@pytest.mark.asyncio
async def test_soft_delete_customer_writes_tombstone_sync_and_audit(
    customer_deletion_enabled: None,
    session_factory: async_sessionmaker[AsyncSession],
    seeded_session: dict[str, str],
) -> None:
    principal = Principal(
        user_id="admin-1",
        roles=frozenset({Role.SUPER_ADMIN}),
        customer_ids=frozenset(),
    )
    async with session_factory() as session:
        temporary = Customer(code="TEMP", name="Temporary", archived_at=utc_now())
        session.add(temporary)
        await session.commit()
        temporary_id = temporary.id

    async with api_client(session_factory, principal) as client:
        check = await client.get(f"/api/v1/customers/{temporary_id}/deletion-check")
        delete_response = await client.post(
            f"/api/v1/customers/{temporary_id}/delete-with-history",
            json={
                "confirm_name": "Temporary",
                "impact_fingerprint": check.json()["fingerprint"],
            },
        )
        list_response = await client.get("/api/v1/customers")

    assert delete_response.status_code == 200
    assert list_response.status_code == 200
    assert {item["code"] for item in list_response.json()["items"]} == {
        "VOPA",
        "ORIC",
    }

    async with session_factory() as session:
        customer = await session.get(Customer, temporary_id)
        sync_change = (await session.scalars(select(SyncChange))).one()
        audit_event = (
            await session.scalars(
                select(AuditEvent).where(AuditEvent.action == "customer.deleted")
            )
        ).one()
        batch_event = (
            await session.scalars(
                select(AuditEvent).where(
                    AuditEvent.action == "customer.deleted_with_history"
                )
            )
        ).one()

        assert batch_event.entity == "CustomerDeletionBatch"
        assert customer is not None
        assert customer.deleted_at is not None
        assert customer.version == 2
        assert sync_change.entity == "Customer"
        assert sync_change.entity_id == customer.id
        assert sync_change.op == "delete"
        assert sync_change.version == 2
        assert audit_event.action == "customer.deleted"
        assert audit_event.entity == "Customer"
        assert audit_event.entity_id == customer.id
        assert audit_event.before is not None
        assert audit_event.before["name"] == "Temporary"
        assert audit_event.after is not None
        assert audit_event.after["deleted_at"] is not None
        assert await verify_audit_chain(session)


@pytest.mark.asyncio
async def test_customer_user_cannot_delete_customer(
    session_factory: async_sessionmaker[AsyncSession],
    seeded_session: dict[str, str],
) -> None:
    principal = Principal(
        user_id="customer-user-1",
        roles=frozenset({Role.CUSTOMER_USER}),
        customer_ids=frozenset({seeded_session["vopak_id"]}),
    )

    async with api_client(session_factory, principal) as client:
        response = await client.post(
            f"/api/v1/customers/{seeded_session['vopak_id']}/delete-with-history",
            json={"confirm_name": "Vopak", "impact_fingerprint": "0" * 64},
        )

    assert response.status_code == 403


@pytest.mark.asyncio
async def test_create_and_update_customer_location_writes_audit_and_sync(
    session_factory: async_sessionmaker[AsyncSession],
    seeded_session: dict[str, str],
) -> None:
    principal = Principal(
        user_id="admin-1",
        roles=frozenset({Role.HMS_ADMIN}),
        customer_ids=frozenset(),
    )

    async with api_client(session_factory, principal) as client:
        create_response = await client.post(
            f"/api/v1/customers/{seeded_session['vopak_id']}/locations",
            json={
                "name": "Newcastle Depot",
                "address_1": "1 Wharf Road",
                "city": "Newcastle",
                "state": "NSW",
                "country": "AU",
            },
        )
        assert create_response.status_code == 201
        location_id = create_response.json()["id"]
        update_response = await client.patch(
            f"/api/v1/customers/{seeded_session['vopak_id']}/locations/{location_id}",
            json={"city": "Carrington", "address_2": "Gate 3"},
        )

    assert create_response.json()["name"] == "Newcastle Depot"
    assert update_response.status_code == 200
    assert update_response.json()["city"] == "Carrington"
    assert update_response.json()["address_2"] == "Gate 3"

    async with session_factory() as session:
        location = await session.get(CustomerLocation, location_id)
        sync_changes = (
            await session.scalars(select(SyncChange).order_by(SyncChange.seq))
        ).all()
        audit_events = (
            await session.scalars(select(AuditEvent).order_by(AuditEvent.sequence))
        ).all()

        assert location is not None
        assert location.version == 2
        assert location.customer_id == seeded_session["vopak_id"]
        assert [change.entity for change in sync_changes] == [
            "CustomerLocation",
            "CustomerLocation",
        ]
        assert [change.op for change in sync_changes] == ["create", "update"]
        assert [event.action for event in audit_events] == [
            "customer_location.created",
            "customer_location.updated",
        ]
        assert audit_events[1].before is not None
        assert audit_events[1].before["city"] == "Newcastle"
        assert audit_events[1].after is not None
        assert audit_events[1].after["city"] == "Carrington"
    assert await verify_audit_chain(session)


@pytest.mark.asyncio
async def test_customer_location_returns_site_contact_details(
    session_factory: async_sessionmaker[AsyncSession],
    seeded_session: dict[str, str],
) -> None:
    principal = Principal(
        user_id="admin-1",
        roles=frozenset({Role.HMS_ADMIN}),
        customer_ids=frozenset(),
    )

    async with api_client(session_factory, principal) as client:
        response = await client.post(
            f"/api/v1/customers/{seeded_session['vopak_id']}/locations",
            json={
                "name": "Newcastle Depot",
                "site_contact_name": "Alex Nguyen",
                "site_contact_mobile": "+61 412 345 678",
                "site_contact_email": "alex.nguyen@example.test",
            },
        )

    assert response.status_code == 201
    assert response.json()["site_contact_name"] == "Alex Nguyen"
    assert response.json()["site_contact_mobile"] == "+61 412 345 678"
    assert response.json()["site_contact_email"] == "alex.nguyen@example.test"

    async with api_client(session_factory, principal) as client:
        update_response = await client.patch(
            f"/api/v1/customers/{seeded_session['vopak_id']}/locations/"
            f"{response.json()['id']}",
            json={
                "name": "Newcastle Depot",
                "site_contact_name": "Morgan Lee",
                "site_contact_mobile": "+61 401 222 333",
                "site_contact_email": "morgan.lee@example.test",
            },
        )

    assert update_response.status_code == 200
    updated_location = update_response.json()
    assert updated_location["site_contact_name"] == "Morgan Lee"


@pytest.mark.asyncio
async def test_create_asset_requires_a_customer_location(
    session_factory: async_sessionmaker[AsyncSession],
    seeded_session: dict[str, str],
) -> None:
    principal = Principal(
        user_id="admin-1",
        roles=frozenset({Role.HMS_ADMIN}),
        customer_ids=frozenset(),
    )

    async with api_client(session_factory, principal) as client:
        response = await client.post(
            "/api/v1/assets",
            json={
                "customer_id": seeded_session["vopak_id"],
                "product_id": seeded_session["product_id"],
                "asset_number": "NO-LOCATION",
            },
        )

    assert response.status_code == 422
    assert response.json()["detail"] == "Asset location is required"


@pytest.mark.asyncio
async def test_update_asset_cannot_clear_its_location(
    session_factory: async_sessionmaker[AsyncSession],
    seeded_session: dict[str, str],
) -> None:
    principal = Principal(
        user_id="admin-1",
        roles=frozenset({Role.HMS_ADMIN}),
        customer_ids=frozenset(),
    )

    async with api_client(session_factory, principal) as client:
        response = await client.patch(
            f"/api/v1/assets/{seeded_session['vopak_asset_id']}",
            json={"location_id": None},
        )

    assert response.status_code == 422
    assert response.json()["detail"] == "Asset location is required"


@pytest.mark.asyncio
async def test_soft_delete_customer_location_writes_tombstone_sync_and_audit(
    session_factory: async_sessionmaker[AsyncSession],
    seeded_session: dict[str, str],
) -> None:
    principal = Principal(
        user_id="admin-1",
        roles=frozenset({Role.SUPER_ADMIN}),
        customer_ids=frozenset(),
    )

    async with session_factory() as session:
        spare = CustomerLocation(customer_id=seeded_session["vopak_id"], name="Site B")
        session.add(spare)
        await session.commit()
        spare_id = spare.id

    async with api_client(session_factory, principal) as client:
        delete_response = await client.delete(
            "/api/v1/customers/"
            f"{seeded_session['vopak_id']}/locations/{spare_id}"
        )
        customer_response = await client.get(
            f"/api/v1/customers/{seeded_session['vopak_id']}"
        )

    assert delete_response.status_code == 204
    assert customer_response.status_code == 200
    assert [item["name"] for item in customer_response.json()["locations"]] == [
        "Site A"
    ]

    async with session_factory() as session:
        location = await session.get(CustomerLocation, spare_id)
        sync_change = (await session.scalars(select(SyncChange))).one()
        audit_event = (await session.scalars(select(AuditEvent))).one()

        assert location is not None
        assert location.deleted_at is not None
        assert location.version == 2
        assert sync_change.entity == "CustomerLocation"
        assert sync_change.entity_id == location.id
        assert sync_change.op == "delete"
        assert sync_change.version == 2
        assert audit_event.action == "customer_location.deleted"
        assert audit_event.before is not None
        assert audit_event.before["name"] == "Site B"
        assert audit_event.after is not None
        assert audit_event.after["deleted_at"] is not None
        assert await verify_audit_chain(session)


@pytest.mark.asyncio
async def test_create_and_update_customer_contact_writes_audit_and_sync(
    session_factory: async_sessionmaker[AsyncSession],
    seeded_session: dict[str, str],
) -> None:
    principal = Principal(
        user_id="admin-1",
        roles=frozenset({Role.HMS_ADMIN}),
        customer_ids=frozenset(),
    )

    async with api_client(session_factory, principal) as client:
        create_response = await client.post(
            f"/api/v1/customers/{seeded_session['vopak_id']}/contacts",
            json={
                "name": "Jane Manager",
                "email": " jane.manager@example.com ",
                "phone": "+61 2 5555 0200",
                "role": "Maintenance Manager",
                "receives_retest_reminders": True,
            },
        )
        assert create_response.status_code == 201
        contact_id = create_response.json()["id"]
        update_response = await client.patch(
            f"/api/v1/customers/{seeded_session['vopak_id']}/contacts/{contact_id}",
            json={"role": "Operations Manager", "receives_retest_reminders": False},
        )

    assert create_response.json()["email"] == "jane.manager@example.com"
    assert update_response.status_code == 200
    assert update_response.json()["role"] == "Operations Manager"
    assert update_response.json()["receives_retest_reminders"] is False

    async with session_factory() as session:
        contact = await session.get(CustomerContact, contact_id)
        sync_changes = (
            await session.scalars(select(SyncChange).order_by(SyncChange.seq))
        ).all()
        audit_events = (
            await session.scalars(select(AuditEvent).order_by(AuditEvent.sequence))
        ).all()

        assert contact is not None
        assert contact.version == 2
        assert contact.customer_id == seeded_session["vopak_id"]
        assert [change.entity for change in sync_changes] == [
            "CustomerContact",
            "CustomerContact",
        ]
        assert [change.op for change in sync_changes] == ["create", "update"]
        assert [event.action for event in audit_events] == [
            "customer_contact.created",
            "customer_contact.updated",
        ]
        assert audit_events[1].before is not None
        assert audit_events[1].before["role"] == "Maintenance Manager"
        assert audit_events[1].after is not None
        assert audit_events[1].after["role"] == "Operations Manager"
        assert await verify_audit_chain(session)


@pytest.mark.asyncio
async def test_soft_delete_customer_contact_writes_tombstone_sync_and_audit(
    session_factory: async_sessionmaker[AsyncSession],
    seeded_session: dict[str, str],
) -> None:
    principal = Principal(
        user_id="admin-1",
        roles=frozenset({Role.SUPER_ADMIN}),
        customer_ids=frozenset(),
    )

    async with api_client(session_factory, principal) as client:
        delete_response = await client.delete(
            "/api/v1/customers/"
            f"{seeded_session['vopak_id']}/contacts/"
            f"{seeded_session['vopak_contact_id']}"
        )
        customer_response = await client.get(
            f"/api/v1/customers/{seeded_session['vopak_id']}"
        )

    assert delete_response.status_code == 204
    assert customer_response.status_code == 200
    assert customer_response.json()["contacts"] == []

    async with session_factory() as session:
        contact = await session.get(CustomerContact, seeded_session["vopak_contact_id"])
        sync_change = (await session.scalars(select(SyncChange))).one()
        audit_event = (await session.scalars(select(AuditEvent))).one()

        assert contact is not None
        assert contact.deleted_at is not None
        assert contact.version == 2
        assert sync_change.entity == "CustomerContact"
        assert sync_change.entity_id == contact.id
        assert sync_change.op == "delete"
        assert sync_change.version == 2
        assert audit_event.action == "customer_contact.deleted"
        assert audit_event.before is not None
        assert audit_event.before["name"] == "Retest Coordinator"
        assert audit_event.after is not None
        assert audit_event.after["deleted_at"] is not None
        assert await verify_audit_chain(session)


@pytest.mark.asyncio
async def test_create_reference_standard_writes_sync_change_and_audit_event(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    principal = Principal(
        user_id="admin-1",
        roles=frozenset({Role.HMS_ADMIN}),
        customer_ids=frozenset(),
    )

    async with api_client(session_factory, principal) as client:
        response = await client.post(
            "/api/v1/reference/standards",
            json={"code": "ISO10380", "name": "ISO 10380", "enabled": True},
        )

    assert response.status_code == 201
    assert response.json()["code"] == "ISO10380"

    async with session_factory() as session:
        standard = (
            await session.scalars(select(Standard).where(Standard.code == "ISO10380"))
        ).one()
        sync_change = (await session.scalars(select(SyncChange))).one()
        audit_event = (await session.scalars(select(AuditEvent))).one()

        assert standard.version == 1
        assert sync_change.entity == "Standard"
        assert sync_change.entity_id == standard.id
        assert sync_change.op == "create"
        assert sync_change.version == 1
        assert audit_event.actor_id == "admin-1"
        assert audit_event.action == "standard.created"
        assert audit_event.entity == "Standard"
        assert audit_event.entity_id == standard.id
        assert audit_event.before is None
        assert audit_event.after is not None
        assert audit_event.after["code"] == "ISO10380"
        assert await verify_audit_chain(session)


@pytest.mark.asyncio
async def test_update_reference_standard_writes_sync_change_and_audit_event(
    session_factory: async_sessionmaker[AsyncSession],
    seeded_session: dict[str, str],
) -> None:
    principal = Principal(
        user_id="admin-1",
        roles=frozenset({Role.HMS_ADMIN}),
        customer_ids=frozenset(),
    )

    async with session_factory() as session:
        standard_id = (
            await session.scalars(select(Standard.id).where(Standard.code == "AS2683"))
        ).one()

    async with api_client(session_factory, principal) as client:
        response = await client.patch(
            f"/api/v1/reference/standards/{standard_id}",
            json={"name": "AS 2683:2020", "enabled": False},
        )

    assert response.status_code == 200
    assert response.json()["name"] == "AS 2683:2020"

    async with session_factory() as session:
        standard = await session.get(Standard, standard_id)
        sync_change = (await session.scalars(select(SyncChange))).one()
        audit_event = (await session.scalars(select(AuditEvent))).one()

        assert standard is not None
        assert standard.version == 2
        assert standard.enabled is False
        assert sync_change.entity == "Standard"
        assert sync_change.op == "update"
        assert sync_change.version == 2
        assert audit_event.action == "standard.updated"
        assert audit_event.before is not None
        assert audit_event.before["name"] == "AS2683"
        assert audit_event.after is not None
        assert audit_event.after["name"] == "AS 2683:2020"
        assert await verify_audit_chain(session)


@pytest.mark.asyncio
async def test_soft_delete_reference_standard_writes_tombstone_sync_and_audit(
    session_factory: async_sessionmaker[AsyncSession],
    seeded_session: dict[str, str],
) -> None:
    principal = Principal(
        user_id="admin-1",
        roles=frozenset({Role.SUPER_ADMIN}),
        customer_ids=frozenset(),
    )
    async with session_factory() as session:
        standard_id = (
            await session.scalars(select(Standard.id).where(Standard.code == "AS2683"))
        ).one()

    async with session_factory() as session:
        for product in (await session.scalars(select(Product))).all():
            product.deleted_at = utc_now()
        await session.commit()

    async with api_client(session_factory, principal) as client:
        delete_response = await client.delete(
            f"/api/v1/reference/standards/{standard_id}"
        )
        list_response = await client.get("/api/v1/reference/standards")

    assert delete_response.status_code == 204
    assert list_response.status_code == 200
    assert list_response.json()["items"] == []

    async with session_factory() as session:
        standard = await session.get(Standard, standard_id)
        sync_change = (await session.scalars(select(SyncChange))).one()
        audit_event = (await session.scalars(select(AuditEvent))).one()

        assert standard is not None
        assert standard.deleted_at is not None
        assert standard.version == 2
        assert sync_change.entity == "Standard"
        assert sync_change.entity_id == standard.id
        assert sync_change.op == "delete"
        assert sync_change.version == 2
        assert audit_event.action == "standard.deleted"
        assert audit_event.before is not None
        assert audit_event.before["code"] == "AS2683"
        assert audit_event.after is not None
        assert audit_event.after["deleted_at"] is not None
        assert await verify_audit_chain(session)


@pytest.mark.asyncio
async def test_create_product_links_standard_and_writes_audit(
    session_factory: async_sessionmaker[AsyncSession],
    seeded_session: dict[str, str],
) -> None:
    principal = Principal(
        user_id="admin-1",
        roles=frozenset({Role.HMS_ADMIN}),
        customer_ids=frozenset(),
    )
    async with session_factory() as session:
        standard_id = (
            await session.scalars(select(Standard.id).where(Standard.code == "AS2683"))
        ).one()

    async with api_client(session_factory, principal) as client:
        response = await client.post(
            "/api/v1/products",
            json={
                "category": "Rubber",
                "sub_category": "Water",
                "code": "RUB-WATER",
                "name": "Rubber Water Hose",
                "standard_id": standard_id,
                "enabled": True,
            },
        )

    assert response.status_code == 201
    assert response.json()["code"] == "RUB-WATER"
    assert response.json()["standard_code"] == "AS2683"

    async with session_factory() as session:
        product = (
            await session.scalars(select(Product).where(Product.code == "RUB-WATER"))
        ).one()
        sync_change = (
            await session.scalars(
                select(SyncChange).where(SyncChange.entity == "Product")
            )
        ).one()
        audit_event = (
            await session.scalars(
                select(AuditEvent).where(AuditEvent.entity == "Product")
            )
        ).one()

        assert product.standard_id == standard_id
        assert sync_change.op == "create"
        assert sync_change.entity_id == product.id
        assert audit_event.action == "product.created"
        assert await verify_audit_chain(session)


@pytest.mark.asyncio
async def test_update_product_writes_sync_change_and_audit_event(
    session_factory: async_sessionmaker[AsyncSession],
    seeded_session: dict[str, str],
) -> None:
    principal = Principal(
        user_id="admin-1",
        roles=frozenset({Role.HMS_ADMIN}),
        customer_ids=frozenset(),
    )
    async with session_factory() as session:
        product_id = (
            await session.scalars(select(Product.id).where(Product.code == "1000GY"))
        ).one()

    async with api_client(session_factory, principal) as client:
        response = await client.patch(
            f"/api/v1/products/{product_id}",
            json={"name": "FUELFLEX GREEN UPDATED", "enabled": False},
        )

    assert response.status_code == 200
    assert response.json()["name"] == "FUELFLEX GREEN UPDATED"

    async with session_factory() as session:
        product = await session.get(Product, product_id)
        sync_change = (
            await session.scalars(
                select(SyncChange).where(SyncChange.entity == "Product")
            )
        ).one()
        audit_event = (
            await session.scalars(
                select(AuditEvent).where(AuditEvent.entity == "Product")
            )
        ).one()

        assert product is not None
        assert product.version == 2
        assert product.enabled is False
        assert sync_change.op == "update"
        assert sync_change.version == 2
        assert audit_event.action == "product.updated"
        assert audit_event.before is not None
        assert audit_event.before["name"] == "FUELFLEX GREEN"
        assert audit_event.after is not None
        assert audit_event.after["name"] == "FUELFLEX GREEN UPDATED"
        assert await verify_audit_chain(session)


@pytest.mark.asyncio
async def test_soft_delete_product_writes_tombstone_sync_and_audit(
    session_factory: async_sessionmaker[AsyncSession],
    seeded_session: dict[str, str],
) -> None:
    principal = Principal(
        user_id="admin-1",
        roles=frozenset({Role.SUPER_ADMIN}),
        customer_ids=frozenset(),
    )

    async with session_factory() as session:
        asset = await session.get(Asset, seeded_session["vopak_asset_id"])
        assert asset is not None
        asset.deleted_at = utc_now()
        await session.commit()

    async with api_client(session_factory, principal) as client:
        delete_response = await client.delete(
            f"/api/v1/products/{seeded_session['product_id']}"
        )
        list_response = await client.get("/api/v1/products")

    assert delete_response.status_code == 204
    assert list_response.status_code == 200
    assert list_response.json()["total"] == 1
    assert {item["code"] for item in list_response.json()["items"]} == {"SS1"}

    async with session_factory() as session:
        product = await session.get(Product, seeded_session["product_id"])
        sync_change = (await session.scalars(select(SyncChange))).one()
        audit_event = (await session.scalars(select(AuditEvent))).one()

        assert product is not None
        assert product.deleted_at is not None
        assert product.version == 2
        assert sync_change.entity == "Product"
        assert sync_change.entity_id == product.id
        assert sync_change.op == "delete"
        assert sync_change.version == 2
        assert audit_event.action == "product.deleted"
        assert audit_event.before is not None
        assert audit_event.before["name"] == "FUELFLEX GREEN"
        assert audit_event.after is not None
        assert audit_event.after["deleted_at"] is not None
        assert await verify_audit_chain(session)


@pytest.mark.asyncio
async def test_customer_user_cannot_create_asset(
    session_factory: async_sessionmaker[AsyncSession],
    seeded_session: dict[str, str],
) -> None:
    principal = Principal(
        user_id="customer-user-1",
        roles=frozenset({Role.CUSTOMER_USER}),
        customer_ids=frozenset({seeded_session["vopak_id"]}),
    )

    async with api_client(session_factory, principal) as client:
        response = await client.post(
            "/api/v1/assets",
            json={
                "customer_id": seeded_session["vopak_id"],
                "product_id": seeded_session["product_id"],
                "asset_number": "NEW-100",
                "lifecycle_status": "IN_SERVICE",
            },
        )

    assert response.status_code == 403


@pytest.mark.asyncio
async def test_create_asset_with_retest_schedule_writes_audit_and_sync(
    session_factory: async_sessionmaker[AsyncSession],
    seeded_session: dict[str, str],
) -> None:
    principal = Principal(
        user_id="admin-1",
        roles=frozenset({Role.HMS_ADMIN}),
        customer_ids=frozenset(),
    )

    async with api_client(session_factory, principal) as client:
        response = await client.post(
            "/api/v1/assets",
            json={
                "customer_id": seeded_session["vopak_id"],
                "location_id": seeded_session["vopak_location_id"],
                "product_id": seeded_session["product_id"],
                "asset_number": "NEW-100",
                "customer_serial_no": "SER-100",
                "tag": "HMS-NEW-100",
                "lifecycle_status": "DUE",
                "manufacture_date": "2026-01-15",
                "next_retest_due_at": "2026-07-15",
                "notes": "Install on Bay 3 manifold before first retest.",
                "length_m": "6.100",
                "retest_schedule": {
                    "due_at": "2026-07-15",
                    "status": "DUE",
                    "reminder_interval_days": 30,
                    "escalation_interval_days": 7,
                },
                "a_end": {
                    "fitting": "Camlock M",
                    "size": "2 inch",
                },
                "b_end": {
                    "fitting": "Flange W",
                    "size": "2 inch",
                },
            },
        )

    assert response.status_code == 201
    body = response.json()
    assert body["asset_number"] == "NEW-100"
    assert body["notes"] == "Install on Bay 3 manifold before first retest."
    assert body["customer"]["code"] == "VOPA"
    assert body["location"]["name"] == "Site A"
    assert body["location"]["address_1"] == "1 Friendship Road"
    assert body["location"]["address_2"] == "Bay 3"
    assert body["retest_schedule"]["status"] == "DUE"
    assert body["a_end"]["fitting"] == "Camlock M"
    assert body["a_end"]["size"] == "2 inch"
    assert body["b_end"]["fitting"] == "Flange W"
    assert body["b_end"]["size"] == "2 inch"

    async with session_factory() as session:
        asset = (
            await session.scalars(select(Asset).where(Asset.asset_number == "NEW-100"))
        ).one()
        ends = (
            await session.scalars(
                select(AssetEndConfiguration)
                .where(AssetEndConfiguration.asset_id == asset.id)
                .order_by(AssetEndConfiguration.end)
            )
        ).all()
        sync_changes = (
            await session.scalars(select(SyncChange).order_by(SyncChange.seq))
        ).all()
        audit_events = (
            await session.scalars(select(AuditEvent).order_by(AuditEvent.sequence))
        ).all()

        assert asset.version == 1
        assert asset.customer_id == seeded_session["vopak_id"]
        assert asset.notes == "Install on Bay 3 manifold before first retest."
        assert [(end.end, end.fitting, end.size) for end in ends] == [
            ("A", "Camlock M", "2 inch"),
            ("B", "Flange W", "2 inch"),
        ]
        assert [change.entity for change in sync_changes] == [
            "Asset",
            "AssetEndConfiguration",
            "AssetEndConfiguration",
            "RetestSchedule",
        ]
        assert [change.op for change in sync_changes] == [
            "create",
            "create",
            "create",
            "create",
        ]
        assert [event.action for event in audit_events] == [
            "asset.created",
            "asset_end_configuration.created",
            "asset_end_configuration.created",
            "retest_schedule.created",
        ]
        assert audit_events[0].after is not None
        assert audit_events[0].after["asset_number"] == "NEW-100"
        assert audit_events[0].after["notes"] == (
            "Install on Bay 3 manifold before first retest."
        )
        assert await verify_audit_chain(session)


@pytest.mark.asyncio
async def test_create_asset_rejects_location_from_another_customer(
    session_factory: async_sessionmaker[AsyncSession],
    seeded_session: dict[str, str],
) -> None:
    principal = Principal(
        user_id="admin-1",
        roles=frozenset({Role.HMS_ADMIN}),
        customer_ids=frozenset(),
    )

    async with api_client(session_factory, principal) as client:
        response = await client.post(
            "/api/v1/assets",
            json={
                "customer_id": seeded_session["orica_id"],
                "location_id": seeded_session["vopak_location_id"],
                "product_id": seeded_session["product_id"],
                "asset_number": "BAD-LOCATION",
                "lifecycle_status": "IN_SERVICE",
            },
        )

    assert response.status_code == 400
    assert response.json()["detail"] == "Location does not belong to customer"


@pytest.mark.asyncio
async def test_update_asset_and_retest_schedule_writes_audit_and_sync(
    session_factory: async_sessionmaker[AsyncSession],
    seeded_session: dict[str, str],
) -> None:
    principal = Principal(
        user_id="admin-1",
        roles=frozenset({Role.HMS_ADMIN}),
        customer_ids=frozenset(),
    )

    async with api_client(session_factory, principal) as client:
        response = await client.patch(
            f"/api/v1/assets/{seeded_session['vopak_asset_id']}",
            json={
                "lifecycle_status": "IN_SERVICE",
                "next_retest_due_at": "2027-01-15",
                "notes": "Retest completed; return to primary rack.",
                "retest_schedule": {
                    "due_at": "2027-01-15",
                    "status": "UPCOMING",
                    "reminder_interval_days": 45,
                    "escalation_interval_days": 10,
                },
            },
        )

    assert response.status_code == 200
    body = response.json()
    assert body["lifecycle_status"] == "IN_SERVICE"
    assert body["notes"] == "Retest completed; return to primary rack."
    assert body["retest_schedule"]["status"] == "UPCOMING"

    async with session_factory() as session:
        asset = await session.get(Asset, seeded_session["vopak_asset_id"])
        schedule = (
            await session.scalars(
                select(RetestSchedule).where(
                    RetestSchedule.asset_id == seeded_session["vopak_asset_id"]
                )
            )
        ).one()
        sync_changes = (
            await session.scalars(select(SyncChange).order_by(SyncChange.seq))
        ).all()
        audit_events = (
            await session.scalars(select(AuditEvent).order_by(AuditEvent.sequence))
        ).all()

        assert asset is not None
        assert asset.version == 2
        assert asset.lifecycle_status == "IN_SERVICE"
        assert asset.notes == "Retest completed; return to primary rack."
        assert schedule.version == 2
        assert schedule.status == "UPCOMING"
        assert [change.entity for change in sync_changes] == ["Asset", "RetestSchedule"]
        assert [change.op for change in sync_changes] == ["update", "update"]
        assert [event.action for event in audit_events] == [
            "asset.updated",
            "retest_schedule.updated",
        ]
        assert audit_events[0].before is not None
        assert audit_events[0].before["lifecycle_status"] == "OVERDUE"
        assert audit_events[0].after is not None
        assert audit_events[0].after["lifecycle_status"] == "IN_SERVICE"
        assert audit_events[0].after["notes"] == (
            "Retest completed; return to primary rack."
        )
        assert await verify_audit_chain(session)


async def _install_asset(
    session_factory: async_sessionmaker[AsyncSession], asset_id: str
) -> None:
    """Give the seeded asset a real installation date and a schedule that follows it."""
    async with session_factory() as session:
        asset = await session.get(Asset, asset_id)
        schedule = (
            await session.scalars(
                select(RetestSchedule).where(RetestSchedule.asset_id == asset_id)
            )
        ).one()
        assert asset is not None
        asset.installation_date = date(2026, 1, 15)
        asset.next_retest_due_at = date(2027, 1, 15)
        schedule.due_at = date(2027, 1, 15)
        await session.commit()


@pytest.mark.asyncio
async def test_clearing_installation_date_suspends_existing_retest_schedule(
    session_factory: async_sessionmaker[AsyncSession],
    seeded_session: dict[str, str],
) -> None:
    principal = Principal(
        user_id="admin-1",
        roles=frozenset({Role.HMS_ADMIN}),
        customer_ids=frozenset(),
    )

    await _install_asset(session_factory, seeded_session["vopak_asset_id"])
    async with session_factory() as session:
        schedule = (
            await session.scalars(
                select(RetestSchedule).where(
                    RetestSchedule.asset_id == seeded_session["vopak_asset_id"]
                )
            )
        ).one()
        original_due_at = schedule.due_at

    async with api_client(session_factory, principal) as client:
        response = await client.patch(
            f"/api/v1/assets/{seeded_session['vopak_asset_id']}",
            json={"installation_date": None},
        )

    assert response.status_code == 200
    assert response.json()["installation_date"] is None
    assert response.json()["next_retest_due_at"] is None

    async with session_factory() as session:
        asset = await session.get(Asset, seeded_session["vopak_asset_id"])
        schedule = (
            await session.scalars(
                select(RetestSchedule).where(
                    RetestSchedule.asset_id == seeded_session["vopak_asset_id"]
                )
            )
        ).one()
        events = (
            await session.scalars(
                select(AuditEvent)
                .where(AuditEvent.entity_id == schedule.id)
                .order_by(AuditEvent.sequence.desc())
            )
        ).all()

        assert asset is not None
        assert asset.installation_date is None
        assert asset.next_retest_due_at is None
        assert schedule.due_at == original_due_at
        assert schedule.status == RetestScheduleStatus.SUSPENDED.value
        assert schedule.deleted_at is not None
        assert events[0].action == "retest_schedule.suspended"


async def _schedule_state(
    session_factory: async_sessionmaker[AsyncSession], asset_id: str
) -> tuple[Asset, RetestSchedule, list[str]]:
    async with session_factory() as session:
        asset = await session.get(Asset, asset_id)
        schedule = (
            await session.scalars(
                select(RetestSchedule).where(RetestSchedule.asset_id == asset_id)
            )
        ).one()
        actions = list(
            await session.scalars(
                select(AuditEvent.action)
                .where(AuditEvent.entity_id == schedule.id)
                .order_by(AuditEvent.sequence)
            )
        )
        assert asset is not None
        return asset, schedule, actions


@pytest.mark.asyncio
@pytest.mark.parametrize("with_schedule", [True, False])
async def test_unrelated_edit_of_asset_without_installation_date_keeps_retest_date(
    session_factory: async_sessionmaker[AsyncSession],
    seeded_session: dict[str, str],
    with_schedule: bool,
) -> None:
    """Staff resends installation_date on every edit; an unchanged value is no edit."""
    asset_id = seeded_session["vopak_asset_id"]
    async with session_factory() as session:
        asset = await session.get(Asset, asset_id)
        schedule = (
            await session.scalars(
                select(RetestSchedule).where(RetestSchedule.asset_id == asset_id)
            )
        ).one()
        assert asset is not None
        asset.installation_date = None
        asset.next_retest_due_at = date(2027, 3, 1)
        schedule.due_at = date(2027, 3, 1)
        schedule.status = RetestScheduleStatus.UPCOMING.value
        await session.commit()
        schedule_id = schedule.id

    body: dict[str, object] = {
        "asset_name": "Renamed hose",
        "installation_date": None,
        "next_inspection_date": "2027-03-01",
    }
    if with_schedule:
        body["retest_schedule"] = {"due_at": "2027-03-01", "status": "UPCOMING"}
    principal = Principal(
        user_id="admin-1",
        roles=frozenset({Role.HMS_ADMIN}),
        customer_ids=frozenset(),
    )
    async with api_client(session_factory, principal) as client:
        response = await client.patch(f"/api/v1/assets/{asset_id}", json=body)
        listed = await client.get(
            "/api/v1/retest-schedules",
            params={"customer_id": seeded_session["vopak_id"]},
        )

    assert response.status_code == 200
    assert response.json()["asset_name"] == "Renamed hose"
    assert response.json()["next_retest_due_at"] == "2027-03-01"
    asset, schedule, actions = await _schedule_state(session_factory, asset_id)
    assert asset.next_retest_due_at == date(2027, 3, 1)
    assert schedule.deleted_at is None
    assert schedule.status == RetestScheduleStatus.UPCOMING.value
    assert schedule.due_at == date(2027, 3, 1)
    assert "retest_schedule.suspended" not in actions
    assert [item["id"] for item in listed.json()["items"]] == [schedule_id]


@pytest.mark.asyncio
async def test_name_only_edit_keeps_schedule_status_intervals_and_audit_history(
    session_factory: async_sessionmaker[AsyncSession],
    seeded_session: dict[str, str],
) -> None:
    """The Staff-shaped save of an unchanged asset must not rewrite its schedule."""
    asset_id = seeded_session["vopak_asset_id"]
    await _install_asset(session_factory, asset_id)
    async with session_factory() as session:
        schedule = (
            await session.scalars(
                select(RetestSchedule).where(RetestSchedule.asset_id == asset_id)
            )
        ).one()
        schedule.status = RetestScheduleStatus.DUE.value
        schedule.reminder_interval_days = 14
        schedule.escalation_interval_days = 3
        await session.commit()
        schedule_version = schedule.version
    _, _, actions_before = await _schedule_state(session_factory, asset_id)

    principal = Principal(
        user_id="admin-1",
        roles=frozenset({Role.HMS_ADMIN}),
        customer_ids=frozenset(),
    )
    async with api_client(session_factory, principal) as client:
        response = await client.patch(
            f"/api/v1/assets/{asset_id}",
            json={
                "asset_name": "Renamed hose",
                "installation_date": "2026-01-15",
                "next_inspection_date": "2027-01-15",
                # What Staff sends on an update: the due date, no status.
                "retest_schedule": {"due_at": "2027-01-15"},
            },
        )

    assert response.status_code == 200
    _, schedule, actions_after = await _schedule_state(session_factory, asset_id)
    assert schedule.status == RetestScheduleStatus.DUE.value
    assert schedule.reminder_interval_days == 14
    assert schedule.escalation_interval_days == 3
    assert schedule.due_at == date(2027, 1, 15)
    assert schedule.version == schedule_version
    assert actions_after == actions_before


@pytest.mark.asyncio
async def test_name_only_edit_does_not_undo_a_rescheduled_due_date(
    session_factory: async_sessionmaker[AsyncSession],
    seeded_session: dict[str, str],
) -> None:
    """A due date moved via the schedule endpoint outlives an unrelated asset save."""
    asset_id = seeded_session["vopak_asset_id"]
    await _install_asset(session_factory, asset_id)
    principal = Principal(
        user_id="admin-1",
        roles=frozenset({Role.HMS_ADMIN}),
        customer_ids=frozenset(),
    )
    _, schedule, _ = await _schedule_state(session_factory, asset_id)
    async with api_client(session_factory, principal) as client:
        moved = await client.patch(
            f"/api/v1/retest-schedules/{schedule.id}",
            json={
                "due_at": "2027-04-15",
                "status": "DUE",
                "reminder_interval_days": 14,
                "escalation_interval_days": 3,
            },
        )
        assert moved.status_code == 200
        asset_before, schedule_before, actions_before = await _schedule_state(
            session_factory, asset_id
        )
        assert asset_before.next_retest_due_at == date(2027, 4, 15)

        # What Staff sends for a rename: the unchanged installation date and the
        # one-year date derived from it.
        response = await client.patch(
            f"/api/v1/assets/{asset_id}",
            json={
                "asset_name": "Renamed hose",
                "installation_date": "2026-01-15",
                "next_inspection_date": "2027-01-15",
                "retest_schedule": {"due_at": "2027-01-15"},
            },
        )

    assert response.status_code == 200
    assert response.json()["next_retest_due_at"] == "2027-04-15"
    asset, schedule, actions = await _schedule_state(session_factory, asset_id)
    assert asset.next_retest_due_at == date(2027, 4, 15)
    assert schedule.due_at == date(2027, 4, 15)
    assert schedule.status == RetestScheduleStatus.DUE.value
    assert schedule.reminder_interval_days == 14
    assert schedule.escalation_interval_days == 3
    assert schedule.version == schedule_before.version
    assert actions == actions_before


@pytest.mark.asyncio
async def test_changing_installation_date_still_derives_the_due_date_one_year_on(
    session_factory: async_sessionmaker[AsyncSession],
    seeded_session: dict[str, str],
) -> None:
    asset_id = seeded_session["vopak_asset_id"]
    await _install_asset(session_factory, asset_id)
    principal = Principal(
        user_id="admin-1",
        roles=frozenset({Role.HMS_ADMIN}),
        customer_ids=frozenset(),
    )
    async with api_client(session_factory, principal) as client:
        response = await client.patch(
            f"/api/v1/assets/{asset_id}",
            json={
                "installation_date": "2026-03-01",
                "next_inspection_date": "2030-01-01",
                "retest_schedule": {"due_at": "2030-01-01"},
            },
        )

    assert response.status_code == 200
    asset, schedule, _ = await _schedule_state(session_factory, asset_id)
    # The rule wins over whatever date the client derived or guessed.
    assert asset.next_retest_due_at == date(2027, 3, 1)
    assert schedule.due_at == date(2027, 3, 1)


@pytest.mark.asyncio
@pytest.mark.parametrize("with_schedule", [True, False])
async def test_reentering_installation_date_restores_the_suspended_schedule(
    session_factory: async_sessionmaker[AsyncSession],
    seeded_session: dict[str, str],
    with_schedule: bool,
) -> None:
    asset_id = seeded_session["vopak_asset_id"]
    await _install_asset(session_factory, asset_id)
    principal = Principal(
        user_id="admin-1",
        roles=frozenset({Role.HMS_ADMIN}),
        customer_ids=frozenset(),
    )
    async with api_client(session_factory, principal) as client:
        cleared = await client.patch(
            f"/api/v1/assets/{asset_id}", json={"installation_date": None}
        )
        assert cleared.status_code == 200
        _, suspended, _ = await _schedule_state(session_factory, asset_id)
        assert suspended.deleted_at is not None
        schedule_id = suspended.id

        body: dict[str, object] = {
            "installation_date": "2026-02-10",
            "next_inspection_date": "2027-02-10",
        }
        if with_schedule:
            body["retest_schedule"] = {"due_at": "2027-02-10", "status": "UPCOMING"}
        restored = await client.patch(f"/api/v1/assets/{asset_id}", json=body)
        listed = await client.get(
            "/api/v1/retest-schedules",
            params={"customer_id": seeded_session["vopak_id"]},
        )

    assert restored.status_code == 200
    assert restored.json()["next_retest_due_at"] == "2027-02-10"
    asset, schedule, actions = await _schedule_state(session_factory, asset_id)
    assert asset.installation_date == date(2026, 2, 10)
    # One row per asset: the history stays on the same schedule, now active again.
    assert schedule.id == schedule_id
    assert schedule.deleted_at is None
    assert schedule.status == RetestScheduleStatus.UPCOMING.value
    assert schedule.due_at == date(2027, 2, 10)
    assert "retest_schedule.suspended" in actions
    assert "retest_schedule.restored" in actions
    assert [item["id"] for item in listed.json()["items"]] == [schedule_id]


@pytest.mark.asyncio
async def test_retest_schedules_endpoint_lists_with_asset_customer_context(
    session_factory: async_sessionmaker[AsyncSession],
    seeded_session: dict[str, str],
) -> None:
    async with session_factory() as session:
        existing_schedule = (
            await session.scalars(
                select(RetestSchedule).where(
                    RetestSchedule.asset_id == seeded_session["vopak_asset_id"]
                )
            )
        ).one()
        orica_asset = await session.get(Asset, seeded_session["orica_asset_id"])
        orica_customer = await session.get(Customer, seeded_session["orica_id"])
        assert orica_asset is not None
        assert orica_customer is not None
        session.add(
            RetestSchedule(
                customer=orica_customer,
                asset=orica_asset,
                due_at=date(2026, 8, 1),
                status=RetestScheduleStatus.UPCOMING.value,
                reminder_interval_days=30,
                escalation_interval_days=7,
            )
        )
        await session.commit()
        schedule_id = existing_schedule.id

    principal = Principal(
        user_id="admin-1",
        roles=frozenset({Role.HMS_ADMIN}),
        customer_ids=frozenset(),
    )

    await _name_asset(session_factory, "997950", "Main Pump Hose")

    async with api_client(session_factory, principal) as client:
        list_response = await client.get(
            "/api/v1/retest-schedules",
            params={
                "status": "OVERDUE",
                "customer_id": seeded_session["vopak_id"],
                "search": "997",
                "sort": "due_at",
            },
        )
        detail_response = await client.get(f"/api/v1/retest-schedules/{schedule_id}")

    assert list_response.status_code == 200
    body = list_response.json()
    assert body["total"] == 1
    assert body["items"][0]["id"] == schedule_id
    assert body["items"][0]["status"] == "OVERDUE"
    assert body["items"][0]["asset"]["asset_number"] == "997950"
    assert body["items"][0]["asset"]["asset_name"] == "Main Pump Hose"
    assert body["items"][0]["customer"]["code"] == "VOPA"
    assert body["items"][0]["product"]["code"] == "1000GY"
    assert detail_response.status_code == 200
    assert detail_response.json()["id"] == schedule_id
    assert detail_response.json()["reminder_interval_days"] == 30


@pytest.mark.asyncio
async def test_retest_schedules_endpoint_filters_by_product_and_due_range(
    session_factory: async_sessionmaker[AsyncSession],
    seeded_session: dict[str, str],
) -> None:
    async with session_factory() as session:
        orica_asset = await session.get(Asset, seeded_session["orica_asset_id"])
        orica_customer = await session.get(Customer, seeded_session["orica_id"])
        assert orica_asset is not None
        assert orica_customer is not None
        session.add(
            RetestSchedule(
                customer=orica_customer,
                asset=orica_asset,
                due_at=date(2026, 8, 1),
                status=RetestScheduleStatus.UPCOMING.value,
                reminder_interval_days=30,
                escalation_interval_days=7,
            )
        )
        await session.commit()

    principal = Principal(
        user_id="admin-1",
        roles=frozenset({Role.HMS_ADMIN}),
        customer_ids=frozenset(),
    )

    async with api_client(session_factory, principal) as client:
        response = await client.get(
            "/api/v1/retest-schedules",
            params={
                "product_id": seeded_session["other_product_id"],
                "due_from": "2026-08-01",
                "due_to": "2026-08-31",
            },
        )

    assert response.status_code == 200
    assert response.json()["total"] == 1
    assert response.json()["items"][0]["asset"]["asset_number"] == "ORIC-100"


@pytest.mark.asyncio
async def test_patch_retest_schedule_updates_status_intervals_with_audit_and_sync(
    session_factory: async_sessionmaker[AsyncSession],
    seeded_session: dict[str, str],
) -> None:
    async with session_factory() as session:
        schedule_id = (
            await session.scalars(
                select(RetestSchedule.id).where(
                    RetestSchedule.asset_id == seeded_session["vopak_asset_id"]
                )
            )
        ).one()

    principal = Principal(
        user_id="admin-1",
        roles=frozenset({Role.HMS_ADMIN}),
        customer_ids=frozenset(),
    )

    async with api_client(session_factory, principal) as client:
        response = await client.patch(
            f"/api/v1/retest-schedules/{schedule_id}",
            json={
                "due_at": "2026-09-15",
                "status": "UPCOMING",
                "reminder_interval_days": 45,
                "escalation_interval_days": 10,
            },
        )

    assert response.status_code == 200
    assert response.json()["due_at"] == "2026-09-15"
    assert response.json()["status"] == "UPCOMING"
    assert response.json()["asset"]["asset_number"] == "997950"

    async with session_factory() as session:
        schedule = await session.get(RetestSchedule, schedule_id)
        asset = await session.get(Asset, seeded_session["vopak_asset_id"])
        sync_changes = (
            await session.scalars(select(SyncChange).order_by(SyncChange.seq))
        ).all()
        audit_events = (
            await session.scalars(select(AuditEvent).order_by(AuditEvent.sequence))
        ).all()

        assert schedule is not None
        assert asset is not None
        assert schedule.version == 2
        assert schedule.due_at == date(2026, 9, 15)
        assert schedule.status == RetestScheduleStatus.UPCOMING.value
        assert schedule.reminder_interval_days == 45
        assert asset.next_retest_due_at == date(2026, 9, 15)
        assert [change.entity for change in sync_changes] == [
            "RetestSchedule",
            "Asset",
        ]
        assert [change.op for change in sync_changes] == ["update", "update"]
        assert sync_changes[0].entity_id == schedule.id
        assert sync_changes[0].version == 2
        assert [event.action for event in audit_events] == [
            "retest_schedule.updated",
            "asset.retest_due_synced",
        ]
        assert audit_events[0].before is not None
        assert audit_events[0].before["status"] == RetestScheduleStatus.OVERDUE.value
        assert audit_events[0].after is not None
        assert audit_events[0].after["status"] == RetestScheduleStatus.UPCOMING.value
        assert audit_events[1].after is not None
        assert audit_events[1].after["next_retest_due_at"] == "2026-09-15"
        assert await verify_audit_chain(session)


@pytest.mark.asyncio
async def test_soft_delete_asset_writes_tombstone_sync_and_audit(
    session_factory: async_sessionmaker[AsyncSession],
    seeded_session: dict[str, str],
) -> None:
    principal = Principal(
        user_id="admin-1",
        roles=frozenset({Role.SUPER_ADMIN}),
        customer_ids=frozenset(),
    )

    # Only an asset nothing else points at can be deleted: drop its schedule first.
    async with session_factory() as session:
        await session.execute(
            sa_delete(RetestSchedule).where(
                RetestSchedule.asset_id == seeded_session["vopak_asset_id"]
            )
        )
        await session.commit()
    async with api_client(session_factory, principal) as client:
        delete_response = await client.delete(
            f"/api/v1/assets/{seeded_session['vopak_asset_id']}"
        )
        list_response = await client.get("/api/v1/assets")

    assert delete_response.status_code == 204
    assert list_response.status_code == 200
    assert list_response.json()["total"] == 1
    assert {item["asset_number"] for item in list_response.json()["items"]} == {
        "ORIC-100"
    }

    async with session_factory() as session:
        asset = await session.get(Asset, seeded_session["vopak_asset_id"])
        sync_change = (await session.scalars(select(SyncChange))).one()
        audit_event = (await session.scalars(select(AuditEvent))).one()

        assert asset is not None
        assert asset.deleted_at is not None
        assert asset.version == 2
        assert sync_change.entity == "Asset"
        assert sync_change.entity_id == asset.id
        assert sync_change.op == "delete"
        assert sync_change.version == 2
        assert audit_event.action == "asset.deleted"
        assert audit_event.before is not None
        assert audit_event.before["asset_number"] == "997950"
        assert audit_event.after is not None
        assert audit_event.after["deleted_at"] is not None
        assert await verify_audit_chain(session)


@pytest.mark.asyncio
async def test_standard_product_and_asset_mutations_enforce_if_match(
    session_factory: async_sessionmaker[AsyncSession],
    seeded_session: dict[str, str],
) -> None:
    principal = Principal(
        user_id="admin-1",
        roles=frozenset({Role.HMS_ADMIN}),
        customer_ids=frozenset(),
    )
    async with session_factory() as session:
        standard_id = (
            await session.scalars(select(Standard.id).where(Standard.code == "AS2683"))
        ).one()

    async with api_client(session_factory, principal) as client:
        asset_detail_response = await client.get(
            f"/api/v1/assets/{seeded_session['vopak_asset_id']}"
        )
        stale_standard_response = await client.patch(
            f"/api/v1/reference/standards/{standard_id}",
            headers={"If-Match": '"0"'},
            json={"name": "Stale Standard"},
        )
        standard_response = await client.patch(
            f"/api/v1/reference/standards/{standard_id}",
            headers={"If-Match": '"1"'},
            json={"name": "AS 2683 Matched"},
        )
        stale_product_response = await client.patch(
            f"/api/v1/products/{seeded_session['product_id']}",
            headers={"If-Match": '"0"'},
            json={"name": "Stale Product"},
        )
        product_response = await client.patch(
            f"/api/v1/products/{seeded_session['product_id']}",
            headers={"If-Match": '"1"'},
            json={"name": "FUELFLEX MATCHED"},
        )
        stale_asset_response = await client.patch(
            f"/api/v1/assets/{seeded_session['vopak_asset_id']}",
            headers={"If-Match": '"0"'},
            json={"lifecycle_status": "IN_SERVICE"},
        )
        asset_response = await client.patch(
            f"/api/v1/assets/{seeded_session['vopak_asset_id']}",
            headers={"If-Match": '"1"'},
            json={"lifecycle_status": "IN_SERVICE"},
        )

    assert asset_detail_response.status_code == 200
    assert asset_detail_response.headers.get("etag") == '"1"'
    assert stale_standard_response.status_code == 412
    assert standard_response.status_code == 200
    assert standard_response.headers.get("etag") == '"2"'
    assert stale_product_response.status_code == 412
    assert product_response.status_code == 200
    assert product_response.headers.get("etag") == '"2"'
    assert stale_asset_response.status_code == 412
    assert asset_response.status_code == 200
    assert asset_response.headers.get("etag") == '"2"'


@pytest.mark.asyncio
async def test_delete_routes_enforce_if_match_when_supplied(
    session_factory: async_sessionmaker[AsyncSession],
    seeded_session: dict[str, str],
) -> None:
    principal = Principal(
        user_id="admin-1",
        roles=frozenset({Role.SUPER_ADMIN}),
        customer_ids=frozenset(),
    )
    async with session_factory() as session:
        standard_id = (
            await session.scalars(select(Standard.id).where(Standard.code == "AS2683"))
        ).one()

    async with api_client(session_factory, principal) as client:
        standard_response = await client.delete(
            f"/api/v1/reference/standards/{standard_id}",
            headers={"If-Match": '"0"'},
        )
        product_response = await client.delete(
            f"/api/v1/products/{seeded_session['product_id']}",
            headers={"If-Match": '"0"'},
        )
        asset_response = await client.delete(
            f"/api/v1/assets/{seeded_session['vopak_asset_id']}",
            headers={"If-Match": '"0"'},
        )

    assert standard_response.status_code == 412
    assert product_response.status_code == 412
    assert asset_response.status_code == 412

    async with session_factory() as session:
        sync_changes = (await session.scalars(select(SyncChange))).all()
        audit_events = (await session.scalars(select(AuditEvent))).all()

        assert sync_changes == []
        assert audit_events == []


@pytest.mark.asyncio
async def test_customer_user_cannot_delete_core_records(
    session_factory: async_sessionmaker[AsyncSession],
    seeded_session: dict[str, str],
) -> None:
    principal = Principal(
        user_id="customer-user-1",
        roles=frozenset({Role.CUSTOMER_USER}),
        customer_ids=frozenset({seeded_session["vopak_id"]}),
    )
    async with session_factory() as session:
        standard_id = (
            await session.scalars(select(Standard.id).where(Standard.code == "AS2683"))
        ).one()

    async with api_client(session_factory, principal) as client:
        standard_response = await client.delete(
            f"/api/v1/reference/standards/{standard_id}"
        )
        product_response = await client.delete(
            f"/api/v1/products/{seeded_session['product_id']}"
        )
        asset_response = await client.delete(
            f"/api/v1/assets/{seeded_session['vopak_asset_id']}"
        )

    assert standard_response.status_code == 403
    assert product_response.status_code == 403
    assert asset_response.status_code == 403


@pytest.mark.asyncio
async def test_customer_user_cannot_create_inspection(
    session_factory: async_sessionmaker[AsyncSession],
    seeded_session: dict[str, str],
) -> None:
    principal = Principal(
        user_id="customer-user-1",
        roles=frozenset({Role.CUSTOMER_USER}),
        customer_ids=frozenset({seeded_session["vopak_id"]}),
    )

    async with api_client(session_factory, principal) as client:
        response = await client.post(
            f"/api/v1/assets/{seeded_session['vopak_asset_id']}/inspections",
            json={"inspection_type": "SERVICE", "result": "PASS"},
        )

    assert response.status_code == 403


@pytest_asyncio.fixture
async def inspector_assignment(
    session_factory: async_sessionmaker[AsyncSession],
    seeded_session: dict[str, str],
) -> str:
    async with session_factory() as session:
        asset = await session.get(Asset, seeded_session["vopak_asset_id"])
        assert asset is not None and asset.location_id is not None
        booking = InspectionBooking(
            customer_id=asset.customer_id,
            location_id=asset.location_id,
            scheduled_at=datetime(2026, 10, 20, tzinfo=UTC),
            status="APPROVED",
            requested_by_user_id="customer",
            inspector_user_id="inspector-1",
        )
        session.add(booking)
        await session.flush()
        session.add_all([
            InspectionBookingAsset(booking_id=booking.id, asset_id=asset.id),
            InspectionAppointment(
                booking_id=booking.id,
                customer_id=asset.customer_id,
                location_id=asset.location_id,
                status="CONFIRMED",
            ),
        ])
        await session.commit()
        return booking.id


@pytest.mark.asyncio
async def test_create_service_inspection_with_pressure_test_writes_audit_and_sync(
    session_factory: async_sessionmaker[AsyncSession],
    seeded_session: dict[str, str],
    inspector_assignment: str,
) -> None:
    principal = Principal(
        user_id="inspector-1",
        roles=frozenset({Role.INSPECTOR}),
        customer_ids=frozenset(),
    )

    async with api_client(session_factory, principal) as client:
        response = await client.post(
            f"/api/v1/assets/{seeded_session['vopak_asset_id']}/inspections",
            json={
                "inspection_type": "SERVICE",
                "result": "PASS",
                "pressure_test": {
                    "applied_pressure_kpa": 1500,
                    "hold_time_seconds": 300,
                    "passed": True,
                    "measurements": {"leak": "none"},
                },
            },
        )

    assert response.status_code == 201
    body = response.json()
    assert body["asset_id"] == seeded_session["vopak_asset_id"]
    assert body["inspection_type"] == "SERVICE"
    assert body["status"] == "DRAFT"
    assert body["result"] == "PASS"
    assert body["pressure_test"]["passed"] is True
    assert body["pressure_test"]["measurements"] == {"leak": "none"}

    async with session_factory() as session:
        inspection = (
            await session.scalars(
                select(Inspection).where(
                    Inspection.asset_id == seeded_session["vopak_asset_id"]
                )
            )
        ).one()
        pressure_test = (
            await session.scalars(
                select(PressureTestResult).where(
                    PressureTestResult.inspection_id == inspection.id
                )
            )
        ).one()
        sync_changes = (
            await session.scalars(select(SyncChange).order_by(SyncChange.seq))
        ).all()
        audit_events = (
            await session.scalars(select(AuditEvent).order_by(AuditEvent.sequence))
        ).all()

        assert inspection.version == 1
        assert inspection.status == InspectionStatus.DRAFT.value
        assert inspection.inspector_user_id == "inspector-1"
        assert pressure_test.applied_pressure_kpa == 1500
        assert [change.entity for change in sync_changes] == [
            "Inspection",
            "PressureTestResult",
        ]
        assert [change.op for change in sync_changes] == ["create", "create"]
        assert [event.action for event in audit_events] == [
            "inspection.created",
            "pressure_test_result.created",
        ]
        assert audit_events[0].after is not None
        assert audit_events[0].after["status"] == InspectionStatus.DRAFT.value
        assert await verify_audit_chain(session)


@pytest.mark.asyncio
async def test_create_inspection_without_pressure_test_returns_the_draft(
    session_factory: async_sessionmaker[AsyncSession],
    seeded_session: dict[str, str],
    inspector_assignment: str,
) -> None:
    """Omitting pressure_test must not lazy-load an unset relationship (500).

    A newly created Inspection has no ``pressure_test`` / ``certificate`` loaded;
    serialising it straight after the commit touched them outside an async greenlet
    (``MissingGreenlet``). The response is built from a freshly loaded row instead.
    """
    principal = Principal(
        user_id="inspector-1",
        roles=frozenset({Role.INSPECTOR}),
        customer_ids=frozenset(),
    )

    async with api_client(session_factory, principal) as client:
        response = await client.post(
            f"/api/v1/assets/{seeded_session['vopak_asset_id']}/inspections",
            json={"inspection_type": "SERVICE", "result": "PASS"},
        )

    assert response.status_code == 201, response.text
    body = response.json()
    assert body["asset_id"] == seeded_session["vopak_asset_id"]
    assert body["status"] == "DRAFT"
    assert body["result"] == "PASS"
    assert body["pressure_test"] is None
    assert body["customer"]["id"] == seeded_session["vopak_id"]

    async with session_factory() as session:
        inspection = (
            await session.scalars(
                select(Inspection).where(
                    Inspection.asset_id == seeded_session["vopak_asset_id"]
                )
            )
        ).one()
        assert inspection.id == body["id"]
        assert (
            await session.scalars(
                select(PressureTestResult).where(
                    PressureTestResult.inspection_id == inspection.id
                )
            )
        ).first() is None
        actions = [
            event.action
            for event in (await session.scalars(select(AuditEvent))).all()
            if event.entity_id == inspection.id
        ]
        assert actions == ["inspection.created"]



@pytest.mark.asyncio
async def test_customer_booking_approval_creates_per_asset_drafts(
    session_factory: async_sessionmaker[AsyncSession],
    seeded_session: dict[str, str],
) -> None:
    async with session_factory() as session:
        first_asset = await session.get(Asset, seeded_session["vopak_asset_id"])
        assert first_asset is not None
        second_asset = Asset(
            customer_id=first_asset.customer_id,
            location_id=first_asset.location_id,
            product_id=first_asset.product_id,
            asset_number="997951",
            lifecycle_status=AssetLifecycleStatus.IN_SERVICE.value,
        )
        session.add(second_asset)
        inspector = User(
            id="inspector-1",
            oidc_subject="local:inspector-1",
            email="inspector@example.test",
            role=Role.INSPECTOR.value,
            account_status=AccountStatus.ACTIVE.value,
        )
        session.add(inspector)
        await session.commit()
        second_asset_id = second_asset.id

    customer = Principal(
        user_id="customer-user-1",
        roles=frozenset({Role.CUSTOMER_USER}),
        customer_ids=frozenset({seeded_session["vopak_id"]}),
    )
    payload = {
        "customer_id": seeded_session["vopak_id"],
        "location_id": seeded_session["vopak_location_id"],
        "asset_ids": [seeded_session["vopak_asset_id"], second_asset_id],
        "additional_information": "Access via gate three.",
    }

    await _name_asset(session_factory, "997950", "Main Pump Hose")

    async with api_client(session_factory, customer) as client:
        availability = await client.get(
            "/api/v1/inspection-availability",
            params={
                "customer_id": seeded_session["vopak_id"],
                "location_id": seeded_session["vopak_location_id"],
                "local_date": "2027-10-01",
                "duration_minutes": 60,
            },
        )
        assert availability.status_code == 200
        payload["availability_quote_id"] = availability.json()["items"][0]["quote_id"]
        request_response = await client.post(
            "/api/v1/inspection-bookings", json=payload
        )

    assert request_response.status_code == 201
    booking = request_response.json()
    assert booking["status"] == "PENDING_APPROVAL"
    assert [asset["asset_number"] for asset in booking["assets"]] == [
        "997950",
        "997951",
    ]
    assert [asset["asset_name"] for asset in booking["assets"]][0] == "Main Pump Hose"
    async with session_factory() as session:
        request_events = (
            await session.scalars(
                select(OutboxEvent).where(OutboxEvent.aggregate_id == booking["id"])
            )
        ).all()
    assert [event.event_type for event in request_events] == [
        "INSPECTION_BOOKING_REQUESTED"
    ]

    admin = Principal(
        user_id="admin-1",
        roles=frozenset({Role.HMS_ADMIN}),
        customer_ids=frozenset(),
    )
    async with api_client(session_factory, admin) as client:
        approval_response = await client.post(
            f"/api/v1/inspection-bookings/{booking['id']}/approve",
            json={"inspector_user_id": "inspector-1"},
        )

    assert approval_response.status_code == 200
    assert approval_response.json()["status"] == "APPROVED"
    assert approval_response.json()["inspector_user_id"] == "inspector-1"

    async with api_client(session_factory, admin) as client:
        inspections_response = await client.get("/api/v1/inspections")

    assert inspections_response.status_code == 200
    inspection_items = inspections_response.json()["items"]
    assert {item["inspector_user_id"] for item in inspection_items} == {"inspector-1"}

    async with session_factory() as session:
        inspections = (
            await session.scalars(
                select(Inspection)
                .where(Inspection.booking_id == booking["id"])
                .order_by(Inspection.asset_id)
            )
        ).all()
        assert len(inspections) == 2
        assert {inspection.status for inspection in inspections} == {
            InspectionStatus.DRAFT.value
        }
        assert {inspection.inspector_user_id for inspection in inspections} == {
            "inspector-1"
        }
        events = (
            await session.scalars(
                select(OutboxEvent)
                .where(OutboxEvent.aggregate_id == booking["id"])
                .order_by(OutboxEvent.occurred_at)
            )
        ).all()
        assert [event.event_type for event in events] == [
            "INSPECTION_BOOKING_REQUESTED",
            "INSPECTION_BOOKING_APPROVED",
        ]
        assert await verify_audit_chain(session)


@pytest.mark.asyncio
async def test_inspection_booking_rejects_assets_outside_the_selected_location(
    session_factory: async_sessionmaker[AsyncSession],
    seeded_session: dict[str, str],
) -> None:
    admin = Principal(
        user_id="admin-1",
        roles=frozenset({Role.HMS_ADMIN}),
        customer_ids=frozenset(),
    )

    async with api_client(session_factory, admin) as client:
        response = await client.post(
            "/api/v1/inspection-bookings",
            json={
                "customer_id": seeded_session["vopak_id"],
                "location_id": seeded_session["vopak_location_id"],
                "asset_ids": [seeded_session["orica_asset_id"]],
                "availability_quote_id": "invalid-quote",
            },
        )

    assert response.status_code == 422
    assert response.json()["detail"] == (
        "All booking assets must belong to the selected location"
    )


@pytest.mark.asyncio
async def test_rejecting_an_inspection_booking_stages_a_requester_notification(
    session_factory: async_sessionmaker[AsyncSession],
    seeded_session: dict[str, str],
) -> None:
    async with session_factory() as session:
        session.add(
            User(
                id="inspector-rejection-1",
                oidc_subject="local:inspector-rejection-1",
                email="rejection.inspector@example.test",
                role=Role.INSPECTOR.value,
                account_status=AccountStatus.ACTIVE.value,
            )
        )
        await session.commit()
    customer = Principal(
        user_id="customer-user-1",
        roles=frozenset({Role.CUSTOMER_USER}),
        customer_ids=frozenset({seeded_session["vopak_id"]}),
    )
    payload = {
        "customer_id": seeded_session["vopak_id"],
        "location_id": seeded_session["vopak_location_id"],
        "asset_ids": [seeded_session["vopak_asset_id"]],
    }
    async with api_client(session_factory, customer) as client:
        availability = await client.get(
            "/api/v1/inspection-availability",
            params={
                "customer_id": seeded_session["vopak_id"],
                "location_id": seeded_session["vopak_location_id"],
                "local_date": "2027-10-01",
                "duration_minutes": 60,
            },
        )
        assert availability.status_code == 200
        payload["availability_quote_id"] = availability.json()["items"][0]["quote_id"]
        created = await client.post("/api/v1/inspection-bookings", json=payload)
    assert created.status_code == 201

    admin = Principal(
        user_id="admin-1",
        roles=frozenset({Role.HMS_ADMIN}),
        customer_ids=frozenset(),
    )
    async with api_client(session_factory, admin) as client:
        rejected = await client.post(
            f"/api/v1/inspection-bookings/{created.json()['id']}/reject",
            json={"reason": "The selected date is unavailable."},
        )
    assert rejected.status_code == 200

    async with session_factory() as session:
        events = (
            await session.scalars(
                select(OutboxEvent)
                .where(OutboxEvent.aggregate_id == created.json()["id"])
                .order_by(OutboxEvent.occurred_at)
            )
        ).all()
    assert [event.event_type for event in events] == [
        "INSPECTION_BOOKING_REQUESTED",
        "INSPECTION_BOOKING_REJECTED",
    ]
    assert events[-1].payload["reason"] == "The selected date is unavailable."


@pytest.mark.asyncio
async def test_customer_booking_quote_approval_reserves_inspector(
    session_factory: async_sessionmaker[AsyncSession],
    seeded_session: dict[str, str],
) -> None:
    async with session_factory() as session:
        session.add(
            User(
                id="inspector-availability-1",
                oidc_subject="local:inspector-availability-1",
                email="availability.inspector@example.test",
                role=Role.INSPECTOR.value,
                account_status=AccountStatus.ACTIVE.value,
            )
        )
        await session.commit()

    customer = Principal(
        user_id="customer-user-1",
        roles=frozenset({Role.CUSTOMER_USER}),
        customer_ids=frozenset({seeded_session["vopak_id"]}),
    )
    availability_params: dict[str, str | int] = {
        "customer_id": seeded_session["vopak_id"],
        "location_id": seeded_session["vopak_location_id"],
        "local_date": "2027-10-04",
        "duration_minutes": 60,
    }
    async with api_client(session_factory, customer) as client:
        availability = await client.get(
            "/api/v1/inspection-availability", params=availability_params
        )
        assert availability.status_code == 200
        quote = availability.json()["items"][0]
        arbitrary = await client.post(
            "/api/v1/inspection-bookings",
            json={
                "customer_id": seeded_session["vopak_id"],
                "location_id": seeded_session["vopak_location_id"],
                "asset_ids": [seeded_session["vopak_asset_id"]],
                "scheduled_at": "2027-10-04T08:00:00Z",
            },
        )
        booking = await client.post(
            "/api/v1/inspection-bookings",
            json={
                "customer_id": seeded_session["vopak_id"],
                "location_id": seeded_session["vopak_location_id"],
                "asset_ids": [seeded_session["vopak_asset_id"]],
                "availability_quote_id": quote["quote_id"],
            },
        )

    assert arbitrary.status_code == 422
    assert booking.status_code == 201
    assert booking.json()["scheduled_at"] == quote["starts_at"]
    assert booking.json()["scheduled_end_at"] == quote["ends_at"]

    admin = Principal(
        user_id="admin-1",
        roles=frozenset({Role.HMS_ADMIN}),
        customer_ids=frozenset(),
    )
    async with api_client(session_factory, admin) as client:
        approved = await client.post(
            f"/api/v1/inspection-bookings/{booking.json()['id']}/approve",
            json={"inspector_user_id": "inspector-availability-1"},
        )

    assert approved.status_code == 200
    assert approved.json()["appointment"]["status"] == "CONFIRMED"
    assert approved.json()["appointment"]["revision_number"] == 1
    async with session_factory() as session:
        revision = await session.scalar(
            select(InspectionAppointmentRevision).where(
                InspectionAppointmentRevision.inspector_user_id
                == "inspector-availability-1"
            )
        )
    assert revision is not None
    assert revision.timezone_id == "UTC"
    assert revision.local_start_snapshot == "2027-10-04T08:00:00"
    assert revision.utc_offset_start == "+00:00"


def test_allocation_conflict_detection_handles_postgres_race_outcomes() -> None:
    assert _is_allocation_conflict(
        Exception(
            "violates exclusion constraint "
            '"ex_inspection_resource_allocation_overlap"'
        )
    )
    assert _is_allocation_conflict(Exception("deadlock detected"))
    assert not _is_allocation_conflict(Exception("foreign key violation"))


@pytest.mark.asyncio
async def test_inspection_availability_does_not_return_elapsed_slots(
    session_factory: async_sessionmaker[AsyncSession],
    seeded_session: dict[str, str],
) -> None:
    customer = Principal(
        user_id="customer-user-1",
        roles=frozenset({Role.CUSTOMER_USER}),
        customer_ids=frozenset({seeded_session["vopak_id"]}),
    )
    yesterday = utc_today() - timedelta(days=1)
    async with api_client(session_factory, customer) as client:
        response = await client.get(
            "/api/v1/inspection-availability",
            params={
                "customer_id": seeded_session["vopak_id"],
                "location_id": seeded_session["vopak_location_id"],
                "local_date": yesterday.isoformat(),
                "duration_minutes": 60,
            },
        )

    assert response.status_code == 200
    assert response.json()["items"] == []


@pytest.mark.asyncio
async def test_location_schedule_uses_timezone_and_blackout_dates(
    session_factory: async_sessionmaker[AsyncSession],
    seeded_session: dict[str, str],
) -> None:
    async with session_factory() as session:
        location = await session.get(
            CustomerLocation, seeded_session["vopak_location_id"]
        )
        assert location is not None
        location.scheduling_timezone = "Australia/Sydney"
        location.scheduling_open_time = "08:00"
        location.scheduling_close_time = "10:00"
        location.scheduling_weekdays = [0]
        location.scheduling_blackout_dates = []
        session.add(
            User(
                id="inspector-timezone-1",
                oidc_subject="local:inspector-timezone-1",
                email="timezone.inspector@example.test",
                role=Role.INSPECTOR.value,
                account_status=AccountStatus.ACTIVE.value,
            )
        )
        await session.commit()

    customer = Principal(
        user_id="customer-user-1",
        roles=frozenset({Role.CUSTOMER_USER}),
        customer_ids=frozenset({seeded_session["vopak_id"]}),
    )
    params: dict[str, str | int] = {
        "customer_id": seeded_session["vopak_id"],
        "location_id": seeded_session["vopak_location_id"],
        "local_date": "2027-10-04",
        "duration_minutes": 60,
    }
    async with api_client(session_factory, customer) as client:
        available = await client.get("/api/v1/inspection-availability", params=params)

    assert available.status_code == 200
    assert [item["starts_at"] for item in available.json()["items"]] == [
        "2027-10-03T21:00:00Z",
        "2027-10-03T22:00:00Z",
    ]

    async with session_factory() as session:
        location = await session.get(
            CustomerLocation, seeded_session["vopak_location_id"]
        )
        assert location is not None
        location.scheduling_blackout_dates = ["2027-10-04"]
        await session.commit()

    async with api_client(session_factory, customer) as client:
        unavailable = await client.get("/api/v1/inspection-availability", params=params)

    assert unavailable.status_code == 200
    assert unavailable.json()["items"] == []


def test_location_availability_skips_nonexistent_and_ambiguous_dst_intervals() -> None:
    spring_forward = CustomerLocation(
        customer_id="customer-1",
        name="New York",
        scheduling_timezone="America/New_York",
        scheduling_open_time="01:00",
        scheduling_close_time="04:00",
        scheduling_weekdays=[6],
        scheduling_blackout_dates=[],
    )
    fall_back = CustomerLocation(
        customer_id="customer-1",
        name="New York",
        scheduling_timezone="America/New_York",
        scheduling_open_time="00:00",
        scheduling_close_time="03:00",
        scheduling_weekdays=[6],
        scheduling_blackout_dates=[],
    )

    assert _location_availability_slots(
        spring_forward, date(2027, 3, 14), timedelta(hours=1)
    ) == [
        (
            datetime(2027, 3, 14, 7, tzinfo=UTC),
            datetime(2027, 3, 14, 8, tzinfo=UTC),
        )
    ]
    assert _location_availability_slots(
        fall_back, date(2027, 11, 7), timedelta(hours=1)
    ) == [
        (
            datetime(2027, 11, 7, 7, tzinfo=UTC),
            datetime(2027, 11, 7, 8, tzinfo=UTC),
        )
    ]


def test_location_availability_handles_utc_and_non_hour_dst_transitions() -> None:
    utc_location = CustomerLocation(
        customer_id="customer-1",
        name="UTC",
        scheduling_timezone="UTC",
        scheduling_open_time="08:00",
        scheduling_close_time="10:00",
        scheduling_weekdays=[0],
        scheduling_blackout_dates=[],
    )
    lord_howe = CustomerLocation(
        customer_id="customer-1",
        name="Lord Howe",
        scheduling_timezone="Australia/Lord_Howe",
        scheduling_open_time="01:00",
        scheduling_close_time="03:00",
        scheduling_weekdays=[6],
        scheduling_blackout_dates=[],
    )

    assert _location_availability_slots(
        utc_location, date(2027, 1, 4), timedelta(hours=1)
    ) == [
        (
            datetime(2027, 1, 4, 8, tzinfo=UTC),
            datetime(2027, 1, 4, 9, tzinfo=UTC),
        ),
        (
            datetime(2027, 1, 4, 9, tzinfo=UTC),
            datetime(2027, 1, 4, 10, tzinfo=UTC),
        ),
    ]
    assert _location_availability_slots(
        lord_howe, date(2027, 4, 4), timedelta(minutes=30)
    ) == [
        (
            datetime(2027, 4, 3, 15, 30, tzinfo=UTC),
            datetime(2027, 4, 3, 16, tzinfo=UTC),
        ),
        (
            datetime(2027, 4, 3, 16, tzinfo=UTC),
            datetime(2027, 4, 3, 16, 30, tzinfo=UTC),
        ),
    ]


@pytest.mark.asyncio
async def test_inspection_availability_requires_a_location_local_date(
    session_factory: async_sessionmaker[AsyncSession],
    seeded_session: dict[str, str],
) -> None:
    customer = Principal(
        user_id="customer-user-1",
        roles=frozenset({Role.CUSTOMER_USER}),
        customer_ids=frozenset({seeded_session["vopak_id"]}),
    )
    async with api_client(session_factory, customer) as client:
        response = await client.get(
            "/api/v1/inspection-availability",
            params={
                "customer_id": seeded_session["vopak_id"],
                "location_id": seeded_session["vopak_location_id"],
                "duration_minutes": 60,
            },
        )

    assert response.status_code == 422


@pytest.mark.asyncio
async def test_customer_location_rejects_invalid_schedule_hours(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    admin = Principal(
        user_id="hms-admin-1",
        roles=frozenset({Role.HMS_ADMIN}),
        customer_ids=frozenset(),
    )
    async with api_client(session_factory, admin) as client:
        response = await client.post(
            "/api/v1/customers",
            json={
                "name": "Invalid scheduling customer",
                "locations": [
                    {
                        "name": "Invalid scheduling location",
                        "scheduling_open_time": "17:00",
                        "scheduling_close_time": "08:00",
                    }
                ],
            },
        )

    assert response.status_code == 422
    assert response.json()["detail"] == (
        "Location closing time must be later than opening time"
    )


@pytest.mark.asyncio
async def test_booking_conflict_and_cancel_releases_inspector_slot(
    session_factory: async_sessionmaker[AsyncSession],
    seeded_session: dict[str, str],
) -> None:
    async with session_factory() as session:
        session.add_all(
            [
                User(
                    id="inspector-conflict-1",
                    oidc_subject="local:inspector-conflict-1",
                    email="conflict.inspector@example.test",
                    role=Role.INSPECTOR.value,
                    account_status=AccountStatus.ACTIVE.value,
                ),
                User(
                    id="inspector-conflict-2",
                    oidc_subject="local:inspector-conflict-2",
                    email="conflict.inspector.2@example.test",
                    role=Role.INSPECTOR.value,
                    account_status=AccountStatus.ACTIVE.value,
                ),
            ]
        )
        await session.commit()

    customer = Principal(
        user_id="customer-user-1",
        roles=frozenset({Role.CUSTOMER_USER}),
        customer_ids=frozenset({seeded_session["vopak_id"]}),
    )
    admin = Principal(
        user_id="admin-1",
        roles=frozenset({Role.HMS_ADMIN}),
        customer_ids=frozenset(),
    )
    params: dict[str, str | int] = {
        "customer_id": seeded_session["vopak_id"],
        "location_id": seeded_session["vopak_location_id"],
        "local_date": "2027-10-05",
        "duration_minutes": 60,
    }

    async with api_client(session_factory, customer) as client:
        first_quote = (
            await client.get("/api/v1/inspection-availability", params=params)
        ).json()["items"][0]
        second_quote = (
            await client.get("/api/v1/inspection-availability", params=params)
        ).json()["items"][0]
        first_booking = await client.post(
            "/api/v1/inspection-bookings",
            json={
                "customer_id": seeded_session["vopak_id"],
                "location_id": seeded_session["vopak_location_id"],
                "asset_ids": [seeded_session["vopak_asset_id"]],
                "availability_quote_id": first_quote["quote_id"],
            },
        )
    assert first_booking.status_code == 201

    async with api_client(session_factory, admin) as client:
        first_approved = await client.post(
            f"/api/v1/inspection-bookings/{first_booking.json()['id']}/approve",
            json={"inspector_user_id": "inspector-conflict-1"},
        )
    assert first_approved.status_code == 200

    async with api_client(session_factory, customer) as client:
        second_booking = await client.post(
            "/api/v1/inspection-bookings",
            json={
                "customer_id": seeded_session["vopak_id"],
                "location_id": seeded_session["vopak_location_id"],
                "asset_ids": [seeded_session["vopak_asset_id"]],
                "availability_quote_id": second_quote["quote_id"],
            },
        )
    assert second_booking.status_code == 201

    async with api_client(session_factory, admin) as client:
        conflict = await client.post(
            f"/api/v1/inspection-bookings/{second_booking.json()['id']}/approve",
            json={"inspector_user_id": "inspector-conflict-2"},
        )
        cancelled = await client.post(
            f"/api/v1/inspection-bookings/{first_booking.json()['id']}/cancel",
            json={"reason": "Site shutdown"},
        )
        approved_after_cancel = await client.post(
            f"/api/v1/inspection-bookings/{second_booking.json()['id']}/approve",
            json={"inspector_user_id": "inspector-conflict-2"},
        )

    assert conflict.status_code == 409
    assert conflict.json()["detail"] == (
        "An asset is no longer available for the selected time"
    )
    assert cancelled.status_code == 200
    assert cancelled.json()["appointment"]["status"] == "CANCELLED"
    assert approved_after_cancel.status_code == 200


@pytest.mark.asyncio
async def test_failed_reschedule_preserves_confirmed_appointment(
    session_factory: async_sessionmaker[AsyncSession],
    seeded_session: dict[str, str],
) -> None:
    async with session_factory() as session:
        session.add(
            User(
                id="inspector-atomic-reschedule-1",
                oidc_subject="local:inspector-atomic-reschedule-1",
                email="atomic.reschedule.inspector@example.test",
                role=Role.INSPECTOR.value,
                account_status=AccountStatus.ACTIVE.value,
            )
        )
        await session.commit()

    customer = Principal(
        user_id="customer-user-1",
        roles=frozenset({Role.CUSTOMER_USER}),
        customer_ids=frozenset({seeded_session["vopak_id"]}),
    )
    admin = Principal(
        user_id="admin-1",
        roles=frozenset({Role.HMS_ADMIN}),
        customer_ids=frozenset(),
    )
    base_params: dict[str, str | int] = {
        "customer_id": seeded_session["vopak_id"],
        "location_id": seeded_session["vopak_location_id"],
        "local_date": "2027-10-07",
        "duration_minutes": 60,
    }

    async with api_client(session_factory, customer) as client:
        quotes = (
            await client.get("/api/v1/inspection-availability", params=base_params)
        ).json()["items"]
        stale_replacement_quote = (
            await client.get("/api/v1/inspection-availability", params=base_params)
        ).json()["items"][1]
        first_booking = await client.post(
            "/api/v1/inspection-bookings",
            json={
                "customer_id": seeded_session["vopak_id"],
                "location_id": seeded_session["vopak_location_id"],
                "asset_ids": [seeded_session["vopak_asset_id"]],
                "availability_quote_id": quotes[0]["quote_id"],
            },
        )
        second_booking = await client.post(
            "/api/v1/inspection-bookings",
            json={
                "customer_id": seeded_session["vopak_id"],
                "location_id": seeded_session["vopak_location_id"],
                "asset_ids": [seeded_session["vopak_asset_id"]],
                "availability_quote_id": quotes[1]["quote_id"],
            },
        )
    assert first_booking.status_code == 201
    assert second_booking.status_code == 201

    async with api_client(session_factory, admin) as client:
        first_approved = await client.post(
            f"/api/v1/inspection-bookings/{first_booking.json()['id']}/approve",
            json={"inspector_user_id": "inspector-atomic-reschedule-1"},
        )
        second_approved = await client.post(
            f"/api/v1/inspection-bookings/{second_booking.json()['id']}/approve",
            json={"inspector_user_id": "inspector-atomic-reschedule-1"},
        )
    assert first_approved.status_code == 200
    assert second_approved.status_code == 200

    async with api_client(session_factory, customer) as client:
        requested = await client.post(
            f"/api/v1/inspection-bookings/{first_booking.json()['id']}/change-requests",
            json={
                "availability_quote_id": stale_replacement_quote["quote_id"],
                "reason": "Customer requested a later slot.",
            },
        )
    assert requested.status_code == 201

    async with api_client(session_factory, admin) as client:
        rejected = await client.post(
            f"/api/v1/inspection-booking-change-requests/{requested.json()['id']}/approve",
            json={"inspector_user_id": "inspector-atomic-reschedule-1"},
        )
        unchanged = await client.get(
            f"/api/v1/inspection-bookings/{first_booking.json()['id']}"
        )
        withdrawn = await client.post(
            f"/api/v1/inspection-booking-change-requests/{requested.json()['id']}"
            "/withdraw"
        )
        after_withdrawal = await client.get(
            f"/api/v1/inspection-bookings/{first_booking.json()['id']}"
        )

    assert rejected.status_code == 409
    assert unchanged.status_code == 200
    assert unchanged.json()["appointment"]["revision_number"] == 1
    assert unchanged.json()["scheduled_at"] == first_approved.json()["scheduled_at"]
    assert withdrawn.status_code == 200, withdrawn.text
    assert withdrawn.json()["status"] == "CANCELLED"
    assert after_withdrawal.json()["appointment"] == unchanged.json()["appointment"]
    assert after_withdrawal.json()["scheduled_at"] == unchanged.json()["scheduled_at"]


@pytest.mark.asyncio
async def test_customer_reschedule_request_creates_a_new_appointment_revision(
    session_factory: async_sessionmaker[AsyncSession],
    seeded_session: dict[str, str],
) -> None:
    async with session_factory() as session:
        session.add_all([
            User(
                id="inspector-reschedule-1",
                oidc_subject="local:inspector-reschedule-1",
                email="reschedule.inspector@example.test",
                role=Role.INSPECTOR.value,
                account_status=AccountStatus.ACTIVE.value,
            ),
            User(
                id="inspector-reschedule-2",
                oidc_subject="local:inspector-reschedule-2",
                email="reschedule.second.inspector@example.test",
                role=Role.INSPECTOR.value,
                account_status=AccountStatus.ACTIVE.value,
            ),
        ])
        await session.commit()

    customer = Principal(
        user_id="customer-user-1",
        roles=frozenset({Role.CUSTOMER_USER}),
        customer_ids=frozenset({seeded_session["vopak_id"]}),
    )
    admin = Principal(
        user_id="admin-1",
        roles=frozenset({Role.HMS_ADMIN}),
        customer_ids=frozenset(),
    )
    base_params: dict[str, str | int] = {
        "customer_id": seeded_session["vopak_id"],
        "location_id": seeded_session["vopak_location_id"],
        "local_date": "2027-10-06",
        "duration_minutes": 60,
    }
    async with api_client(session_factory, customer) as client:
        initial_quote = (
            await client.get("/api/v1/inspection-availability", params=base_params)
        ).json()["items"][0]
        booking = await client.post(
            "/api/v1/inspection-bookings",
            json={
                "customer_id": seeded_session["vopak_id"],
                "location_id": seeded_session["vopak_location_id"],
                "asset_ids": [seeded_session["vopak_asset_id"]],
                "availability_quote_id": initial_quote["quote_id"],
            },
        )
    assert booking.status_code == 201

    async with api_client(session_factory, admin) as client:
        approved = await client.post(
            f"/api/v1/inspection-bookings/{booking.json()['id']}/approve",
            json={"inspector_user_id": "inspector-reschedule-1"},
        )
    assert approved.status_code == 200

    async with api_client(session_factory, customer) as client:
        slots = (
            await client.get("/api/v1/inspection-availability", params=base_params)
        ).json()["items"]
        reschedule_quote, competing_quote = slots[:2]
        requested = await client.post(
            f"/api/v1/inspection-bookings/{booking.json()['id']}/change-requests",
            json={
                "availability_quote_id": reschedule_quote["quote_id"],
                "reason": "Site access is unavailable in the morning.",
            },
        )
    assert requested.status_code == 201
    assert requested.json()["status"] == "PENDING_ADMIN_APPROVAL"

    async with api_client(session_factory, customer) as client:
        duplicate = await client.post(
            f"/api/v1/inspection-bookings/{booking.json()['id']}/change-requests",
            json={"availability_quote_id": competing_quote["quote_id"]},
        )
        assert duplicate.status_code == 409
        assert "already pending" in duplicate.json()["detail"]

    async with session_factory() as session:
        quote = await session.get(
            InspectionAvailabilityQuote, reschedule_quote["quote_id"]
        )
        assert quote is not None
        quote.expires_at = utc_now() - timedelta(seconds=1)
        await session.commit()

    async with api_client(session_factory, admin) as client:
        applied = await client.post(
            f"/api/v1/inspection-booking-change-requests/{requested.json()['id']}/approve",
            json={"inspector_user_id": "inspector-reschedule-1"},
        )
        refreshed = await client.get(
            f"/api/v1/inspection-bookings/{booking.json()['id']}"
        )

    assert applied.status_code == 200, applied.text
    assert applied.json()["status"] == "APPLIED"
    assert refreshed.status_code == 200
    assert refreshed.json()["appointment"]["revision_number"] == 2
    assert refreshed.json()["appointment"]["timezone_id"] == "UTC"
    assert refreshed.json()["appointment"]["local_start_snapshot"] == (
        reschedule_quote["starts_at"].removesuffix("Z")
    )
    assert refreshed.json()["scheduled_at"] == reschedule_quote[
        "starts_at"
    ].removesuffix("Z")

    async with api_client(session_factory, admin) as client:
        admin_quote = (
            await client.get("/api/v1/inspection-availability", params=base_params)
        ).json()["items"][0]
        admin_request = await client.post(
            f"/api/v1/inspection-bookings/{booking.json()['id']}/change-requests",
            json={
                "availability_quote_id": admin_quote["quote_id"],
                "inspector_user_id": "inspector-reschedule-2",
                "reason": "Inspector requested a different time.",
            },
        )
    assert admin_request.status_code == 201
    assert admin_request.json()["status"] == "PENDING_CUSTOMER_CONFIRMATION"

    async with session_factory() as session:
        quote = await session.get(InspectionAvailabilityQuote, admin_quote["quote_id"])
        assert quote is not None
        quote.expires_at = utc_now() - timedelta(seconds=1)
        await session.commit()

    async with api_client(session_factory, customer) as client:
        confirmed = await client.post(
            f"/api/v1/inspection-booking-change-requests/{admin_request.json()['id']}/confirm"
        )
        refreshed = await client.get(
            f"/api/v1/inspection-bookings/{booking.json()['id']}"
        )

    assert confirmed.status_code == 200
    assert confirmed.json()["status"] == "APPLIED"
    assert refreshed.json()["appointment"]["revision_number"] == 3
    assert refreshed.json()["appointment"]["tzdata_version"] == "2026e"
    async with session_factory() as session:
        inspection_inspector_id = await session.scalar(
            select(Inspection.inspector_user_id).where(
                Inspection.booking_id == booking.json()["id"]
            )
        )
    assert inspection_inspector_id == "inspector-reschedule-2"


async def _create_confirmed_booking(
    session_factory: async_sessionmaker[AsyncSession],
    seeded_session: dict[str, str],
    *,
    customer: Principal,
    admin: Principal,
    inspector_id: str,
    local_date: str,
) -> dict[str, object]:
    params: dict[str, str | int] = {
        "customer_id": seeded_session["vopak_id"],
        "location_id": seeded_session["vopak_location_id"],
        "local_date": local_date,
        "duration_minutes": 60,
    }
    async with api_client(session_factory, customer) as client:
        quote = (
            await client.get("/api/v1/inspection-availability", params=params)
        ).json()["items"][0]
        booking = await client.post(
            "/api/v1/inspection-bookings",
            json={
                "customer_id": seeded_session["vopak_id"],
                "location_id": seeded_session["vopak_location_id"],
                "asset_ids": [seeded_session["vopak_asset_id"]],
                "availability_quote_id": quote["quote_id"],
            },
        )
    assert booking.status_code == 201
    async with api_client(session_factory, admin) as client:
        approved = await client.post(
            f"/api/v1/inspection-bookings/{booking.json()['id']}/approve",
            json={"inspector_user_id": inspector_id},
        )
    assert approved.status_code == 200
    body = approved.json()
    assert isinstance(body, dict)
    return cast(dict[str, object], body)


@pytest.mark.asyncio
async def test_only_authorized_parties_can_withdraw_pending_reschedule(
    session_factory: async_sessionmaker[AsyncSession],
    seeded_session: dict[str, str],
) -> None:
    inspector_id = "inspector-withdraw-reschedule"
    async with session_factory() as session:
        session.add(User(
            id=inspector_id,
            oidc_subject=f"local:{inspector_id}",
            email="withdraw.reschedule.inspector@example.test",
            role=Role.INSPECTOR.value,
            account_status=AccountStatus.ACTIVE.value,
        ))
        await session.commit()
    customer_scope = frozenset({seeded_session["vopak_id"]})
    customer_role = frozenset({Role.CUSTOMER_USER})
    requester = Principal("requester", customer_role, customer_scope)
    same_customer = Principal("colleague", customer_role, customer_scope)
    other_customer = Principal(
        "unrelated", customer_role, frozenset({seeded_session["orica_id"]})
    )
    admin = Principal("admin", frozenset({Role.HMS_ADMIN}), frozenset())
    confirmed = await _create_confirmed_booking(
        session_factory, seeded_session, customer=requester, admin=admin,
        inspector_id=inspector_id, local_date="2027-10-06",
    )
    booking_path = f"/api/v1/inspection-bookings/{confirmed['id']}"
    params: dict[str, str | int] = {
        "customer_id": seeded_session["vopak_id"],
        "location_id": seeded_session["vopak_location_id"],
        "local_date": "2027-10-06",
        "duration_minutes": 60,
    }
    async with api_client(session_factory, requester) as client:
        quotes = (await client.get("/api/v1/inspection-availability", params=params))
        first, second = quotes.json()["items"][:2]
        requested = await client.post(
            booking_path + "/change-requests",
            json={"availability_quote_id": first["quote_id"]},
        )
        assert requested.status_code == 201, requested.text
    base = "/api/v1/inspection-booking-change-requests"
    path = f"{base}/{requested.json()['id']}/withdraw"
    async with api_client(session_factory, other_customer) as client:
        assert (await client.post(path)).status_code == 404
    async with api_client(session_factory, same_customer) as client:
        assert (await client.post(path)).status_code == 403
    async with api_client(session_factory, requester) as client:
        withdrawn = await client.post(path)
        assert withdrawn.status_code == 200, withdrawn.text
        assert withdrawn.json()["status"] == "CANCELLED"
        assert (await client.post(path)).status_code == 409
    async with session_factory() as session:
        expired = await session.get(InspectionAvailabilityQuote, first["quote_id"])
        assert expired is not None
        expired.expires_at = utc_now() - timedelta(seconds=1)
        await session.commit()
    async with api_client(session_factory, requester) as client:
        expired_request = await client.post(
            booking_path + "/change-requests",
            json={"availability_quote_id": first["quote_id"]},
        )
        assert expired_request.status_code == 422, expired_request.text
    async with api_client(session_factory, admin) as client:
        proposed = await client.post(
            booking_path + "/change-requests",
            json={
                "availability_quote_id": second["quote_id"],
                "inspector_user_id": inspector_id,
            },
        )
        assert proposed.status_code == 201, proposed.text
    async with api_client(session_factory, same_customer) as client:
        declined = await client.post(f"{base}/{proposed.json()['id']}/withdraw")
        assert declined.status_code == 200, declined.text
        assert declined.json()["status"] == "CANCELLED"
        after_withdrawal = await client.get(booking_path)
        assert after_withdrawal.json()["appointment"] == confirmed["appointment"]
    async with session_factory() as session:
        event = await session.scalar(
            select(AuditEvent).where(
                AuditEvent.action == "inspection_booking_change.withdrawn",
                AuditEvent.entity_id == requested.json()["id"],
            )
        )
        assert event is not None


@pytest.mark.asyncio
async def test_cancelled_booking_blocks_generated_inspection_transitions(
    session_factory: async_sessionmaker[AsyncSession],
    seeded_session: dict[str, str],
) -> None:
    inspector_id = "inspector-cancel-lifecycle-1"
    async with session_factory() as session:
        session.add(User(
            id=inspector_id,
            oidc_subject=f"local:{inspector_id}",
            email="cancel.lifecycle.inspector@example.test",
            role=Role.INSPECTOR.value,
            account_status=AccountStatus.ACTIVE.value,
        ))
        await session.commit()
    customer = Principal(
        "customer-user-1",
        frozenset({Role.CUSTOMER_USER}),
        frozenset({seeded_session["vopak_id"]}),
    )
    admin = Principal("admin-1", frozenset({Role.HMS_ADMIN}), frozenset())
    booking = await _create_confirmed_booking(
        session_factory, seeded_session, customer=customer, admin=admin,
        inspector_id=inspector_id, local_date="2027-10-12",
    )
    async with session_factory() as session:
        inspection_id = await session.scalar(
            select(Inspection.id).where(Inspection.booking_id == booking["id"])
        )
    assert inspection_id is not None
    async with api_client(session_factory, customer) as client:
        cancelled = await client.post(
            f"/api/v1/inspection-bookings/{booking['id']}/cancel",
            json={"reason": "Site shutdown"},
        )
    assert cancelled.status_code == 200
    inspector = Principal(inspector_id, frozenset({Role.INSPECTOR}), frozenset())
    async with api_client(session_factory, inspector) as client:
        submitted = await client.post(f"/api/v1/inspections/{inspection_id}/submit")
    assert submitted.status_code == 404


@pytest.mark.asyncio
async def test_completed_booking_appointment_cannot_be_cancelled(
    session_factory: async_sessionmaker[AsyncSession],
    seeded_session: dict[str, str],
) -> None:
    inspector_id = "inspector-completed-lifecycle-1"
    async with session_factory() as session:
        session.add(User(
            id=inspector_id,
            oidc_subject=f"local:{inspector_id}",
            email="completed.lifecycle.inspector@example.test",
            role=Role.INSPECTOR.value,
            account_status=AccountStatus.ACTIVE.value,
        ))
        await session.commit()
    customer = Principal(
        "customer-user-1",
        frozenset({Role.CUSTOMER_USER}),
        frozenset({seeded_session["vopak_id"]}),
    )
    admin = Principal("admin-1", frozenset({Role.HMS_ADMIN}), frozenset())
    booking = await _create_confirmed_booking(
        session_factory, seeded_session, customer=customer, admin=admin,
        inspector_id=inspector_id, local_date="2027-10-13",
    )
    async with session_factory() as session:
        inspection_id = await session.scalar(
            select(Inspection.id).where(Inspection.booking_id == booking["id"])
        )
    assert inspection_id is not None
    async with session_factory() as session:
        session.add(
            PressureTestResult(
                inspection_id=inspection_id,
                applied_pressure_kpa=1500,
                hold_time_seconds=300,
                passed=True,
                measurements={"leak": "none"},
            )
        )
        await session.commit()
    inspector = Principal(inspector_id, frozenset({Role.INSPECTOR}), frozenset())
    async with api_client(session_factory, inspector) as client:
        started = await client.post(f"/api/v1/inspections/{inspection_id}/start")
        submitted = await client.post(f"/api/v1/inspections/{inspection_id}/submit")
    assert started.status_code == 200
    assert submitted.status_code == 200
    reviewer = Principal("reviewer-1", frozenset({Role.REVIEWER}), frozenset())
    async with api_client(session_factory, reviewer) as client:
        approved = await client.post(f"/api/v1/inspections/{inspection_id}/approve")
    async with api_client(session_factory, admin) as client:
        cancelled = await client.post(
            f"/api/v1/inspection-bookings/{booking['id']}/cancel",
            json={"reason": "Too late"},
        )
    assert approved.status_code == 200
    assert cancelled.status_code == 409


@pytest.mark.asyncio
async def test_cancellation_invalidates_pending_reschedule_requests(
    session_factory: async_sessionmaker[AsyncSession],
    seeded_session: dict[str, str],
) -> None:
    inspector_id = "inspector-stale-change-1"
    async with session_factory() as session:
        session.add(User(
            id=inspector_id,
            oidc_subject=f"local:{inspector_id}",
            email="stale.change.inspector@example.test",
            role=Role.INSPECTOR.value,
            account_status=AccountStatus.ACTIVE.value,
        ))
        await session.commit()
    customer = Principal(
        "customer-user-1",
        frozenset({Role.CUSTOMER_USER}),
        frozenset({seeded_session["vopak_id"]}),
    )
    admin = Principal("admin-1", frozenset({Role.HMS_ADMIN}), frozenset())
    booking = await _create_confirmed_booking(
        session_factory, seeded_session, customer=customer, admin=admin,
        inspector_id=inspector_id, local_date="2027-10-14",
    )
    params: dict[str, str | int] = {
        "customer_id": seeded_session["vopak_id"],
        "location_id": seeded_session["vopak_location_id"],
        "local_date": "2027-10-14",
        "duration_minutes": 60,
    }
    async with api_client(session_factory, customer) as client:
        availability = await client.get(
            "/api/v1/inspection-availability", params=params
        )
        quote = availability.json()["items"][0]
        requested = await client.post(
            f"/api/v1/inspection-bookings/{booking['id']}/change-requests",
            json={"availability_quote_id": quote["quote_id"], "reason": "Weather"},
        )
        cancelled = await client.post(
            f"/api/v1/inspection-bookings/{booking['id']}/cancel",
            json={"reason": "Site closed"},
        )
    assert requested.status_code == 201
    assert cancelled.status_code == 200
    async with api_client(session_factory, admin) as client:
        stale_approval = await client.post(
            f"/api/v1/inspection-booking-change-requests/{requested.json()['id']}/approve",
            json={"inspector_user_id": inspector_id},
        )
    assert stale_approval.status_code == 409

    proposal_booking = await _create_confirmed_booking(
        session_factory, seeded_session, customer=customer, admin=admin,
        inspector_id=inspector_id, local_date="2027-10-15",
    )
    proposal_params = {**params, "local_date": "2027-10-15"}
    async with api_client(session_factory, admin) as client:
        proposal_quote = (
            await client.get("/api/v1/inspection-availability", params=proposal_params)
        ).json()["items"][0]
        proposed = await client.post(
            f"/api/v1/inspection-bookings/{proposal_booking['id']}/change-requests",
            json={
                "availability_quote_id": proposal_quote["quote_id"],
                "inspector_user_id": inspector_id,
                "reason": "Inspector availability changed",
            },
        )
    assert proposed.status_code == 201
    async with api_client(session_factory, customer) as client:
        cancelled_proposal = await client.post(
            f"/api/v1/inspection-bookings/{proposal_booking['id']}/cancel",
            json={"reason": "Site closed"},
        )
        stale_confirmation = await client.post(
            f"/api/v1/inspection-booking-change-requests/{proposed.json()['id']}/confirm"
        )
    assert cancelled_proposal.status_code == 200
    assert stale_confirmation.status_code == 409


@pytest.mark.asyncio
async def test_inspections_endpoint_lists_with_asset_customer_product_context(
    session_factory: async_sessionmaker[AsyncSession],
    seeded_session: dict[str, str],
) -> None:
    async with session_factory() as session:
        draft = Inspection(
            asset_id=seeded_session["vopak_asset_id"],
            inspection_type=InspectionType.SERVICE.value,
            status=InspectionStatus.DRAFT.value,
            result="PASS",
            inspector_user_id="inspector-1",
        )
        submitted = Inspection(
            asset_id=seeded_session["orica_asset_id"],
            inspection_type=InspectionType.NEW_ASSET.value,
            status=InspectionStatus.SUBMITTED.value,
            result="REVIEW",
            inspector_user_id="inspector-2",
        )
        session.add_all([draft, submitted])
        await session.commit()

    principal = Principal(
        user_id="admin-1",
        roles=frozenset({Role.HMS_ADMIN}),
        customer_ids=frozenset(),
    )

    await _name_asset(session_factory, "997950", "Main Pump Hose")

    async with api_client(session_factory, principal) as client:
        response = await client.get(
            "/api/v1/inspections",
            params={"sort": "created_at"},
        )

    assert response.status_code == 200
    body = response.json()
    assert body["total"] == 2
    assert body["items"][0]["asset"]["asset_number"] == "997950"
    assert body["items"][0]["asset"]["asset_name"] == "Main Pump Hose"
    assert body["items"][0]["customer"]["code"] == "VOPA"
    assert body["items"][0]["product"]["code"] == "1000GY"
    assert body["items"][1]["asset"]["asset_number"] == "ORIC-100"
    assert body["items"][1]["status"] == InspectionStatus.SUBMITTED.value


@pytest.mark.asyncio
async def test_inspections_endpoint_filters_and_returns_detail(
    session_factory: async_sessionmaker[AsyncSession],
    seeded_session: dict[str, str],
) -> None:
    async with session_factory() as session:
        inspection = Inspection(
            asset_id=seeded_session["vopak_asset_id"],
            inspection_type=InspectionType.SERVICE.value,
            status=InspectionStatus.SUBMITTED.value,
            result="PASS",
            inspector_user_id="inspector-1",
        )
        session.add(inspection)
        await session.flush()
        pressure_test = PressureTestResult(
            inspection=inspection,
            applied_pressure_kpa=1500,
            hold_time_seconds=300,
            passed=True,
            measurements={"leak": "none"},
        )
        session.add(pressure_test)
        await session.commit()
        inspection_id = inspection.id

    principal = Principal(
        user_id="admin-1",
        roles=frozenset({Role.HMS_ADMIN}),
        customer_ids=frozenset(),
    )

    async with api_client(session_factory, principal) as client:
        list_response = await client.get(
            "/api/v1/inspections",
            params={
                "status": "SUBMITTED",
                "inspection_type": "SERVICE",
                "customer_id": seeded_session["vopak_id"],
                "search": "997",
            },
        )
        detail_response = await client.get(f"/api/v1/inspections/{inspection_id}")

    assert list_response.status_code == 200
    assert list_response.json()["total"] == 1
    assert list_response.json()["items"][0]["id"] == inspection_id
    assert detail_response.status_code == 200
    detail = detail_response.json()
    assert detail["id"] == inspection_id
    assert detail["asset"]["asset_number"] == "997950"
    assert detail["pressure_test"]["applied_pressure_kpa"] == 1500
    assert detail["pressure_test"]["measurements"] == {"leak": "none"}


@pytest.mark.asyncio
async def test_inspections_endpoint_filters_by_result_and_product(
    session_factory: async_sessionmaker[AsyncSession],
    seeded_session: dict[str, str],
) -> None:
    async with session_factory() as session:
        session.add_all(
            [
                Inspection(
                    asset_id=seeded_session["vopak_asset_id"],
                    inspection_type=InspectionType.SERVICE.value,
                    status=InspectionStatus.SUBMITTED.value,
                    result="PASS",
                    inspector_user_id="inspector-1",
                ),
                Inspection(
                    asset_id=seeded_session["vopak_asset_id"],
                    inspection_type=InspectionType.SERVICE.value,
                    status=InspectionStatus.SUBMITTED.value,
                    result="FAIL",
                    inspector_user_id="inspector-2",
                ),
            ]
        )
        await session.commit()

    principal = Principal(
        user_id="admin-1",
        roles=frozenset({Role.HMS_ADMIN}),
        customer_ids=frozenset(),
    )

    async with api_client(session_factory, principal) as client:
        response = await client.get(
            "/api/v1/inspections",
            params={
                "inspection_type": "SERVICE",
                "result": "FAIL",
                "product_id": seeded_session["product_id"],
            },
        )

    assert response.status_code == 200
    assert response.json()["total"] == 1
    assert response.json()["items"][0]["result"] == "FAIL"
    assert response.json()["items"][0]["asset"]["asset_number"] == "997950"


@pytest.mark.asyncio
async def test_patch_in_progress_inspection_updates_result_and_pressure_test_with_audit(
    session_factory: async_sessionmaker[AsyncSession],
    seeded_session: dict[str, str],
    inspector_assignment: str,
) -> None:
    async with session_factory() as session:
        inspection = Inspection(
            asset_id=seeded_session["vopak_asset_id"],
            booking_id=inspector_assignment,
            inspection_type=InspectionType.SERVICE.value,
            status=InspectionStatus.IN_PROGRESS.value,
            result="REVIEW",
            inspector_user_id="inspector-1",
        )
        session.add(inspection)
        await session.commit()
        inspection_id = inspection.id

    principal = Principal(
        user_id="inspector-1",
        roles=frozenset({Role.INSPECTOR}),
        customer_ids=frozenset(),
    )

    async with api_client(session_factory, principal) as client:
        response = await client.patch(
            f"/api/v1/inspections/{inspection_id}",
            json={
                "result": "PASS",
                "pressure_test": {
                    "applied_pressure_kpa": 1750,
                    "hold_time_seconds": 360,
                    "passed": True,
                    "measurements": {"leak": "none", "visual": "ok"},
                },
            },
        )

    assert response.status_code == 200
    body = response.json()
    assert body["result"] == "PASS"
    assert body["pressure_test"]["applied_pressure_kpa"] == 1750
    assert body["pressure_test"]["measurements"]["visual"] == "ok"

    async with session_factory() as session:
        loaded = await session.get(Inspection, inspection_id)
        pressure_test = (
            await session.scalars(
                select(PressureTestResult).where(
                    PressureTestResult.inspection_id == inspection_id
                )
            )
        ).one()
        sync_changes = (
            await session.scalars(select(SyncChange).order_by(SyncChange.seq))
        ).all()
        audit_events = (
            await session.scalars(select(AuditEvent).order_by(AuditEvent.sequence))
        ).all()

        assert loaded is not None
        assert loaded.version == 2
        assert pressure_test.version == 1
        assert [change.entity for change in sync_changes] == [
            "Inspection",
            "PressureTestResult",
        ]
        assert [event.action for event in audit_events] == [
            "inspection.updated",
            "pressure_test_result.created",
        ]
        assert await verify_audit_chain(session)


@pytest.mark.asyncio
async def test_patch_inspection_rejects_a_status_other_than_in_progress(
    session_factory: async_sessionmaker[AsyncSession],
    seeded_session: dict[str, str],
    inspector_assignment: str,
) -> None:
    async with session_factory() as session:
        inspection = Inspection(
            asset_id=seeded_session["vopak_asset_id"],
            booking_id=inspector_assignment,
            inspection_type=InspectionType.SERVICE.value,
            status=InspectionStatus.SUBMITTED.value,
            result="PASS",
            inspector_user_id="inspector-1",
        )
        session.add(inspection)
        await session.commit()
        inspection_id = inspection.id

    principal = Principal(
        user_id="inspector-1",
        roles=frozenset({Role.INSPECTOR}),
        customer_ids=frozenset(),
    )

    async with api_client(session_factory, principal) as client:
        response = await client.patch(
            f"/api/v1/inspections/{inspection_id}",
            json={"result": "FAIL"},
        )

    assert response.status_code == 409
    assert response.json()["detail"] == "Only inspections in progress can be edited"


@pytest.mark.asyncio
async def test_submit_and_approve_inspection_transitions_with_audit(
    session_factory: async_sessionmaker[AsyncSession],
    seeded_session: dict[str, str],
    inspector_assignment: str,
) -> None:
    async with session_factory() as session:
        inspection = Inspection(
            asset_id=seeded_session["vopak_asset_id"],
            booking_id=inspector_assignment,
            inspection_type=InspectionType.SERVICE.value,
            status=InspectionStatus.DRAFT.value,
            result="PASS",
            inspector_user_id="inspector-1",
            # An inspection saved before the customer form: a pressure test in the
            # earlier free-form format still submits; one with none at all cannot.
            pressure_test=PressureTestResult(
                applied_pressure_kpa=1500,
                hold_time_seconds=300,
                passed=True,
                measurements={"leak": "none"},
            ),
        )
        session.add(inspection)
        await session.commit()
        inspection_id = inspection.id

    inspector = Principal(
        user_id="inspector-1",
        roles=frozenset({Role.INSPECTOR}),
        customer_ids=frozenset(),
    )
    async with api_client(session_factory, inspector) as client:
        start_response = await client.post(f"/api/v1/inspections/{inspection_id}/start")
        submit_response = await client.post(
            f"/api/v1/inspections/{inspection_id}/submit"
        )

    assert start_response.status_code == 200
    assert start_response.json()["started_at"] is not None
    assert submit_response.status_code == 200
    assert submit_response.json()["status"] == InspectionStatus.SUBMITTED.value
    assert submit_response.json()["submitted_at"] is not None

    reviewer = Principal(
        user_id="reviewer-1",
        roles=frozenset({Role.REVIEWER}),
        customer_ids=frozenset(),
    )
    async with api_client(session_factory, reviewer) as client:
        approve_response = await client.post(
            f"/api/v1/inspections/{inspection_id}/approve"
        )

    assert approve_response.status_code == 200
    assert approve_response.json()["status"] == InspectionStatus.APPROVED.value
    assert approve_response.json()["reviewer_user_id"] == "reviewer-1"
    assert approve_response.json()["approved_at"] is not None

    async with session_factory() as session:
        loaded_inspection = await session.get(Inspection, inspection_id)
        sync_changes = (
            await session.scalars(
                select(SyncChange)
                .where(SyncChange.entity == "Inspection")
                .order_by(SyncChange.seq)
            )
        ).all()
        audit_events = (
            await session.scalars(
                select(AuditEvent)
                .where(AuditEvent.entity == "Inspection")
                .order_by(AuditEvent.sequence)
            )
        ).all()

        assert loaded_inspection is not None
        assert loaded_inspection.version == 4
        assert loaded_inspection.status == InspectionStatus.APPROVED.value
        assert loaded_inspection.reviewer_user_id == "reviewer-1"
        assert loaded_inspection.started_at is not None
        assert [change.op for change in sync_changes] == ["update"] * 3
        assert [event.action for event in audit_events] == [
            "inspection.started",
            "inspection.submitted",
            "inspection.approved",
        ]
        assert audit_events[0].before is not None
        assert audit_events[0].before["status"] == InspectionStatus.DRAFT.value
        assert audit_events[0].after is not None
        assert audit_events[0].after["status"] == InspectionStatus.IN_PROGRESS.value
        assert audit_events[1].before is not None
        assert audit_events[1].before["status"] == InspectionStatus.IN_PROGRESS.value
        assert audit_events[1].after is not None
        assert audit_events[1].after["status"] == InspectionStatus.SUBMITTED.value
        assert audit_events[2].after is not None
        assert audit_events[2].after["status"] == InspectionStatus.APPROVED.value
        assert await verify_audit_chain(session)


@pytest.mark.asyncio
async def test_certificate_cannot_be_issued_before_inspection_approval(
    session_factory: async_sessionmaker[AsyncSession],
    seeded_session: dict[str, str],
) -> None:
    async with session_factory() as session:
        inspection = Inspection(
            asset_id=seeded_session["vopak_asset_id"],
            inspection_type=InspectionType.SERVICE.value,
            status=InspectionStatus.SUBMITTED.value,
            result="PASS",
            inspector_user_id="inspector-1",
        )
        session.add(inspection)
        await session.commit()
        inspection_id = inspection.id

    principal = Principal(
        user_id="reviewer-1",
        roles=frozenset({Role.REVIEWER}),
        customer_ids=frozenset(),
    )

    async with api_client(session_factory, principal) as client:
        response = await client.post(
            f"/api/v1/inspections/{inspection_id}/certificate",
            json={
                "number": "CERT-997950-1",
                "pdf_object_key": "certificates/CERT-997950-1.pdf",
                "verification_hash": "hash-997950-1",
                "public_token": "public-token-997950-1",
                "valid_until": "2027-06-28",
            },
        )

    assert response.status_code == 409


@pytest.mark.asyncio
async def test_issue_certificate_from_approved_inspection_writes_audit_and_sync(
    session_factory: async_sessionmaker[AsyncSession],
    seeded_session: dict[str, str],
) -> None:
    async with session_factory() as session:
        inspection = Inspection(
            asset_id=seeded_session["vopak_asset_id"],
            inspection_type=InspectionType.SERVICE.value,
            status=InspectionStatus.APPROVED.value,
            result="PASS",
            inspector_user_id="inspector-1",
            reviewer_user_id="reviewer-1",
        )
        session.add(inspection)
        await session.commit()
        inspection_id = inspection.id

    principal = Principal(
        user_id="reviewer-1",
        roles=frozenset({Role.REVIEWER}),
        customer_ids=frozenset(),
    )

    async with api_client(session_factory, principal) as client:
        response = await client.post(
            f"/api/v1/inspections/{inspection_id}/certificate",
            json={
                "number": "CERT-997950-1",
                "pdf_object_key": "certificates/CERT-997950-1.pdf",
                "verification_hash": "hash-997950-1",
                "public_token": "public-token-997950-1",
                "valid_until": "2027-06-28",
            },
        )

    assert response.status_code == 201
    body = response.json()
    assert body["inspection_id"] == inspection_id
    assert body["asset_id"] == seeded_session["vopak_asset_id"]
    assert body["number"] == "CERT-997950-1"
    assert body["certificate_version"] == 1
    assert body["status"] == "ISSUED"
    assert body["valid_until"] == "2027-06-28"

    async with session_factory() as session:
        certificate = (
            await session.scalars(
                select(Certificate).where(Certificate.inspection_id == inspection_id)
            )
        ).one()
        sync_change = (
            await session.scalars(
                select(SyncChange).where(SyncChange.entity == "Certificate")
            )
        ).one()
        audit_event = (
            await session.scalars(
                select(AuditEvent).where(AuditEvent.entity == "Certificate")
            )
        ).one()

        assert certificate.version == 1
        assert certificate.status == "ISSUED"
        assert certificate.issued_by_user_id == "reviewer-1"
        assert sync_change.op == "create"
        assert sync_change.entity_id == certificate.id
        assert audit_event.action == "certificate.issued"
        assert audit_event.after is not None
        assert audit_event.after["number"] == "CERT-997950-1"
        assert await verify_audit_chain(session)


@pytest.mark.asyncio
async def test_certificates_endpoint_lists_with_asset_customer_inspection_context(
    session_factory: async_sessionmaker[AsyncSession],
    seeded_session: dict[str, str],
) -> None:
    async with session_factory() as session:
        vopak_asset = await session.get(Asset, seeded_session["vopak_asset_id"])
        orica_asset = await session.get(Asset, seeded_session["orica_asset_id"])
        assert vopak_asset is not None
        assert orica_asset is not None
        vopak_inspection = Inspection(
            asset=vopak_asset,
            inspection_type=InspectionType.SERVICE.value,
            status=InspectionStatus.APPROVED.value,
            result="PASS",
            inspector_user_id="inspector-1",
            reviewer_user_id="reviewer-1",
        )
        orica_inspection = Inspection(
            asset=orica_asset,
            inspection_type=InspectionType.NEW_ASSET.value,
            status=InspectionStatus.APPROVED.value,
            result="PASS",
            inspector_user_id="inspector-2",
            reviewer_user_id="reviewer-1",
        )
        session.add_all([vopak_inspection, orica_inspection])
        await session.flush()
        session.add_all(
            [
                Certificate.issue_from_inspection(
                    vopak_inspection,
                    number="CERT-997950-1",
                    pdf_object_key="certificates/CERT-997950-1.pdf",
                    verification_hash="hash-997950-1",
                    public_token="public-token-997950-1",
                    issued_by_user_id="reviewer-1",
                    valid_until=date(2027, 6, 28),
                ),
                Certificate.issue_from_inspection(
                    orica_inspection,
                    number="CERT-ORIC-100-1",
                    pdf_object_key="certificates/CERT-ORIC-100-1.pdf",
                    verification_hash="hash-oric-100-1",
                    public_token="public-token-oric-100-1",
                    issued_by_user_id="reviewer-1",
                    valid_until=date(2027, 7, 1),
                ),
            ]
        )
        await session.commit()

    principal = Principal(
        user_id="admin-1",
        roles=frozenset({Role.HMS_ADMIN}),
        customer_ids=frozenset(),
    )

    await _name_asset(session_factory, "997950", "Main Pump Hose")

    async with api_client(session_factory, principal) as client:
        response = await client.get(
            "/api/v1/certificates",
            params={
                "customer_id": seeded_session["vopak_id"],
                "search": "997950",
                "sort": "-issued_at",
            },
        )

    assert response.status_code == 200
    body = response.json()
    assert body["total"] == 1
    certificate = body["items"][0]
    assert certificate["number"] == "CERT-997950-1"
    assert certificate["asset"]["asset_number"] == "997950"
    assert certificate["asset"]["asset_name"] == "Main Pump Hose"
    assert certificate["customer"]["code"] == "VOPA"
    assert certificate["product"]["code"] == "1000GY"
    assert certificate["inspection"]["inspection_type"] == "SERVICE"
    assert certificate["inspection"]["result"] == "PASS"


@pytest.mark.asyncio
async def test_certificates_endpoint_filters_by_product_and_valid_until_range(
    session_factory: async_sessionmaker[AsyncSession],
    seeded_session: dict[str, str],
) -> None:
    async with session_factory() as session:
        vopak_asset = await session.get(Asset, seeded_session["vopak_asset_id"])
        orica_asset = await session.get(Asset, seeded_session["orica_asset_id"])
        assert vopak_asset is not None
        assert orica_asset is not None
        vopak_inspection = Inspection(
            asset=vopak_asset,
            inspection_type=InspectionType.SERVICE.value,
            status=InspectionStatus.APPROVED.value,
            result="PASS",
            inspector_user_id="inspector-1",
            reviewer_user_id="reviewer-1",
        )
        orica_inspection = Inspection(
            asset=orica_asset,
            inspection_type=InspectionType.NEW_ASSET.value,
            status=InspectionStatus.APPROVED.value,
            result="PASS",
            inspector_user_id="inspector-2",
            reviewer_user_id="reviewer-1",
        )
        session.add_all([vopak_inspection, orica_inspection])
        await session.flush()
        session.add_all(
            [
                Certificate.issue_from_inspection(
                    vopak_inspection,
                    number="CERT-997950-1",
                    pdf_object_key="certificates/CERT-997950-1.pdf",
                    verification_hash="hash-997950-1",
                    public_token="public-token-997950-1",
                    issued_by_user_id="reviewer-1",
                    valid_until=date(2027, 6, 28),
                ),
                Certificate.issue_from_inspection(
                    orica_inspection,
                    number="CERT-ORIC-100-1",
                    pdf_object_key="certificates/CERT-ORIC-100-1.pdf",
                    verification_hash="hash-oric-100-1",
                    public_token="public-token-oric-100-1",
                    issued_by_user_id="reviewer-1",
                    valid_until=date(2027, 7, 1),
                ),
            ]
        )
        await session.commit()

    principal = Principal(
        user_id="admin-1",
        roles=frozenset({Role.HMS_ADMIN}),
        customer_ids=frozenset(),
    )

    async with api_client(session_factory, principal) as client:
        response = await client.get(
            "/api/v1/certificates",
            params={
                "product_id": seeded_session["other_product_id"],
                "valid_from": "2027-07-01",
                "valid_to": "2027-07-31",
            },
        )

    assert response.status_code == 200
    assert response.json()["total"] == 1
    assert response.json()["items"][0]["number"] == "CERT-ORIC-100-1"


@pytest.mark.asyncio
async def test_certificate_detail_respects_customer_scope(
    session_factory: async_sessionmaker[AsyncSession],
    seeded_session: dict[str, str],
) -> None:
    async with session_factory() as session:
        asset = await session.get(Asset, seeded_session["vopak_asset_id"])
        assert asset is not None
        inspection = Inspection(
            asset=asset,
            inspection_type=InspectionType.SERVICE.value,
            status=InspectionStatus.APPROVED.value,
            result="PASS",
            inspector_user_id="inspector-1",
            reviewer_user_id="reviewer-1",
        )
        session.add(inspection)
        await session.flush()
        certificate = Certificate.issue_from_inspection(
            inspection,
            number="CERT-997950-1",
            pdf_object_key="certificates/CERT-997950-1.pdf",
            verification_hash="hash-997950-1",
            public_token="public-token-997950-1",
            issued_by_user_id="reviewer-1",
            valid_until=date(2027, 6, 28),
        )
        session.add(certificate)
        await session.commit()
        certificate_id = certificate.id

    visible_principal = Principal(
        user_id="customer-user-1",
        roles=frozenset({Role.CUSTOMER_USER}),
        customer_ids=frozenset({seeded_session["vopak_id"]}),
    )
    hidden_principal = Principal(
        user_id="customer-user-2",
        roles=frozenset({Role.CUSTOMER_USER}),
        customer_ids=frozenset({seeded_session["orica_id"]}),
    )

    async with api_client(session_factory, visible_principal) as client:
        visible_response = await client.get(f"/api/v1/certificates/{certificate_id}")

    async with api_client(session_factory, hidden_principal) as client:
        hidden_response = await client.get(f"/api/v1/certificates/{certificate_id}")

    assert visible_response.status_code == 200
    assert visible_response.json()["number"] == "CERT-997950-1"
    assert visible_response.json()["customer"]["code"] == "VOPA"
    assert hidden_response.status_code == 404


@pytest.mark.asyncio
async def test_certificate_lifecycle_actions_revoke_and_supersede_with_audit(
    session_factory: async_sessionmaker[AsyncSession],
    seeded_session: dict[str, str],
) -> None:
    async with session_factory() as session:
        vopak_asset = await session.get(Asset, seeded_session["vopak_asset_id"])
        orica_asset = await session.get(Asset, seeded_session["orica_asset_id"])
        assert vopak_asset is not None
        assert orica_asset is not None
        revoke_inspection = Inspection(
            asset=vopak_asset,
            inspection_type=InspectionType.SERVICE.value,
            status=InspectionStatus.APPROVED.value,
            result="PASS",
            inspector_user_id="inspector-1",
            reviewer_user_id="reviewer-1",
        )
        supersede_inspection = Inspection(
            asset=orica_asset,
            inspection_type=InspectionType.SERVICE.value,
            status=InspectionStatus.APPROVED.value,
            result="PASS",
            inspector_user_id="inspector-2",
            reviewer_user_id="reviewer-1",
        )
        session.add_all([revoke_inspection, supersede_inspection])
        await session.flush()
        revoked_certificate = Certificate.issue_from_inspection(
            revoke_inspection,
            number="CERT-997950-1",
            pdf_object_key="certificates/CERT-997950-1.pdf",
            verification_hash="hash-997950-1",
            public_token="public-token-997950-1",
            issued_by_user_id="reviewer-1",
            valid_until=date(2027, 6, 28),
        )
        superseded_certificate = Certificate.issue_from_inspection(
            supersede_inspection,
            number="CERT-ORIC-100-1",
            pdf_object_key="certificates/CERT-ORIC-100-1.pdf",
            verification_hash="hash-oric-100-1",
            public_token="public-token-oric-100-1",
            issued_by_user_id="reviewer-1",
            valid_until=date(2027, 7, 1),
        )
        session.add_all([revoked_certificate, superseded_certificate])
        await session.commit()
        revoked_certificate_id = revoked_certificate.id
        superseded_certificate_id = superseded_certificate.id

    principal = Principal(
        user_id="reviewer-1",
        roles=frozenset({Role.REVIEWER}),
        customer_ids=frozenset(),
    )

    async with api_client(session_factory, principal) as client:
        revoke_response = await client.post(
            f"/api/v1/certificates/{revoked_certificate_id}/revoke"
        )
        supersede_response = await client.post(
            f"/api/v1/certificates/{superseded_certificate_id}/supersede"
        )

    assert revoke_response.status_code == 200
    assert revoke_response.json()["status"] == CertificateStatus.REVOKED.value
    assert supersede_response.status_code == 200
    assert supersede_response.json()["status"] == CertificateStatus.SUPERSEDED.value

    async with session_factory() as session:
        revoked = await session.get(Certificate, revoked_certificate_id)
        superseded = await session.get(Certificate, superseded_certificate_id)
        sync_changes = (
            await session.scalars(
                select(SyncChange)
                .where(SyncChange.entity == "Certificate")
                .order_by(SyncChange.seq)
            )
        ).all()
        audit_events = (
            await session.scalars(
                select(AuditEvent)
                .where(AuditEvent.entity == "Certificate")
                .order_by(AuditEvent.sequence)
            )
        ).all()

        assert revoked is not None
        assert superseded is not None
        assert revoked.status == CertificateStatus.REVOKED.value
        assert superseded.status == CertificateStatus.SUPERSEDED.value
        assert [change.op for change in sync_changes] == ["update", "update"]
        assert [event.action for event in audit_events] == [
            "certificate.revoked",
            "certificate.superseded",
        ]
        assert audit_events[0].before is not None
        assert audit_events[0].before["status"] == CertificateStatus.ISSUED.value
        assert audit_events[1].after is not None
        assert audit_events[1].after["status"] == CertificateStatus.SUPERSEDED.value
        assert await verify_audit_chain(session)


@pytest.mark.asyncio
async def test_booking_approval_is_refused_while_the_customer_is_archived(
    session_factory: async_sessionmaker[AsyncSession],
    seeded_session: dict[str, str],
) -> None:
    async with session_factory() as session:
        session.add(
            User(
                id="inspector-1",
                oidc_subject="local:inspector-1",
                email="inspector@example.test",
                role=Role.INSPECTOR.value,
                account_status=AccountStatus.ACTIVE.value,
            )
        )
        await session.commit()
    customer = Principal(
        user_id="customer-user-1",
        roles=frozenset({Role.CUSTOMER_USER}),
        customer_ids=frozenset({seeded_session["vopak_id"]}),
    )
    super_admin = Principal(
        user_id="super-1",
        roles=frozenset({Role.SUPER_ADMIN}),
        customer_ids=frozenset(),
    )
    admin = Principal(
        user_id="admin-1",
        roles=frozenset({Role.HMS_ADMIN}),
        customer_ids=frozenset(),
    )

    async with api_client(session_factory, customer) as client:
        availability = await client.get(
            "/api/v1/inspection-availability",
            params={
                "customer_id": seeded_session["vopak_id"],
                "location_id": seeded_session["vopak_location_id"],
                "local_date": "2027-10-01",
                "duration_minutes": 60,
            },
        )
        requested = await client.post(
            "/api/v1/inspection-bookings",
            json={
                "customer_id": seeded_session["vopak_id"],
                "location_id": seeded_session["vopak_location_id"],
                "asset_ids": [seeded_session["vopak_asset_id"]],
                "availability_quote_id": availability.json()["items"][0]["quote_id"],
            },
        )
    assert requested.status_code == 201
    booking_id = requested.json()["id"]
    approve = f"/api/v1/inspection-bookings/{booking_id}/approve"
    body = {"inspector_user_id": "inspector-1"}

    async with api_client(session_factory, super_admin) as client:
        archived = await client.post(
            f"/api/v1/customers/{seeded_session['vopak_id']}/archive"
        )
    async with api_client(session_factory, admin) as client:
        blocked = await client.post(approve, json=body)
        still_pending = await client.get(f"/api/v1/inspection-bookings/{booking_id}")
    async with session_factory() as session:
        drafts_while_blocked = await session.scalar(
            select(func.count())
            .select_from(Inspection)
            .where(Inspection.booking_id == booking_id)
        )
    async with api_client(session_factory, super_admin) as client:
        restored = await client.post(
            f"/api/v1/customers/{seeded_session['vopak_id']}/restore"
        )
    async with api_client(session_factory, admin) as client:
        approved = await client.post(approve, json=body)

    assert archived.status_code == 200
    assert blocked.status_code == 409
    assert blocked.json()["detail"] == (
        "This customer is archived. Restore it before adding new work."
    )
    assert still_pending.json()["status"] == "PENDING_APPROVAL"
    assert restored.status_code == 200
    assert approved.status_code == 200
    assert approved.json()["status"] == "APPROVED"
    # The blocked attempt created no work.
    assert drafts_while_blocked == 0
