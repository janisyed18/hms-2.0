from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, date, datetime, time, timedelta
from typing import Annotated, Any, Literal, cast
from uuid import uuid4
from zoneinfo import ZoneInfo

import tzdata  # type: ignore[import-untyped]
from fastapi import APIRouter, Depends, Header, HTTPException, Query, Response, status
from sqlalchemy import and_, desc, false, func, or_, select
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import joinedload, lazyload, load_only, selectinload
from sqlalchemy.sql import Select

from hms_backend.app.api.dependencies import get_current_principal, get_session
from hms_backend.app.api.history import batch_summary
from hms_backend.app.api.schemas import (
    ActivityBucketRead,
    ActivityRead,
    ActivityTotalsRead,
    AdditionalRequirement,
    AnalyticsCertificateCoverageRead,
    AnalyticsCustomerRiskRead,
    AnalyticsFleetPostureRead,
    AnalyticsInspectionOutcomeRead,
    AnalyticsOverviewRead,
    AssetCertificateHistoryRead,
    AssetConfigurationLookupsRead,
    AssetCreate,
    AssetEndRead,
    AssetEndWrite,
    AssetInspectionHistoryRead,
    AssetListResponse,
    AssetPressureRatingRead,
    AssetRead,
    AssetUpdate,
    AssetWorkflowActionRead,
    AssetWorkflowContextRead,
    AssetWorkflowRead,
    AssetWorkflowRelatedRead,
    CatalogItemListResponse,
    CatalogItemRead,
    CertificateCreate,
    CertificateInspectionSummary,
    CertificateListResponse,
    CertificateRead,
    CustomerContactCreate,
    CustomerContactRead,
    CustomerContactUpdate,
    CustomerCreate,
    CustomerDeleteRequest,
    CustomerDeletionRead,
    CustomerListResponse,
    CustomerLocationContactRead,
    CustomerLocationContactWrite,
    CustomerLocationCreate,
    CustomerLocationRead,
    CustomerLocationUpdate,
    CustomerMetricsRead,
    CustomerRead,
    CustomerSummary,
    CustomerSummaryRead,
    CustomerUpdate,
    DashboardDueRead,
    DashboardRead,
    DashboardRetestRead,
    DashboardReviewRead,
    FleetStatusRead,
    InspectionAppointmentChangeRequestApproval,
    InspectionAppointmentChangeRequestCreate,
    InspectionAppointmentChangeRequestRead,
    InspectionAppointmentRead,
    InspectionAssetSummary,
    InspectionAvailabilityListResponse,
    InspectionAvailabilityRead,
    InspectionBookingApproval,
    InspectionBookingCancelRequest,
    InspectionBookingCreate,
    InspectionBookingInspectorReassignment,
    InspectionBookingListResponse,
    InspectionBookingRead,
    InspectionBookingRejectRequest,
    InspectionCreate,
    InspectionListResponse,
    InspectionRead,
    InspectionRejectRequest,
    InspectionScheduleResponse,
    InspectionUpdate,
    LocationSummary,
    LookupListResponse,
    LookupRead,
    MyWorkActionRead,
    MyWorkItemRead,
    MyWorkRead,
    MyWorkSummaryRead,
    PpeRequirement,
    PressureTestRead,
    PressureTestWrite,
    ProductCreate,
    ProductListResponse,
    ProductRead,
    ProductSummary,
    ProductUpdate,
    RetestEscalationResponse,
    RetestScheduleListResponse,
    RetestScheduleRead,
    RetestScheduleSummary,
    RetestScheduleUpdate,
    RetestScheduleWrite,
    ScheduleInspectorRead,
    StandardCreate,
    StandardUpdate,
)
from hms_backend.app.core.cache import (
    cache_delete_prefix,
    cache_get_json,
    cache_set_json,
)
from hms_backend.app.core.config import settings
from hms_backend.app.core.inspector_access import (
    assigned_assets,
    assigned_bookings,
    is_inspector_scoped,
    lock_assigned_bookings,
)
from hms_backend.app.core.lifecycle import (
    ensure_not_referenced,
    require_super_admin,
)
from hms_backend.app.core.object_storage import (
    get_history_storage,
    get_object_storage,
)
from hms_backend.app.core.rbac import (
    Permission,
    Principal,
    has_permission,
    is_customer_scoped,
    require_permission,
)
from hms_backend.app.core.repository import record_create, record_update, soft_delete
from hms_backend.app.models.base import utc_now
from hms_backend.app.modules.assets.models import (
    Asset,
    AssetEndConfiguration,
    AssetLifecycleStatus,
    AssetNumberCounter,
)
from hms_backend.app.modules.assets.pressure import rated_pressures
from hms_backend.app.modules.assets.workflow import (
    Capabilities,
    resolve_asset_workflow,
)
from hms_backend.app.modules.certificates.engine_client import (
    CertificateEngineError,
    get_certificate_engine,
)
from hms_backend.app.modules.certificates.issuance import (
    AssetNotCertifiableError,
    CertificateAlreadyIssuedError,
    CertificateConflictError,
    CertificateSignatureError,
    CertificateStorageError,
    InspectionNotApprovedError,
    generate_and_store_certificate,
    generate_certificate_number,
    generate_public_token,
)
from hms_backend.app.modules.certificates.models import (
    Certificate,
    CertificateIssueError,
    CertificateStatus,
)
from hms_backend.app.modules.customers.models import (
    Customer,
    CustomerContact,
    CustomerLocation,
    CustomerLocationContact,
)
from hms_backend.app.modules.history.service import (
    build_impact,
    delete_customer_with_history,
    deletion_unavailable_reason,
)
from hms_backend.app.modules.identity.models import AccountStatus, User
from hms_backend.app.modules.inspections.models import (
    Inspection,
    InspectionAllocationState,
    InspectionAppointment,
    InspectionAppointmentChangeRequest,
    InspectionAppointmentRevision,
    InspectionAppointmentStatus,
    InspectionAvailabilityQuote,
    InspectionBooking,
    InspectionBookingAsset,
    InspectionBookingStatus,
    InspectionChangeRequestStatus,
    InspectionResourceAllocation,
    InspectionStatus,
    PressureTestResult,
)
from hms_backend.app.modules.inspections.workflow import (
    InvalidTransitionError,
    begin_rework,
    is_editable,
    is_failed,
    mark_approved,
    mark_rejected,
    mark_submitted,
    require_transition,
    start,
    submission_gaps,
)
from hms_backend.app.modules.notifications.enums import NotificationCategory
from hms_backend.app.modules.notifications.outbox import (
    emit_event,
    emit_event_if_absent,
)
from hms_backend.app.modules.products.models import Product
from hms_backend.app.modules.reference.models import (
    AttachMethod,
    Coupling,
    CouplingAddOn,
    Material,
    NominalBore,
    Standard,
)
from hms_backend.app.modules.reporting.activity import SERIES, activity_counts
from hms_backend.app.modules.reporting.periods import (
    PeriodError,
    build_buckets,
    choose_granularity,
)
from hms_backend.app.modules.reporting.periods import reference as reporting_reference
from hms_backend.app.modules.reporting.service import (
    certificate_coverage,
    customer_risk,
    due_soon_conditions,
    escalation_conditions,
    fleet_status,
    inspection_outcomes,
    overdue_conditions,
    retest_counts,
)
from hms_backend.app.modules.scheduling.models import (
    RetestSchedule,
    RetestScheduleStatus,
)
from hms_backend.app.modules.work.service import get_my_work

router = APIRouter()

SessionDep = Annotated[AsyncSession, Depends(get_session)]
PrincipalDep = Annotated[Principal, Depends(get_current_principal)]
LimitParam = Annotated[int, Query(ge=1, le=100)]
OffsetParam = Annotated[int, Query(ge=0)]
IfMatchHeader = Annotated[str | None, Header(alias="If-Match")]
IdempotencyKeyHeader = Annotated[
    str | None, Header(alias="Idempotency-Key", min_length=8, max_length=80)
]
ReportingStartParam = Annotated[datetime | None, Query()]
ReportingEndParam = Annotated[datetime | None, Query()]


def _require_asset_read(principal: Principal) -> None:
    try:
        require_permission(principal, Permission.ASSET_READ)
    except PermissionError as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=str(exc),
        ) from exc


def _require_customer_read(principal: Principal) -> None:
    try:
        require_permission(principal, Permission.CUSTOMER_READ)
    except PermissionError as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=str(exc),
        ) from exc


def _require_customer_write(principal: Principal) -> None:
    try:
        require_permission(principal, Permission.CUSTOMER_WRITE)
    except PermissionError as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=str(exc),
        ) from exc


def _require_reference_admin(principal: Principal) -> None:
    try:
        require_permission(principal, Permission.REFERENCE_ADMIN)
    except PermissionError as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=str(exc),
        ) from exc


def _require_asset_write(principal: Principal) -> None:
    try:
        require_permission(principal, Permission.ASSET_WRITE)
    except PermissionError as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=str(exc),
        ) from exc


def _require_inspection_write(principal: Principal) -> None:
    try:
        require_permission(principal, Permission.INSPECTION_WRITE)
    except PermissionError as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=str(exc),
        ) from exc


def _require_inspection_booking(principal: Principal) -> None:
    try:
        require_permission(principal, Permission.INSPECTION_BOOK)
    except PermissionError as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=str(exc),
        ) from exc


def _require_inspection_review(principal: Principal) -> None:
    try:
        require_permission(principal, Permission.INSPECTION_REVIEW)
    except PermissionError as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=str(exc),
        ) from exc


def _require_certificate_issue(principal: Principal) -> None:
    try:
        require_permission(principal, Permission.CERTIFICATE_ISSUE)
    except PermissionError as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=str(exc),
        ) from exc


def _require_certificate_approve(principal: Principal) -> None:
    try:
        require_permission(principal, Permission.CERTIFICATE_APPROVE)
    except PermissionError as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=str(exc),
        ) from exc


async def _count(session: AsyncSession, statement: Select[Any]) -> int:
    count_statement = select(func.count()).select_from(
        statement.order_by(None).subquery()
    )
    return await session.scalar(count_statement) or 0


def _reporting_window(
    start_at: datetime | None,
    end_at: datetime | None,
) -> tuple[datetime, datetime] | None:
    if start_at is None and end_at is None:
        return None
    if start_at is None or end_at is None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="start_at and end_at must be supplied together",
        )

    start = (
        start_at.astimezone(UTC) if start_at.tzinfo else start_at.replace(tzinfo=UTC)
    )
    end = end_at.astimezone(UTC) if end_at.tzinfo else end_at.replace(tzinfo=UTC)
    if start >= end:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="end_at must be later than start_at",
        )
    return start, end


def _etag_for_version(version: int) -> str:
    return f'"{version}"'


def _set_etag(response: Response, version: int) -> None:
    response.headers["ETag"] = _etag_for_version(version)


def _enforce_if_match(if_match: str | None, version: int) -> None:
    if if_match is None:
        return

    requested_tags = {tag.strip() for tag in if_match.split(",")}
    if "*" in requested_tags or _etag_for_version(version) in requested_tags:
        return

    raise HTTPException(
        status_code=status.HTTP_412_PRECONDITION_FAILED,
        detail="Resource version does not match",
    )


def _apply_sort(
    statement: Select[Any],
    model: type[Any],
    sort: str | None,
    allowed_fields: frozenset[str],
    *,
    default: str,
) -> Select[Any]:
    requested_sort = sort or default
    descending = requested_sort.startswith("-")
    field_name = requested_sort[1:] if descending else requested_sort
    if field_name not in allowed_fields:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Unsupported sort field: {field_name}",
        )

    sort_column = getattr(model, field_name)
    return statement.order_by(sort_column.desc() if descending else sort_column.asc())


@router.post(
    "/reference/standards",
    response_model=LookupRead,
    status_code=status.HTTP_201_CREATED,
)
async def create_standard(
    payload: StandardCreate,
    session: SessionDep,
    principal: PrincipalDep,
) -> LookupRead:
    _require_reference_admin(principal)
    standard = Standard(
        code=payload.code.strip().upper(),
        name=payload.name.strip(),
        enabled=payload.enabled,
    )
    session.add(standard)
    await record_create(
        session,
        standard,
        actor_id=principal.user_id,
        action="standard.created",
    )
    await session.commit()
    await cache_delete_prefix(_STANDARDS_CACHE_PREFIX)
    return LookupRead(id=standard.id, code=standard.code, name=standard.name)


_STANDARDS_CACHE_PREFIX = "reference:standards:"

_REFERENCE_CATALOGS: dict[str, tuple[type[Any], str]] = {
    "standards": (Standard, "name"),
    "couplings": (Coupling, "name"),
    "coupling-add-ons": (CouplingAddOn, "name"),
    "attach-methods": (AttachMethod, "name"),
    "materials": (Material, "name"),
    "nominal-bores": (NominalBore, "label"),
}


async def _active_lookup_items(
    session: AsyncSession,
    model: type[Any],
    *,
    label_attribute: str = "name",
) -> list[LookupRead]:
    rows = (
        await session.scalars(
            select(model)
            .where(model.enabled.is_(True), model.deleted_at.is_(None))
            .order_by(model.code)
        )
    ).all()
    return [
        LookupRead(id=row.id, code=row.code, name=getattr(row, label_attribute))
        for row in rows
    ]


def _reference_catalog_or_404(category: str) -> tuple[type[Any], str]:
    catalog = _REFERENCE_CATALOGS.get(category)
    if catalog is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Reference catalog not found",
        )
    return catalog


def _reference_lookup_read(record: Any, label_attribute: str) -> CatalogItemRead:
    return CatalogItemRead(
        id=record.id,
        code=record.code,
        name=getattr(record, label_attribute),
        enabled=record.enabled,
    )


@router.get(
    "/reference/catalog/{category}", response_model=CatalogItemListResponse
)
async def list_reference_catalog(
    category: str,
    session: SessionDep,
    principal: PrincipalDep,
    include_disabled: bool = False,
) -> CatalogItemListResponse:
    _require_asset_read(principal)
    if include_disabled:
        # Disabled items stay out of selectors; only catalog administrators manage them.
        _require_reference_admin(principal)
    model, label_attribute = _reference_catalog_or_404(category)
    statement = select(model).where(model.deleted_at.is_(None))
    if not include_disabled:
        statement = statement.where(model.enabled.is_(True))
    rows = (await session.scalars(statement.order_by(model.code))).all()
    return CatalogItemListResponse(
        items=[_reference_lookup_read(row, label_attribute) for row in rows]
    )


@router.post(
    "/reference/catalog/{category}",
    response_model=CatalogItemRead,
    status_code=status.HTTP_201_CREATED,
)
async def create_reference_catalog_item(
    category: str,
    payload: StandardCreate,
    session: SessionDep,
    principal: PrincipalDep,
) -> CatalogItemRead:
    _require_reference_admin(principal)
    model, label_attribute = _reference_catalog_or_404(category)
    attributes = {
        "code": payload.code.strip().upper(),
        label_attribute: payload.name.strip(),
        "enabled": payload.enabled,
    }
    record = model(**attributes)
    session.add(record)
    await record_create(
        session,
        record,
        actor_id=principal.user_id,
        action=f"{model.__name__.lower()}.created",
    )
    await session.commit()
    return _reference_lookup_read(record, label_attribute)


@router.patch(
    "/reference/catalog/{category}/{record_id}",
    response_model=CatalogItemRead,
)
async def update_reference_catalog_item(
    category: str,
    record_id: str,
    payload: StandardUpdate,
    session: SessionDep,
    principal: PrincipalDep,
    response: Response,
    if_match: IfMatchHeader = None,
) -> CatalogItemRead:
    _require_reference_admin(principal)
    model, label_attribute = _reference_catalog_or_404(category)
    record = await session.get(model, record_id)
    if record is None or record.deleted_at is not None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Reference catalog item not found",
        )
    _enforce_if_match(if_match, record.version)

    before = record.to_audit_dict()
    updates = payload.model_dump(exclude_unset=True)
    if "code" in updates and payload.code is not None:
        record.code = payload.code.strip().upper()
    if "name" in updates and payload.name is not None:
        setattr(record, label_attribute, payload.name.strip())
    if "enabled" in updates and payload.enabled is not None:
        record.enabled = payload.enabled

    await record_update(
        session,
        record,
        actor_id=principal.user_id,
        action=f"{model.__name__.lower()}.updated",
        before=before,
    )
    await session.commit()
    _set_etag(response, record.version)
    return _reference_lookup_read(record, label_attribute)


@router.delete(
    "/reference/catalog/{category}/{record_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
async def delete_reference_catalog_item(
    category: str,
    record_id: str,
    session: SessionDep,
    principal: PrincipalDep,
    if_match: IfMatchHeader = None,
) -> Response:
    _require_reference_admin(principal)
    require_super_admin(principal)
    model, _ = _reference_catalog_or_404(category)
    record = await session.get(model, record_id)
    if record is None or record.deleted_at is not None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Reference catalog item not found",
        )
    _enforce_if_match(if_match, record.version)
    await ensure_not_referenced(
        session,
        model,
        record.id,
        what="reference item",
        alternative="Disable it instead; history keeps its reference.",
    )
    await soft_delete(
        session,
        record,
        actor_id=principal.user_id,
        action=f"{model.__name__.lower()}.deleted",
    )
    await session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get(
    "/reference/asset-configuration",
    response_model=AssetConfigurationLookupsRead,
)
async def list_asset_configuration_lookups(
    session: SessionDep,
    principal: PrincipalDep,
) -> AssetConfigurationLookupsRead:
    _require_asset_read(principal)
    return AssetConfigurationLookupsRead(
        materials=await _active_lookup_items(session, Material),
        couplings=await _active_lookup_items(session, Coupling),
        coupling_add_ons=await _active_lookup_items(session, CouplingAddOn),
        attach_methods=await _active_lookup_items(session, AttachMethod),
        nominal_bores=await _active_lookup_items(
            session,
            NominalBore,
            label_attribute="label",
        ),
    )


@router.get("/reference/standards", response_model=LookupListResponse)
async def list_standards(
    session: SessionDep,
    principal: PrincipalDep,
    sort: str | None = None,
) -> LookupListResponse:
    _require_asset_read(principal)

    # Reference standards are global (not customer-scoped) and change rarely, so
    # the enabled list is cached and invalidated on any standard mutation.
    cache_key = f"{_STANDARDS_CACHE_PREFIX}{sort or 'default'}"
    cached = await cache_get_json(cache_key)
    if cached is not None:
        return LookupListResponse.model_validate(cached)

    statement = select(Standard).where(
        Standard.enabled.is_(True),
        Standard.deleted_at.is_(None),
    )
    statement = _apply_sort(
        statement,
        Standard,
        sort,
        frozenset({"code", "name", "created_at", "updated_at"}),
        default="code",
    )
    standards = (await session.scalars(statement)).all()

    result = LookupListResponse(
        items=[
            LookupRead(id=standard.id, code=standard.code, name=standard.name)
            for standard in standards
        ]
    )
    await cache_set_json(cache_key, result.model_dump(mode="json"))
    return result


@router.patch("/reference/standards/{standard_id}", response_model=LookupRead)
async def update_standard(
    standard_id: str,
    payload: StandardUpdate,
    session: SessionDep,
    principal: PrincipalDep,
    response: Response,
    if_match: IfMatchHeader = None,
) -> LookupRead:
    _require_reference_admin(principal)
    standard = await session.get(Standard, standard_id)
    if standard is None or standard.deleted_at is not None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Standard not found",
        )
    _enforce_if_match(if_match, standard.version)

    before = standard.to_audit_dict()
    updates = payload.model_dump(exclude_unset=True)
    if "code" in updates and payload.code is not None:
        standard.code = payload.code.strip().upper()
    if "name" in updates and payload.name is not None:
        standard.name = payload.name.strip()
    if "enabled" in updates and payload.enabled is not None:
        standard.enabled = payload.enabled

    await record_update(
        session,
        standard,
        actor_id=principal.user_id,
        action="standard.updated",
        before=before,
    )
    await session.commit()
    await cache_delete_prefix(_STANDARDS_CACHE_PREFIX)
    _set_etag(response, standard.version)
    return LookupRead(id=standard.id, code=standard.code, name=standard.name)


@router.delete(
    "/reference/standards/{standard_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
async def delete_standard(
    standard_id: str,
    session: SessionDep,
    principal: PrincipalDep,
    if_match: IfMatchHeader = None,
) -> Response:
    _require_reference_admin(principal)
    require_super_admin(principal)
    standard = await _get_standard_or_404(session, standard_id)
    if standard is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Standard not found",
        )
    _enforce_if_match(if_match, standard.version)
    await ensure_not_referenced(
        session,
        Standard,
        standard.id,
        what="standard",
        alternative="Disable it instead; history keeps its reference.",
    )

    await soft_delete(
        session,
        standard,
        actor_id=principal.user_id,
        action="standard.deleted",
    )
    await session.commit()
    await cache_delete_prefix(_STANDARDS_CACHE_PREFIX)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/customers",
    response_model=CustomerRead,
    status_code=status.HTTP_201_CREATED,
)
async def create_customer(
    payload: CustomerCreate,
    session: SessionDep,
    principal: PrincipalDep,
) -> CustomerRead:
    _require_customer_write(principal)
    customer = Customer(
        code=_customer_code(payload.code),
        name=payload.name.strip(),
        notes=_clean_optional(payload.notes),
        retest_enabled=payload.retest_enabled,
        default_retest_months=payload.default_retest_months,
    )
    session.add(customer)
    await record_create(
        session,
        customer,
        actor_id=principal.user_id,
        action="customer.created",
    )
    for location_payload in payload.locations:
        location = CustomerLocation(
            customer=customer,
            name=location_payload.name.strip(),
            address_1=_clean_optional(location_payload.address_1),
            address_2=_clean_optional(location_payload.address_2),
            city=_clean_optional(location_payload.city),
            state=_clean_optional(location_payload.state),
            country=_clean_optional(location_payload.country),
            site_contact_name=_clean_optional(location_payload.site_contact_name),
            site_contact_mobile=_clean_optional(location_payload.site_contact_mobile),
            site_contact_email=_clean_optional(location_payload.site_contact_email),
            notes=_clean_optional(location_payload.notes),
            ppe_requirements=list(location_payload.ppe_requirements or []),
            additional_requirements=list(
                location_payload.additional_requirements or []
            ),
            **_location_scheduling_values(location_payload),
        )
        _validate_location_scheduling(location)
        session.add(location)
        contacts = location_payload.contacts
        if not contacts and location_payload.site_contact_name:
            contacts = [
                CustomerLocationContactWrite(
                    name=location_payload.site_contact_name,
                    phone=location_payload.site_contact_mobile,
                    email=location_payload.site_contact_email,
                )
            ]
        if contacts:
            await _replace_location_contacts(
                session,
                location,
                contacts,
                actor_id=principal.user_id,
            )
        await record_create(
            session,
            location,
            actor_id=principal.user_id,
            action="customer_location.created",
        )
    await session.commit()
    loaded = await _get_visible_customer_or_404(session, customer.id, principal)
    return _customer_read(loaded, _NO_ASSETS)


@router.get("/customers", response_model=CustomerListResponse)
async def list_customers(
    session: SessionDep,
    principal: PrincipalDep,
    search: str | None = None,
    lifecycle: Annotated[str, Query(pattern="^(active|archived|all)$")] = "active",
    sort: str | None = None,
    limit: LimitParam = 50,
    offset: OffsetParam = 0,
) -> CustomerListResponse:
    _require_customer_read(principal)
    statement = _customer_statement().where(Customer.deleted_at.is_(None))
    if lifecycle == "active":
        statement = statement.where(Customer.archived_at.is_(None))
    elif lifecycle == "archived":
        statement = statement.where(Customer.archived_at.is_not(None))
    statement = _apply_customer_scope(statement, principal)
    if search:
        search_pattern = f"%{search.lower()}%"
        statement = statement.where(
            or_(
                func.lower(Customer.code).like(search_pattern),
                func.lower(Customer.name).like(search_pattern),
            )
        )

    total = await _count(session, statement)
    statement = _apply_sort(
        statement,
        Customer,
        sort,
        frozenset({"code", "name", "created_at", "updated_at"}),
        default="code",
    )
    customers = (await session.scalars(statement.offset(offset).limit(limit))).all()
    metrics = await _customer_asset_metrics(
        session, principal, [customer.id for customer in customers]
    )
    return CustomerListResponse(
        total=total,
        limit=limit,
        offset=offset,
        items=[
            await _customer_read_for_principal(
                session, customer, principal, metrics.get(customer.id, _NO_ASSETS)
            )
            for customer in customers
        ],
    )


@router.get("/customers/summary", response_model=CustomerSummaryRead)
async def customers_summary(
    session: SessionDep,
    principal: PrincipalDep,
) -> CustomerSummaryRead:
    _require_customer_read(principal)
    visible = _apply_customer_scope(
        select(Customer.id, Customer.archived_at).where(Customer.deleted_at.is_(None)),
        principal,
    ).subquery()
    active = await session.scalar(
        select(func.count()).select_from(visible).where(visible.c.archived_at.is_(None))
    )
    archived = await session.scalar(
        select(func.count())
        .select_from(visible)
        .where(visible.c.archived_at.is_not(None))
    )
    locations = await session.scalar(
        select(func.count())
        .select_from(CustomerLocation)
        .where(
            CustomerLocation.deleted_at.is_(None),
            CustomerLocation.customer_id.in_(select(visible.c.id)),
        )
    )
    assets = await session.scalar(
        _apply_asset_scope(
            select(func.count())
            .select_from(Asset)
            .where(
                Asset.deleted_at.is_(None),
                Asset.customer_id.in_(select(visible.c.id)),
            ),
            principal,
        )
    )
    return CustomerSummaryRead(
        active_customers=active or 0,
        archived_customers=archived or 0,
        locations=locations or 0,
        assets=assets or 0,
    )


@router.post(
    "/customers/{customer_id}/locations",
    response_model=CustomerLocationRead,
    status_code=status.HTTP_201_CREATED,
)
async def create_customer_location(
    customer_id: str,
    payload: CustomerLocationCreate,
    session: SessionDep,
    principal: PrincipalDep,
) -> CustomerLocationRead:
    _require_customer_write(principal)
    customer = await _get_visible_customer_or_404(session, customer_id, principal)
    _require_active_customer(customer)
    location = CustomerLocation(
        customer=customer,
        name=payload.name.strip(),
        address_1=_clean_optional(payload.address_1),
        address_2=_clean_optional(payload.address_2),
        city=_clean_optional(payload.city),
        state=_clean_optional(payload.state),
        country=_clean_optional(payload.country),
        site_contact_name=_clean_optional(payload.site_contact_name),
        site_contact_mobile=_clean_optional(payload.site_contact_mobile),
        site_contact_email=_clean_optional(payload.site_contact_email),
        notes=_clean_optional(payload.notes),
        ppe_requirements=list(payload.ppe_requirements),
        additional_requirements=list(payload.additional_requirements),
        **_location_scheduling_values(payload),
    )
    _validate_location_scheduling(location)
    session.add(location)
    contacts = payload.contacts
    if not contacts and payload.site_contact_name:
        contacts = [
            CustomerLocationContactWrite(
                name=payload.site_contact_name,
                phone=payload.site_contact_mobile,
                email=payload.site_contact_email,
            )
        ]
    if contacts:
        await _replace_location_contacts(
            session, location, contacts, actor_id=principal.user_id
        )
    await record_create(
        session,
        location,
        actor_id=principal.user_id,
        action="customer_location.created",
    )
    await session.commit()
    await session.refresh(location, attribute_names=["contacts"])
    return _customer_location_read(location)


@router.patch(
    "/customers/{customer_id}/locations/{location_id}",
    response_model=CustomerLocationRead,
)
async def update_customer_location(
    customer_id: str,
    location_id: str,
    payload: CustomerLocationUpdate,
    session: SessionDep,
    principal: PrincipalDep,
) -> CustomerLocationRead:
    _require_customer_write(principal)
    location = await _get_visible_customer_location_or_404(
        session,
        customer_id,
        location_id,
        principal,
    )
    before = location.to_audit_dict()
    updates = payload.model_dump(exclude_unset=True)
    if "name" in updates and payload.name is not None:
        location.name = payload.name.strip()
    if "address_1" in updates:
        location.address_1 = _clean_optional(payload.address_1)
    if "address_2" in updates:
        location.address_2 = _clean_optional(payload.address_2)
    if "city" in updates:
        location.city = _clean_optional(payload.city)
    if "state" in updates:
        location.state = _clean_optional(payload.state)
    if "country" in updates:
        location.country = _clean_optional(payload.country)
    if "site_contact_name" in updates:
        location.site_contact_name = _clean_optional(payload.site_contact_name)
    if "site_contact_mobile" in updates:
        location.site_contact_mobile = _clean_optional(payload.site_contact_mobile)
    if "site_contact_email" in updates:
        location.site_contact_email = _clean_optional(payload.site_contact_email)
    if "notes" in updates:
        location.notes = _clean_optional(payload.notes)
    if "contacts" in updates and payload.contacts is not None:
        await _replace_location_contacts(
            session, location, payload.contacts, actor_id=principal.user_id
        )
    elif any(
        field in updates
        for field in ("site_contact_name", "site_contact_mobile", "site_contact_email")
    ):
        active_contact = next(
            (contact for contact in location.contacts if contact.deleted_at is None),
            None,
        )
        if active_contact is None and location.site_contact_name:
            await _replace_location_contacts(
                session,
                location,
                [
                    CustomerLocationContactWrite(
                        name=location.site_contact_name,
                        phone=location.site_contact_mobile,
                        email=location.site_contact_email,
                    )
                ],
                actor_id=principal.user_id,
            )
        elif active_contact is not None:
            contact_before = active_contact.to_audit_dict()
            active_contact.name = location.site_contact_name or active_contact.name
            active_contact.phone = location.site_contact_mobile
            active_contact.email = location.site_contact_email
            await record_update(
                session,
                active_contact,
                actor_id=principal.user_id,
                action="customer_location_contact.updated",
                before=contact_before,
            )
    if "ppe_requirements" in updates and payload.ppe_requirements is not None:
        location.ppe_requirements = list(payload.ppe_requirements)
    if (
        "additional_requirements" in updates
        and payload.additional_requirements is not None
    ):
        location.additional_requirements = list(payload.additional_requirements)
    _update_location_scheduling(location, payload, set(updates))

    await record_update(
        session,
        location,
        actor_id=principal.user_id,
        action="customer_location.updated",
        before=before,
    )
    await session.commit()
    await session.refresh(location, attribute_names=["contacts"])
    return _customer_location_read(location)


@router.delete(
    "/customers/{customer_id}/locations/{location_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
async def delete_customer_location(
    customer_id: str,
    location_id: str,
    session: SessionDep,
    principal: PrincipalDep,
) -> Response:
    _require_customer_write(principal)
    require_super_admin(principal)
    location = await _get_visible_customer_location_or_404(
        session,
        customer_id,
        location_id,
        principal,
    )
    # Serialise deletes per customer: the count below must not be read while another
    # delete of this customer's locations is uncommitted, or two could both see two.
    await session.execute(
        select(Customer.id).where(Customer.id == customer_id).with_for_update()
    )
    remaining = await session.scalar(
        select(func.count())
        .select_from(CustomerLocation)
        .where(
            CustomerLocation.customer_id == customer_id,
            CustomerLocation.deleted_at.is_(None),
        )
        .execution_options(populate_existing=True)
    )
    await session.refresh(location)
    if location.deleted_at is not None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Location not found",
        )
    if (remaining or 0) <= 1:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                "A customer must have at least one location. "
                "Add another location before deleting this one."
            ),
        )
    await ensure_not_referenced(
        session,
        CustomerLocation,
        location.id,
        what="location",
        # A location's own site contacts are part of it, not work done at it, so they
        # travel with the delete below instead of blocking it.
        ignore={"inspection_availability_quotes", "customer_location_contacts"},
        alternative="Move or retire that work before deleting the location.",
    )
    contacts = (
        await session.scalars(
            select(CustomerLocationContact).where(
                CustomerLocationContact.location_id == location.id,
                CustomerLocationContact.deleted_at.is_(None),
            )
        )
    ).all()
    for contact in contacts:
        await soft_delete(
            session,
            contact,
            actor_id=principal.user_id,
            action="customer_location_contact.deleted",
        )
    await soft_delete(
        session,
        location,
        actor_id=principal.user_id,
        action="customer_location.deleted",
    )
    await session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/customers/{customer_id}/contacts",
    response_model=CustomerContactRead,
    status_code=status.HTTP_201_CREATED,
)
async def create_customer_contact(
    customer_id: str,
    payload: CustomerContactCreate,
    session: SessionDep,
    principal: PrincipalDep,
) -> CustomerContactRead:
    _require_customer_write(principal)
    customer = await _get_visible_customer_or_404(session, customer_id, principal)
    contact = CustomerContact(
        customer=customer,
        name=payload.name.strip(),
        email=_clean_optional(payload.email),
        phone=_clean_optional(payload.phone),
        role=_clean_optional(payload.role),
        receives_retest_reminders=payload.receives_retest_reminders,
    )
    session.add(contact)
    await record_create(
        session,
        contact,
        actor_id=principal.user_id,
        action="customer_contact.created",
    )
    await session.commit()
    return _customer_contact_read(contact)


@router.patch(
    "/customers/{customer_id}/contacts/{contact_id}",
    response_model=CustomerContactRead,
)
async def update_customer_contact(
    customer_id: str,
    contact_id: str,
    payload: CustomerContactUpdate,
    session: SessionDep,
    principal: PrincipalDep,
) -> CustomerContactRead:
    _require_customer_write(principal)
    contact = await _get_visible_customer_contact_or_404(
        session,
        customer_id,
        contact_id,
        principal,
    )
    before = contact.to_audit_dict()
    updates = payload.model_dump(exclude_unset=True)
    if "name" in updates and payload.name is not None:
        contact.name = payload.name.strip()
    if "email" in updates:
        contact.email = _clean_optional(payload.email)
    if "phone" in updates:
        contact.phone = _clean_optional(payload.phone)
    if "role" in updates:
        contact.role = _clean_optional(payload.role)
    if (
        "receives_retest_reminders" in updates
        and payload.receives_retest_reminders is not None
    ):
        contact.receives_retest_reminders = payload.receives_retest_reminders

    await record_update(
        session,
        contact,
        actor_id=principal.user_id,
        action="customer_contact.updated",
        before=before,
    )
    await session.commit()
    return _customer_contact_read(contact)


@router.delete(
    "/customers/{customer_id}/contacts/{contact_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
async def delete_customer_contact(
    customer_id: str,
    contact_id: str,
    session: SessionDep,
    principal: PrincipalDep,
) -> Response:
    _require_customer_write(principal)
    require_super_admin(principal)
    contact = await _get_visible_customer_contact_or_404(
        session,
        customer_id,
        contact_id,
        principal,
    )
    await soft_delete(
        session,
        contact,
        actor_id=principal.user_id,
        action="customer_contact.deleted",
    )
    await session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.patch("/customers/{customer_id}", response_model=CustomerRead)
async def update_customer(
    customer_id: str,
    payload: CustomerUpdate,
    session: SessionDep,
    principal: PrincipalDep,
    response: Response,
    if_match: IfMatchHeader = None,
) -> CustomerRead:
    _require_customer_write(principal)
    customer = await _get_visible_customer_or_404(session, customer_id, principal)
    _enforce_if_match(if_match, customer.version)
    before = customer.to_audit_dict()
    updates = payload.model_dump(exclude_unset=True)
    if "code" in updates and payload.code is not None:
        customer.code = payload.code.strip().upper()
    if "name" in updates and payload.name is not None:
        customer.name = payload.name.strip()
    if "notes" in updates:
        customer.notes = _clean_optional(payload.notes)
    if "retest_enabled" in updates and payload.retest_enabled is not None:
        customer.retest_enabled = payload.retest_enabled
    if "default_retest_months" in updates:
        customer.default_retest_months = payload.default_retest_months
    await record_update(
        session,
        customer,
        actor_id=principal.user_id,
        action="customer.updated",
        before=before,
    )
    await session.commit()
    _set_etag(response, customer.version)
    return await _customer_read_for_principal(session, customer, principal)


@router.post("/customers/{customer_id}/archive", response_model=CustomerRead)
async def archive_customer(
    customer_id: str,
    session: SessionDep,
    principal: PrincipalDep,
) -> CustomerRead:
    _require_customer_write(principal)
    require_super_admin(principal, "archive")
    customer = await _get_visible_customer_or_404(session, customer_id, principal)
    if customer.archived_at is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="This customer is already archived.",
        )
    before = customer.to_audit_dict()
    customer.archived_at = utc_now()
    await record_update(
        session,
        customer,
        actor_id=principal.user_id,
        action="customer.archived",
        before=before,
    )
    await session.commit()
    return await _customer_read_for_principal(session, customer, principal)


@router.post("/customers/{customer_id}/restore", response_model=CustomerRead)
async def restore_customer(
    customer_id: str,
    session: SessionDep,
    principal: PrincipalDep,
) -> CustomerRead:
    _require_customer_write(principal)
    require_super_admin(principal, "restore")
    customer = await _get_visible_customer_or_404(session, customer_id, principal)
    if customer.archived_at is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="This customer is not archived.",
        )
    before = customer.to_audit_dict()
    customer.archived_at = None
    await record_update(
        session,
        customer,
        actor_id=principal.user_id,
        action="customer.restored",
        before=before,
    )
    await session.commit()
    return await _customer_read_for_principal(session, customer, principal)


@router.get("/customers/{customer_id}/deletion-check")
async def customer_deletion_check(
    customer_id: str,
    session: SessionDep,
    principal: PrincipalDep,
) -> dict[str, Any]:
    """Mandatory impact preview: what deleting would remove from active HMS."""
    _require_customer_write(principal)
    require_super_admin(principal)
    customer = await _get_visible_customer_or_404(session, customer_id, principal)
    impact = await build_impact(session, customer)
    # Lets the UI explain an unavailable action; the delete route enforces it.
    impact["deletion_enabled"] = await deletion_unavailable_reason() is None
    return impact


@router.post(
    "/customers/{customer_id}/delete-with-history",
    response_model=CustomerDeletionRead,
)
async def delete_customer_with_history_route(
    customer_id: str,
    payload: CustomerDeleteRequest,
    session: SessionDep,
    principal: PrincipalDep,
    response: Response,
    if_match: IfMatchHeader = None,
    idempotency_key: IdempotencyKeyHeader = None,
) -> dict[str, Any]:
    """Remove a customer and its owned records from active HMS, archive first.

    Nothing is removed unless the historical archive was written and verified. Retrying
    with the same ``Idempotency-Key`` returns the original result.
    """
    _require_customer_write(principal)
    require_super_admin(principal)
    # Before anything else: no lookup, archive, storage write or database change.
    unavailable = await deletion_unavailable_reason()
    if unavailable is not None:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=unavailable)
    # No separate visibility lookup: a Super Admin sees every customer, and a retry of
    # a finished deletion must reach the service to be answered from its batch record.
    outcome = await delete_customer_with_history(
        session,
        customer_id=customer_id,
        principal=principal,
        source_storage=get_object_storage(),
        history_storage=get_history_storage(),
        confirm_name=payload.confirm_name,
        expected_fingerprint=payload.impact_fingerprint,
        reason=_clean_optional(payload.reason),
        idempotency_key=idempotency_key,
        check_version=lambda version: _enforce_if_match(if_match, version),
    )
    if outcome.replayed:
        response.headers["Idempotent-Replay"] = "true"
    return batch_summary(outcome.batch, replayed=outcome.replayed)


@router.get("/customers/{customer_id}", response_model=CustomerRead)
async def get_customer(
    customer_id: str,
    session: SessionDep,
    principal: PrincipalDep,
    response: Response,
) -> CustomerRead:
    _require_customer_read(principal)
    customer = await _get_visible_customer_or_404(session, customer_id, principal)
    _set_etag(response, customer.version)
    return await _customer_read_for_principal(session, customer, principal)


@router.post(
    "/products",
    response_model=ProductRead,
    status_code=status.HTTP_201_CREATED,
)
async def create_product(
    payload: ProductCreate,
    session: SessionDep,
    principal: PrincipalDep,
) -> ProductRead:
    _require_reference_admin(principal)
    standard = await _get_standard_or_404(session, payload.standard_id)
    product = Product(
        category=payload.category.strip(),
        sub_category=payload.sub_category.strip() if payload.sub_category else None,
        code=payload.code.strip().upper(),
        name=payload.name.strip(),
        standard=standard,
        enabled=payload.enabled,
    )
    session.add(product)
    await record_create(
        session,
        product,
        actor_id=principal.user_id,
        action="product.created",
    )
    await session.commit()
    return _product_read(product)


@router.post(
    "/assets",
    response_model=AssetRead,
    status_code=status.HTTP_201_CREATED,
)
async def create_asset(
    payload: AssetCreate,
    session: SessionDep,
    principal: PrincipalDep,
) -> AssetRead:
    _require_asset_write(principal)
    customer = await _get_customer_or_404(session, payload.customer_id)
    _require_active_customer(customer)
    product = await _get_product_for_new_work_or_409(session, payload.product_id)
    location = await _get_location_or_400(
        session,
        payload.location_id,
        customer_id=customer.id,
    )
    requested_number = _clean_optional(payload.asset_number)
    if requested_number is None and not payload.generate_asset_number:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Asset Number is required when automatic generation is disabled",
        )
    if requested_number is None:
        asset_number = await _next_asset_number(session)
    else:
        # A typed-in number skips the allocator, so take its lock explicitly: the
        # duplicate check below is only trustworthy while no rival create is in flight.
        await _lock_asset_number_counter(session)
        asset_number = requested_number
    duplicate = await session.scalar(
        select(Asset.id).where(
            Asset.asset_number == asset_number,
        )
    )
    if duplicate is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Asset Number is already in use",
        )
    next_inspection_date = (
        _add_calendar_years(payload.installation_date)
        if payload.installation_date is not None
        else payload.next_inspection_date
        if payload.next_inspection_date is not None
        else payload.next_retest_due_at
    )
    description = (
        payload.description if payload.description is not None else payload.notes
    )
    hose_nominal_bore = await _get_active_lookup_or_400(
        session, NominalBore, payload.hose_nominal_bore_id, "Hose nominal bore"
    )
    asset = Asset(
        hose_nominal_bore=hose_nominal_bore,
        customer=customer,
        location=location,
        product=product,
        asset_number=asset_number,
        asset_name=_clean_optional(payload.asset_name),
        customer_serial_no=_clean_optional(
            payload.serial_number
            if payload.serial_number is not None
            else payload.customer_serial_no
        ),
        purchase_order_number=_clean_optional(payload.purchase_order_number),
        tag=_clean_optional(payload.tag),
        lifecycle_status=payload.lifecycle_status,
        manufacture_date=payload.manufacture_date,
        installation_date=payload.installation_date,
        grave_date=payload.grave_date,
        next_retest_due_at=next_inspection_date,
        condemned_at=payload.condemned_at,
        length_m=payload.length_m,
        notes=_clean_optional(description),
    )
    session.add(asset)
    await _advance_asset_number_counter(session, asset_number)
    await record_create(
        session,
        asset,
        actor_id=principal.user_id,
        action="asset.created",
    )
    await _upsert_asset_end(
        session,
        _with_shared_end_fields(
            payload.a_end,
            material_id=payload.material_id,
            nominal_bore_id=payload.nominal_bore_id,
            use_material=payload.material_id is not None,
            use_nominal_bore=payload.nominal_bore_id is not None,
        ),
        asset=asset,
        end="A",
        actor_id=principal.user_id,
    )
    await _upsert_asset_end(
        session,
        _with_shared_end_fields(
            payload.b_end,
            material_id=payload.material_id,
            nominal_bore_id=payload.nominal_bore_id,
            use_material=payload.material_id is not None,
            use_nominal_bore=payload.nominal_bore_id is not None,
        ),
        asset=asset,
        end="B",
        actor_id=principal.user_id,
    )
    if payload.retest_schedule is not None:
        if next_inspection_date is not None:
            payload.retest_schedule.due_at = next_inspection_date
        schedule = _build_retest_schedule(
            payload.retest_schedule,
            customer=customer,
            asset=asset,
        )
        session.add(schedule)
        await record_create(
            session,
            schedule,
            actor_id=principal.user_id,
            action="retest_schedule.created",
        )
    await session.commit()
    loaded = await _get_visible_asset_or_404(session, asset.id, principal)
    return _asset_read(loaded)


@router.get("/dashboard", response_model=DashboardRead)
async def get_dashboard(
    session: SessionDep,
    principal: PrincipalDep,
    limit: LimitParam = 5,
    offset: OffsetParam = 0,
    start_at: ReportingStartParam = None,
    end_at: ReportingEndParam = None,
) -> DashboardRead:
    """Current operational snapshot.

    The reporting period is still validated, but it selects activity only (see
    ``/reporting/activity``). Overdue work, the review queue and fleet status are
    "right now" figures and must not disappear because of the period.
    """
    _require_asset_read(principal)
    if is_inspector_scoped(principal):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Dashboard is not available to inspectors",
        )
    _reporting_window(start_at, end_at)
    ref = reporting_reference()

    def scope(statement: Select[Any]) -> Select[Any]:
        return _apply_asset_scope(statement, principal)

    counts = await retest_counts(session, scope, ref)
    fleet = await fleet_status(session, scope, ref)
    _, awaiting_review_inspections = await inspection_outcomes(session, scope, None)
    total_assets = await _count(
        session,
        _apply_asset_scope(
            select(Asset.id)
            .join(Customer, Customer.id == Asset.customer_id)
            .where(Asset.deleted_at.is_(None), Customer.deleted_at.is_(None)),
            principal,
        ),
    )
    in_service_assets = await _count(
        session,
        _apply_asset_scope(
            select(Asset.id)
            .join(Customer, Customer.id == Asset.customer_id)
            .where(
                Asset.deleted_at.is_(None),
                Customer.deleted_at.is_(None),
                Asset.lifecycle_status == "IN_SERVICE",
            ),
            principal,
        ),
    )
    total_customers = await _count(
        session,
        _apply_customer_scope(
            select(Customer.id).where(Customer.deleted_at.is_(None)), principal
        ),
    )

    queue = _apply_asset_scope(_retest_schedule_statement(), principal).where(
        *overdue_conditions(ref)
    )
    overdue_items = (
        await session.scalars(
            queue.order_by(RetestSchedule.due_at, Asset.asset_number, RetestSchedule.id)
            .offset(offset)
            .limit(limit)
        )
    ).all()
    due_items = (
        await session.scalars(
            _apply_asset_scope(_retest_schedule_statement(), principal)
            .where(*due_soon_conditions(ref))
            .order_by(RetestSchedule.due_at, Asset.asset_number, RetestSchedule.id)
            .limit(4)
        )
    ).all()
    review_items = (
        await session.scalars(
            _apply_asset_scope(_inspection_statement(), principal)
            .where(Inspection.status == InspectionStatus.SUBMITTED.value)
            .order_by(
                desc(Inspection.submitted_at),
                desc(Inspection.created_at),
                Inspection.id,
            )
            .limit(3)
        )
    ).all()

    return DashboardRead(
        as_of=ref.as_of,
        timezone=ref.timezone,
        total_assets=total_assets,
        total_customers=total_customers,
        in_service_assets=in_service_assets,
        fleet_status=FleetStatusRead(
            on_track=fleet.on_track,
            due_soon=fleet.due_soon,
            overdue=fleet.overdue,
            suspended=fleet.suspended,
            unscheduled=fleet.unscheduled,
            total=fleet.total,
            on_track_percent=fleet.on_track_percent,
        ),
        due_soon_assets=counts.due_soon_assets,
        overdue_assets=counts.overdue_assets,
        overdue_schedules=counts.overdue_schedules,
        overdue_escalated=counts.overdue_escalated,
        escalation_eligible_total=counts.escalation_eligible,
        escalated_today=counts.escalated_today,
        awaiting_review_inspections=awaiting_review_inspections,
        overdue_total=counts.overdue_schedules,
        overdue_limit=limit,
        overdue_offset=offset,
        overdue_retests=[
            DashboardRetestRead(
                asset_id=schedule.asset.id,
                asset_number=schedule.asset.asset_number,
                asset_name=schedule.asset.asset_name,
                customer_name=schedule.asset.customer.name,
                product_name=schedule.asset.product.name,
                due_at=schedule.due_at,
                days_overdue=(ref.today - schedule.due_at).days,
                status="ESCALATED" if schedule.escalated_at else "OVERDUE",
            )
            for schedule in overdue_items
        ],
        due_this_week=[
            DashboardDueRead(
                asset_id=schedule.asset.id,
                asset_number=schedule.asset.asset_number,
                asset_name=schedule.asset.asset_name,
                customer_name=schedule.asset.customer.name,
                due_at=schedule.due_at,
            )
            for schedule in due_items
        ],
        awaiting_review=[
            DashboardReviewRead(
                inspection_id=inspection.id,
                asset_id=inspection.asset.id,
                asset_number=inspection.asset.asset_number,
                asset_name=inspection.asset.asset_name,
                inspection_type=inspection.inspection_type,
                status=inspection.status,
                result=inspection.result,
            )
            for inspection in review_items
        ],
    )


@router.get("/work/me", response_model=MyWorkRead)
async def get_my_work_for_principal(
    session: SessionDep,
    principal: PrincipalDep,
    limit: int = Query(default=50, ge=1, le=100),
) -> MyWorkRead:
    """The authenticated person's actionable work, resolved by existing workflows."""
    _require_asset_read(principal)
    result = await get_my_work(session, principal, limit=limit)
    return MyWorkRead(
        summary=MyWorkSummaryRead(
            total=result.total,
            urgent=result.urgent,
            due_soon=result.due_soon,
            normal=result.normal,
        ),
        items=[
            MyWorkItemRead(
                id=item.id,
                kind=item.kind,
                state=item.state,
                priority=item.priority,
                title=item.title,
                summary=item.summary,
                customer_id=item.customer_id,
                customer_name=item.customer_name,
                asset_id=item.asset_id,
                asset_number=item.asset_number,
                asset_name=item.asset_name,
                inspection_id=item.inspection_id,
                booking_id=item.booking_id,
                certificate_id=item.certificate_id,
                due_at=item.due_at,
                updated_at=item.updated_at,
                next_action=MyWorkActionRead(
                    code=item.next_action.code,
                    label=item.next_action.label,
                    target_type=item.next_action.target_type,
                    target_id=item.next_action.target_id,
                    inspection_id=item.next_action.inspection_id,
                ),
            )
            for item in result.items
        ],
        limit=limit,
        source_limit=result.source_limit,
        source_limited=result.source_limited,
    )


@router.get("/analytics/overview", response_model=AnalyticsOverviewRead)
async def get_analytics_overview(
    session: SessionDep,
    principal: PrincipalDep,
    start_at: ReportingStartParam = None,
    end_at: ReportingEndParam = None,
) -> AnalyticsOverviewRead:
    """Scoped analytics: a current snapshot plus activity for the reporting period.

    Fleet status, certificate coverage, customer risk and the review queue are snapshots
    and use the same definitions as the Dashboard. Only ``inspection_outcomes`` and
    ``certificate_coverage.issued_in_period`` follow the selected period.
    """
    _require_asset_read(principal)
    if is_inspector_scoped(principal):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Analytics is not available to inspectors",
        )
    reporting_window = _reporting_window(start_at, end_at)
    ref = reporting_reference()

    def scope(statement: Select[Any]) -> Select[Any]:
        return _apply_asset_scope(statement, principal)

    counts = await retest_counts(session, scope, ref)
    fleet = await fleet_status(session, scope, ref)
    coverage = await certificate_coverage(session, scope, ref, reporting_window)
    risk_rows = await customer_risk(session, scope, ref)
    outcomes, awaiting_review = await inspection_outcomes(
        session, scope, reporting_window
    )
    total_assets = await _count(
        session,
        _apply_asset_scope(
            select(Asset.id)
            .join(Customer, Customer.id == Asset.customer_id)
            .where(Asset.deleted_at.is_(None), Customer.deleted_at.is_(None)),
            principal,
        ),
    )
    in_service_assets = await _count(
        session,
        _apply_asset_scope(
            select(Asset.id)
            .join(Customer, Customer.id == Asset.customer_id)
            .where(
                Asset.deleted_at.is_(None),
                Customer.deleted_at.is_(None),
                Asset.lifecycle_status == "IN_SERVICE",
            ),
            principal,
        ),
    )
    return AnalyticsOverviewRead(
        generated_at=datetime.now(UTC),
        as_of=ref.as_of,
        timezone=ref.timezone,
        total_assets=total_assets,
        in_service_assets=in_service_assets,
        due_soon_assets=counts.due_soon_assets,
        overdue_assets=counts.overdue_assets,
        awaiting_review_inspections=awaiting_review,
        fleet_status=FleetStatusRead(
            on_track=fleet.on_track,
            due_soon=fleet.due_soon,
            overdue=fleet.overdue,
            suspended=fleet.suspended,
            unscheduled=fleet.unscheduled,
            total=fleet.total,
            on_track_percent=fleet.on_track_percent,
        ),
        fleet_posture=AnalyticsFleetPostureRead(
            clear=fleet.on_track,
            due_soon=fleet.due_soon,
            overdue=fleet.overdue,
        ),
        certificate_coverage=AnalyticsCertificateCoverageRead(
            eligible_assets=coverage.eligible_assets,
            covered_assets=coverage.covered_assets,
            unverified_assets=coverage.unverified_assets,
            expired_assets=coverage.expired_assets,
            missing_assets=coverage.missing_assets,
            expiring_assets=coverage.expiring_assets,
            coverage_percent=coverage.coverage_percent,
            issued=coverage.issued,
            expiring_soon=coverage.expiring_soon,
            expired=coverage.expired,
            issued_in_period=coverage.issued_in_period,
        ),
        customer_risk=[
            AnalyticsCustomerRiskRead(
                customer_id=row.customer_id,
                customer_name=row.customer_name,
                overdue=row.overdue,
                due_soon=row.due_soon,
                risk="HIGH" if row.overdue else "WATCH",
            )
            for row in risk_rows
        ],
        inspection_outcomes=[
            AnalyticsInspectionOutcomeRead(
                inspection_type=row.inspection_type,
                submitted=row.submitted,
                approved=row.approved,
                rejected=row.rejected,
            )
            for row in outcomes
        ],
    )


@router.get("/reporting/activity", response_model=ActivityRead)
async def get_reporting_activity(
    session: SessionDep,
    principal: PrincipalDep,
    start_at: Annotated[datetime, Query()],
    end_at: Annotated[datetime, Query()],
    granularity: Annotated[
        Literal["auto", "hour", "day", "week"], Query()
    ] = "auto",
) -> ActivityRead:
    """Complete, scoped activity counts for ``[start_at, end_at)``.

    Aggregate counts only: no audit records are returned, so the endpoint is open to
    every role that can read the Dashboard, limited to the assets they can see.
    """
    _require_asset_read(principal)
    if is_inspector_scoped(principal):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Activity reporting is not available to inspectors",
        )
    window = _reporting_window(start_at, end_at)
    assert window is not None
    chosen = granularity if granularity != "auto" else choose_granularity(*window)
    try:
        buckets = build_buckets(window[0], window[1], chosen)
    except PeriodError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)
        ) from exc

    def scope(statement: Select[Any]) -> Select[Any]:
        return _apply_asset_scope(statement, principal)

    series = await activity_counts(session, scope, buckets)
    return ActivityRead(
        generated_at=datetime.now(UTC),
        start_at=window[0],
        end_at=window[1],
        timezone=reporting_reference().timezone,
        granularity=chosen,
        buckets=[
            ActivityBucketRead(
                start=bucket.start,
                end=bucket.end,
                **{name: series[name][index] for name in SERIES},
            )
            for index, bucket in enumerate(buckets)
        ],
        totals=ActivityTotalsRead(**{name: sum(series[name]) for name in SERIES}),
    )


@router.get("/retest-schedules", response_model=RetestScheduleListResponse)
async def list_retest_schedules(
    session: SessionDep,
    principal: PrincipalDep,
    status_filter: Annotated[str | None, Query(alias="status")] = None,
    asset_id: str | None = None,
    customer_id: str | None = None,
    product_id: str | None = None,
    due_from: date | None = None,
    due_to: date | None = None,
    search: str | None = None,
    sort: str | None = None,
    limit: LimitParam = 50,
    offset: OffsetParam = 0,
) -> RetestScheduleListResponse:
    _require_asset_read(principal)
    statement = _retest_schedule_statement()
    statement = _apply_asset_scope(statement, principal)
    if status_filter:
        statement = statement.where(RetestSchedule.status == status_filter)
    if asset_id:
        statement = statement.where(RetestSchedule.asset_id == asset_id)
    if customer_id:
        statement = statement.where(RetestSchedule.customer_id == customer_id)
    if product_id:
        statement = statement.where(Asset.product_id == product_id)
    if due_from:
        statement = statement.where(RetestSchedule.due_at >= due_from)
    if due_to:
        statement = statement.where(RetestSchedule.due_at <= due_to)
    if search:
        search_pattern = f"%{search.lower()}%"
        statement = statement.where(
            or_(
                func.lower(Asset.asset_number).like(search_pattern),
                func.lower(Asset.asset_name).like(search_pattern),
                func.lower(Asset.tag).like(search_pattern),
                func.lower(Customer.code).like(search_pattern),
                func.lower(Customer.name).like(search_pattern),
                func.lower(Product.code).like(search_pattern),
                func.lower(Product.name).like(search_pattern),
            )
        )

    total = await _count(session, statement)
    statement = _apply_sort(
        statement,
        RetestSchedule,
        sort,
        frozenset({"due_at", "status", "created_at", "updated_at"}),
        default="due_at",
    )
    schedules = (await session.scalars(statement.offset(offset).limit(limit))).all()
    return RetestScheduleListResponse(
        total=total,
        limit=limit,
        offset=offset,
        items=[_retest_schedule_read(schedule) for schedule in schedules],
    )


@router.post(
    "/retest-schedules/escalate-overdue",
    response_model=RetestEscalationResponse,
)
async def escalate_overdue_retests(
    session: SessionDep,
    principal: PrincipalDep,
) -> RetestEscalationResponse:
    _require_asset_write(principal)
    ref = reporting_reference()
    today = ref.today
    now = utc_now()
    # The same predicate the Dashboard uses for its confirmation count, so the number a
    # user approves is the number this endpoint acts on.
    schedules = (
        await session.scalars(
            _apply_asset_scope(_retest_schedule_statement(), principal)
            .where(*escalation_conditions(ref))
            .order_by(RetestSchedule.id)
            .with_for_update(of=RetestSchedule)
        )
    ).all()
    eligible = len(schedules)
    dispatched = 0
    for schedule in schedules:
        asset = schedule.asset
        event = await emit_event_if_absent(
            session,
            category=NotificationCategory.RETEST_OVERDUE,
            aggregate_type="asset",
            aggregate_id=asset.id,
            payload={
                "customer_id": schedule.customer_id,
                "asset_id": asset.id,
                "asset_number": asset.asset_number,
                "asset_name": asset.asset_name,
                "due_date": schedule.due_at.isoformat(),
                "days_overdue": (today - schedule.due_at).days,
                "escalation_level": 1,
                "link": settings.public_base_url.rstrip("/"),
            },
            dedupe_key=f"RETEST_OVERDUE:manual:{schedule.id}:{today.isoformat()}",
        )
        if event is None:
            continue
        before = schedule.to_audit_dict()
        schedule.escalated_at = now
        await record_update(
            session,
            schedule,
            actor_id=principal.user_id,
            action="retest_schedule.escalated",
            before=before,
        )
        dispatched += 1
    await session.commit()
    return RetestEscalationResponse(dispatched=dispatched, eligible=eligible)


@router.get("/retest-schedules/{schedule_id}", response_model=RetestScheduleRead)
async def get_retest_schedule(
    schedule_id: str,
    session: SessionDep,
    principal: PrincipalDep,
    response: Response,
) -> RetestScheduleRead:
    _require_asset_read(principal)
    schedule = await _get_retest_schedule_or_404(session, schedule_id, principal)
    _set_etag(response, schedule.version)
    return _retest_schedule_read(schedule)


@router.patch("/retest-schedules/{schedule_id}", response_model=RetestScheduleRead)
async def update_retest_schedule(
    schedule_id: str,
    payload: RetestScheduleUpdate,
    session: SessionDep,
    principal: PrincipalDep,
    response: Response,
    if_match: IfMatchHeader = None,
) -> RetestScheduleRead:
    _require_asset_write(principal)
    schedule = await _get_retest_schedule_or_404(session, schedule_id, principal)
    _enforce_if_match(if_match, schedule.version)

    updates = payload.model_dump(exclude_unset=True)
    before = schedule.to_audit_dict()
    asset_before = None
    if "due_at" in updates and payload.due_at is not None:
        schedule.due_at = payload.due_at
        if schedule.asset.next_retest_due_at != payload.due_at:
            asset_before = schedule.asset.to_audit_dict()
            schedule.asset.next_retest_due_at = payload.due_at
    if "status" in updates and payload.status is not None:
        schedule.status = payload.status
    if (
        "reminder_interval_days" in updates
        and payload.reminder_interval_days is not None
    ):
        schedule.reminder_interval_days = payload.reminder_interval_days
    if (
        "escalation_interval_days" in updates
        and payload.escalation_interval_days is not None
    ):
        schedule.escalation_interval_days = payload.escalation_interval_days

    await record_update(
        session,
        schedule,
        actor_id=principal.user_id,
        action="retest_schedule.updated",
        before=before,
    )
    if asset_before is not None:
        await record_update(
            session,
            schedule.asset,
            actor_id=principal.user_id,
            action="asset.retest_due_synced",
            before=asset_before,
        )
    await session.commit()
    _set_etag(response, schedule.version)
    return _retest_schedule_read(schedule)


@router.get("/inspections", response_model=InspectionListResponse)
async def list_inspections(
    session: SessionDep,
    principal: PrincipalDep,
    status_filter: Annotated[str | None, Query(alias="status")] = None,
    inspection_type: str | None = None,
    result: str | None = None,
    asset_id: str | None = None,
    customer_id: str | None = None,
    product_id: str | None = None,
    search: str | None = None,
    sort: str | None = None,
    limit: LimitParam = 50,
    offset: OffsetParam = 0,
) -> InspectionListResponse:
    _require_asset_read(principal)
    statement = _inspection_statement()
    statement = _apply_asset_scope(statement, principal)
    if is_inspector_scoped(principal):
        statement = statement.where(
            Inspection.booking_id.in_(assigned_bookings(principal)),
        )
    if status_filter:
        statement = statement.where(Inspection.status == status_filter)
    if inspection_type:
        statement = statement.where(Inspection.inspection_type == inspection_type)
    if result == "PENDING":
        statement = statement.where(Inspection.result.is_(None))
    elif result:
        statement = statement.where(Inspection.result == result)
    if asset_id:
        statement = statement.where(Inspection.asset_id == asset_id)
    if customer_id:
        statement = statement.where(Asset.customer_id == customer_id)
    if product_id:
        statement = statement.where(Asset.product_id == product_id)
    if search and (query := search.strip().lower()):
        statement = statement.join(Asset.product).where(
            or_(
                func.lower(Asset.asset_number).contains(query, autoescape=True),
                func.lower(Asset.asset_name).contains(query, autoescape=True),
                func.lower(Asset.tag).contains(query, autoescape=True),
                func.lower(Customer.code).contains(query, autoescape=True),
                func.lower(Customer.name).contains(query, autoescape=True),
                func.lower(Product.code).contains(query, autoescape=True),
                func.lower(Product.name).contains(query, autoescape=True),
                func.lower(Inspection.inspection_type).contains(query, autoescape=True),
                func.lower(Inspection.status).contains(query, autoescape=True),
                func.lower(func.coalesce(Inspection.result, "PENDING")).contains(
                    query, autoescape=True
                ),
                func.lower(Inspection.inspector_user_id).contains(
                    query, autoescape=True
                ),
                func.lower(Inspection.reviewer_user_id).contains(
                    query, autoescape=True
                ),
            )
        )

    total = await _count(session, statement)
    statement = _apply_sort(
        statement,
        Inspection,
        sort,
        frozenset(
            {
                "status",
                "inspection_type",
                "submitted_at",
                "approved_at",
                "created_at",
                "updated_at",
            }
        ),
        default="-created_at",
    ).order_by(Inspection.id)
    inspections = (await session.scalars(statement.offset(offset).limit(limit))).all()
    return InspectionListResponse(
        total=total,
        limit=limit,
        offset=offset,
        items=[_inspection_read(inspection) for inspection in inspections],
    )


@router.get("/inspection-bookings", response_model=InspectionBookingListResponse)
async def list_inspection_bookings(
    session: SessionDep,
    principal: PrincipalDep,
    status_filter: Annotated[str | None, Query(alias="status")] = None,
    customer_id: str | None = None,
    has_pending_change: bool = False,
    limit: LimitParam = 50,
    offset: OffsetParam = 0,
) -> InspectionBookingListResponse:
    _require_asset_read(principal)
    statement = _apply_customer_scope(_inspection_booking_statement(), principal)
    if is_inspector_scoped(principal):
        statement = statement.where(
            InspectionBooking.id.in_(assigned_bookings(principal))
        )
    if status_filter:
        statement = statement.where(InspectionBooking.status == status_filter)
    if customer_id:
        statement = statement.where(InspectionBooking.customer_id == customer_id)
    if has_pending_change:
        # The Staff "pending requests" queue: bookings with a reschedule awaiting
        # a decision, wherever in time they fall.
        statement = statement.where(
            select(InspectionAppointmentChangeRequest.id)
            .where(
                InspectionAppointmentChangeRequest.booking_id == InspectionBooking.id,
                InspectionAppointmentChangeRequest.deleted_at.is_(None),
                InspectionAppointmentChangeRequest.status.in_(
                    (
                        InspectionChangeRequestStatus.PENDING_ADMIN_APPROVAL.value,
                        InspectionChangeRequestStatus.PENDING_CUSTOMER_CONFIRMATION.value,
                    )
                ),
            )
            .exists()
        )
    total = await _count(session, statement)
    bookings = (
        await session.scalars(
            statement.order_by(
                InspectionBooking.scheduled_at, InspectionBooking.created_at
            )
            .offset(offset)
            .limit(limit)
        )
    ).all()
    return InspectionBookingListResponse(
        total=total,
        limit=limit,
        offset=offset,
        items=[_inspection_booking_read(booking) for booking in bookings],
    )


# Six whole local weeks (the Month view) can be 42 days plus the hour a daylight-saving
# change adds, so the cap leaves a full day of slack.
MAX_SCHEDULE_RANGE = timedelta(days=43)
# The longest a visit can start before the range and still overlap it.
SCHEDULE_LOOKBACK = timedelta(days=2)


@router.get("/inspection-schedule", response_model=InspectionScheduleResponse)
async def list_inspection_schedule(
    session: SessionDep,
    principal: PrincipalDep,
    start: datetime,
    end: datetime,
    customer_id: str | None = None,
    location_id: str | None = None,
    inspector_user_id: str | None = None,
    status_filter: Annotated[str | None, Query(alias="status")] = None,
    unassigned: bool = False,
    limit: Annotated[int, Query(ge=1, le=1000)] = 500,
) -> InspectionScheduleResponse:
    """Bookings whose visit overlaps ``[start, end)``, for the Staff calendar.

    Read-only, and visible to exactly the same people as ``/inspection-bookings``
    (customers see their own, inspectors their assigned work). The range is mandatory
    and capped so a calendar view can never ask for the whole history. A booking's
    ``scheduled_at``/``scheduled_end_at`` always hold its *current* slot (rescheduling
    rewrites them), so the range is a plain indexed-column comparison; the persisted
    appointment snapshot (local time, zone, offset) rides along untouched.
    """
    _require_asset_read(principal)
    if start.tzinfo is None or end.tzinfo is None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="start and end must include a time zone offset",
        )
    start_utc, end_utc = _as_utc(start), _as_utc(end)
    if end_utc <= start_utc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="end must be after start",
        )
    if end_utc - start_utc > MAX_SCHEDULE_RANGE:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="The schedule range cannot exceed 43 days",
        )
    statement = _apply_customer_scope(_inspection_booking_statement(), principal)
    if is_inspector_scoped(principal):
        statement = statement.where(
            InspectionBooking.id.in_(assigned_bookings(principal))
        )
    statement = statement.where(
        InspectionBooking.scheduled_at < end_utc,
        # Redundant for correctness (no visit lasts two days), but it gives the
        # ``scheduled_at`` index a lower bound, so the scan stays inside the range.
        InspectionBooking.scheduled_at >= start_utc - SCHEDULE_LOOKBACK,
        or_(
            InspectionBooking.scheduled_end_at > start_utc,
            and_(
                InspectionBooking.scheduled_end_at.is_(None),
                InspectionBooking.scheduled_at >= start_utc,
            ),
        ),
    )
    if customer_id:
        statement = statement.where(InspectionBooking.customer_id == customer_id)
    if location_id:
        statement = statement.where(InspectionBooking.location_id == location_id)
    if inspector_user_id:
        statement = statement.where(
            InspectionBooking.inspector_user_id == inspector_user_id
        )
    if unassigned:
        statement = statement.where(InspectionBooking.inspector_user_id.is_(None))
    if status_filter:
        statement = statement.where(InspectionBooking.status == status_filter)
    total = await _count(session, statement)
    bookings = (
        await session.scalars(
            statement.order_by(
                InspectionBooking.scheduled_at, InspectionBooking.id
            ).limit(limit)
        )
    ).all()
    inspector_ids = {
        booking.inspector_user_id for booking in bookings if booking.inspector_user_id
    }
    users = (
        (await session.scalars(select(User).where(User.id.in_(inspector_ids)))).all()
        if inspector_ids
        else []
    )
    return InspectionScheduleResponse(
        start=start_utc,
        end=end_utc,
        total=total,
        limit=limit,
        items=[_inspection_booking_read(booking) for booking in bookings],
        inspectors=sorted(
            (
                ScheduleInspectorRead(id=user.id, display_name=_person_name(user))
                for user in users
            ),
            key=lambda inspector: inspector.display_name.lower(),
        ),
    )


def _person_name(user: User) -> str:
    name = " ".join(part for part in (user.first_name, user.last_name) if part)
    return name or user.email


@router.get(
    "/inspection-availability", response_model=InspectionAvailabilityListResponse
)
async def list_inspection_availability(
    session: SessionDep,
    principal: PrincipalDep,
    customer_id: str,
    location_id: str,
    local_date: date,
    duration_minutes: Annotated[int, Query(ge=30, le=480)] = 60,
) -> InspectionAvailabilityListResponse:
    """Return private, short-lived booking quotes rather than inspector calendars."""
    _require_inspection_booking(principal)
    customer = await _get_visible_customer_or_404(session, customer_id, principal)
    location = await _get_visible_customer_location_or_404(
        session, customer.id, location_id, principal
    )
    duration = timedelta(minutes=duration_minutes)
    quotes: list[InspectionAvailabilityRead] = []
    slots = _location_availability_slots(location, local_date, duration)
    for cursor, slot_end in slots:
        if cursor >= utc_now():
            candidates = await _available_inspector_ids(session, cursor, slot_end)
            if candidates:
                quote = InspectionAvailabilityQuote(
                    customer_id=customer.id,
                    location_id=location_id,
                    starts_at=cursor,
                    ends_at=slot_end,
                    candidate_inspector_ids=candidates,
                    expires_at=utc_now() + timedelta(minutes=15),
                )
                session.add(quote)
                await session.flush()
                quotes.append(
                    InspectionAvailabilityRead(
                        quote_id=quote.id,
                        starts_at=quote.starts_at,
                        ends_at=quote.ends_at,
                        expires_at=quote.expires_at,
                    )
                )
    await session.commit()
    return InspectionAvailabilityListResponse(items=quotes)


@router.post(
    "/inspection-bookings",
    response_model=InspectionBookingRead,
    status_code=status.HTTP_201_CREATED,
)
async def create_inspection_booking(
    payload: InspectionBookingCreate,
    session: SessionDep,
    principal: PrincipalDep,
) -> InspectionBookingRead:
    _require_inspection_booking(principal)
    customer = await _get_visible_customer_or_404(
        session, payload.customer_id, principal
    )
    _require_active_customer(customer)
    location = await _get_visible_customer_location_or_404(
        session, customer.id, payload.location_id, principal
    )
    asset_ids = list(dict.fromkeys(payload.asset_ids))
    if len(asset_ids) != len(payload.asset_ids):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Booking asset ids must be unique",
        )
    assets = (
        await session.scalars(
            _apply_asset_scope(_asset_statement(), principal).where(
                Asset.id.in_(asset_ids),
                Asset.customer_id == customer.id,
                Asset.location_id == location.id,
                Asset.deleted_at.is_(None),
            )
        )
    ).all()
    assets_by_id = {asset.id: asset for asset in assets}
    if len(assets_by_id) != len(asset_ids):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="All booking assets must belong to the selected location",
        )

    quote = await session.get(
        InspectionAvailabilityQuote, payload.availability_quote_id
    )
    if (
        quote is None
        or quote.customer_id != customer.id
        or quote.location_id != location.id
        or quote.consumed_at is not None
        or _as_utc(quote.expires_at) <= utc_now()
    ):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="The selected availability is no longer valid. Choose another time.",
        )
    scheduled_at = _as_utc(quote.starts_at)
    scheduled_end_at = _as_utc(quote.ends_at)
    booking = InspectionBooking(
        customer=customer,
        location=location,
        scheduled_at=scheduled_at,
        scheduled_end_at=scheduled_end_at,
        availability_quote=quote,
        additional_information=_clean_optional(payload.additional_information),
        status=(
            InspectionBookingStatus.PENDING_APPROVAL.value
        ),
        requested_by_user_id=principal.persisted_user_id,
        inspector_user_id=None,
        reviewed_by_user_id=None,
        reviewed_at=None,
    )
    session.add(booking)
    await record_create(
        session,
        booking,
        actor_id=principal.user_id,
        action="inspection_booking.requested",
    )
    for asset_id in asset_ids:
        booking_asset = InspectionBookingAsset(
            booking=booking, asset=assets_by_id[asset_id]
        )
        session.add(booking_asset)
        await record_create(
            session,
            booking_asset,
            actor_id=principal.user_id,
            action="inspection_booking_asset.created",
        )

    quote.consumed_at = utc_now()
    await emit_event(
        session,
        category=NotificationCategory.INSPECTION_BOOKING_REQUESTED,
        aggregate_type="inspection_booking",
        aggregate_id=booking.id,
        payload=_inspection_booking_event_payload(booking, asset_count=len(asset_ids)),
    )
    await session.commit()
    loaded = await _get_visible_inspection_booking_or_404(
        session, booking.id, principal
    )
    return _inspection_booking_read(loaded)


@router.post(
    "/inspection-bookings/{booking_id}/approve",
    response_model=InspectionBookingRead,
)
async def approve_inspection_booking(
    booking_id: str,
    payload: InspectionBookingApproval,
    session: SessionDep,
    principal: PrincipalDep,
) -> InspectionBookingRead:
    _require_inspection_booking(principal)
    if is_customer_scoped(principal):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only Admin can approve inspection bookings",
        )
    booking = await _get_visible_inspection_booking_or_404(
        session, booking_id, principal
    )
    if booking.status != InspectionBookingStatus.PENDING_APPROVAL.value:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Only pending inspection bookings can be approved",
        )
    # Approving confirms an appointment, which is new operational work.
    _require_active_customer(await _get_customer_or_404(session, booking.customer_id))
    inspector = await _get_active_inspector_or_422(session, payload.inspector_user_id)
    await _require_booking_inspector_candidate(booking, inspector.id)
    before = booking.to_audit_dict()
    booking.status = InspectionBookingStatus.APPROVED.value
    booking.inspector_user_id = inspector.id
    booking.reviewed_by_user_id = principal.persisted_user_id
    booking.reviewed_at = utc_now()
    await record_update(
        session,
        booking,
        actor_id=principal.user_id,
        action="inspection_booking.approved",
        before=before,
    )
    await _confirm_booking_appointment(
        session,
        booking,
        inspector=inspector,
        actor_id=principal.user_id,
        user_id=principal.persisted_user_id,
        change_reason="Booking approved",
    )
    await _create_booking_inspections(session, booking, actor_id=principal.user_id)
    await emit_event(
        session,
        category=NotificationCategory.INSPECTION_BOOKING_APPROVED,
        aggregate_type="inspection_booking",
        aggregate_id=booking.id,
        payload=_inspection_booking_event_payload(
            booking, asset_count=len(booking.assets)
        ),
    )
    await session.commit()
    loaded = await _get_visible_inspection_booking_or_404(
        session, booking.id, principal
    )
    return _inspection_booking_read(loaded)


@router.get("/inspection-bookings/{booking_id}/inspector-availability")
async def inspection_booking_inspector_availability(
    booking_id: str,
    session: SessionDep,
    principal: PrincipalDep,
    inspector_user_id: Annotated[str | None, Query()] = None,
) -> dict[str, Any]:
    """Read-only preview of the checks the reassignment itself enforces.

    Says whether a chosen replacement is free for the booking's existing time, and up
    to three other free inspectors. Reassigning repeats every check under a lock, so
    this only informs the choice; a stale answer can never cause a double booking.
    """
    _require_inspection_booking(principal)
    if is_customer_scoped(principal):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Customer users cannot reassign inspectors",
        )
    booking = await _get_visible_inspection_booking_or_404(
        session, booking_id, principal
    )
    appointment = booking.appointment
    if (
        booking.status != InspectionBookingStatus.APPROVED.value
        or appointment is None
        or appointment.status != InspectionAppointmentStatus.CONFIRMED.value
    ):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Only a confirmed inspection booking can be reassigned",
        )
    revision = next(
        item
        for item in appointment.revisions
        if item.revision_number == appointment.current_revision_number
    )
    selected = (
        await _get_active_inspector_or_422(session, inspector_user_id)
        if inspector_user_id
        else None
    )
    if selected is not None and selected.id == revision.inspector_user_id:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Choose a different inspector",
        )
    inspection_statuses = (
        await session.scalars(
            select(Inspection.status).where(
                Inspection.booking_id == booking.id,
                Inspection.deleted_at.is_(None),
            )
        )
    ).all()
    blocked_reason = (
        "Cannot reassign an appointment with submitted or approved inspection history"
        if any(
            value
            not in {InspectionStatus.DRAFT.value, InspectionStatus.IN_PROGRESS.value}
            for value in inspection_statuses
        )
        else None
    )

    def overlapping(resource_type: str) -> Select[tuple[str]]:
        return select(InspectionResourceAllocation.resource_id).where(
            InspectionResourceAllocation.resource_type == resource_type,
            InspectionResourceAllocation.state
            == InspectionAllocationState.CONFIRMED.value,
            InspectionResourceAllocation.starts_at < revision.ends_at,
            InspectionResourceAllocation.ends_at > revision.starts_at,
            InspectionResourceAllocation.deleted_at.is_(None),
            InspectionResourceAllocation.revision_id != revision.id,
        )

    busy_inspectors = set((await session.scalars(overlapping("INSPECTOR"))).all())
    asset_ids = [item.asset_id for item in booking.assets]
    asset_unavailable = bool(asset_ids) and (
        await session.scalar(
            overlapping("ASSET")
            .where(InspectionResourceAllocation.resource_id.in_(asset_ids))
            .limit(1)
        )
        is not None
    )
    reason: str | None = None
    available: bool | None = None
    if selected is not None:
        if asset_unavailable:
            reason = "asset_unavailable"
        elif selected.id in busy_inspectors:
            reason = "inspector_busy"
        available = reason is None and blocked_reason is None
    suggestions: list[str] = []
    if blocked_reason is None and not asset_unavailable:
        excluded = {revision.inspector_user_id, *busy_inspectors}
        if selected is not None:
            excluded.add(selected.id)
        suggestions = list(
            (
                await session.scalars(
                    select(User.id)
                    .where(
                        User.role == "INSPECTOR",
                        User.account_status == AccountStatus.ACTIVE.value,
                        User.deleted_at.is_(None),
                        User.id.not_in(excluded),
                    )
                    .order_by(User.email)
                    .limit(3)
                )
            ).all()
        )
    return {
        "booking_id": booking.id,
        "starts_at": revision.starts_at,
        "ends_at": revision.ends_at,
        "inspector_user_id": selected.id if selected is not None else None,
        "eligible": blocked_reason is None,
        "blocked_reason": blocked_reason,
        "available": available,
        "reason": reason,
        "suggested_inspector_ids": suggestions,
    }


@router.post(
    "/inspection-bookings/{booking_id}/reassign-inspector",
    response_model=InspectionBookingRead,
)
async def reassign_inspection_booking_inspector(
    booking_id: str,
    payload: InspectionBookingInspectorReassignment,
    session: SessionDep,
    principal: PrincipalDep,
) -> InspectionBookingRead:
    _require_inspection_booking(principal)
    if is_customer_scoped(principal):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Customer users cannot reassign inspectors",
        )
    booking = await _get_visible_inspection_booking_or_404(
        session, booking_id, principal, lock=True
    )
    appointment = booking.appointment
    if (
        booking.status != InspectionBookingStatus.APPROVED.value
        or appointment is None
        or appointment.status != InspectionAppointmentStatus.CONFIRMED.value
    ):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Only a confirmed inspection booking can be reassigned",
        )
    current_revision = next(
        item
        for item in appointment.revisions
        if item.revision_number == appointment.current_revision_number
    )
    inspector = await _get_active_inspector_or_422(
        session, payload.inspector_user_id
    )
    if inspector.id == current_revision.inspector_user_id:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Choose a different inspector",
        )
    mutable_inspections = await session.scalars(
        select(Inspection).where(
            Inspection.booking_id == booking.id,
            Inspection.deleted_at.is_(None),
            Inspection.status.in_(
                [InspectionStatus.DRAFT.value, InspectionStatus.IN_PROGRESS.value]
            ),
        )
    )
    all_inspection_statuses = await session.scalars(
        select(Inspection.status).where(
            Inspection.booking_id == booking.id,
            Inspection.deleted_at.is_(None),
        )
    )
    if any(
        status_value
        not in {InspectionStatus.DRAFT.value, InspectionStatus.IN_PROGRESS.value}
        for status_value in all_inspection_statuses
    ):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                "Cannot reassign an appointment with submitted or approved "
                "inspection history"
            ),
        )
    await _assert_booking_resources_available(
        session,
        booking,
        inspector.id,
        current_revision.starts_at,
        current_revision.ends_at,
        exclude_revision_id=current_revision.id,
    )
    for allocation in current_revision.allocations:
        if allocation.state != InspectionAllocationState.CONFIRMED.value:
            continue
        allocation_before = allocation.to_audit_dict()
        allocation.state = InspectionAllocationState.RELEASED.value
        await record_update(
            session,
            allocation,
            actor_id=principal.user_id,
            action="inspection_resource_allocation.released",
            before=allocation_before,
        )
    booking_before = booking.to_audit_dict()
    booking.inspector_user_id = inspector.id
    await record_update(
        session,
        booking,
        actor_id=principal.user_id,
        action="inspection_booking.inspector_reassigned",
        before=booking_before,
    )
    for inspection in mutable_inspections:
        inspection_before = inspection.to_audit_dict()
        inspection.inspector_user_id = inspector.id
        await record_update(
            session,
            inspection,
            actor_id=principal.user_id,
            action="inspection.inspector_reassigned",
            before=inspection_before,
        )
    appointment_before = appointment.to_audit_dict()
    appointment.current_revision_number += 1
    await record_update(
        session,
        appointment,
        actor_id=principal.user_id,
        action="inspection_appointment.inspector_reassigned",
        before=appointment_before,
    )
    revision = InspectionAppointmentRevision(
        appointment=appointment,
        revision_number=appointment.current_revision_number,
        starts_at=current_revision.starts_at,
        ends_at=current_revision.ends_at,
        local_start_snapshot=current_revision.local_start_snapshot,
        local_end_snapshot=current_revision.local_end_snapshot,
        timezone_id=current_revision.timezone_id,
        utc_offset_start=current_revision.utc_offset_start,
        utc_offset_end=current_revision.utc_offset_end,
        tzdata_version=current_revision.tzdata_version,
        inspector_user_id=inspector.id,
        change_reason="Inspector reassigned",
        created_by_user_id=principal.persisted_user_id,
    )
    session.add(revision)
    await record_create(
        session,
        revision,
        actor_id=principal.user_id,
        action="inspection_appointment_revision.inspector_reassigned",
    )
    await _create_revision_allocations(
        session,
        revision,
        booking=booking,
        inspector_id=inspector.id,
        actor_id=principal.user_id,
    )
    await session.commit()
    loaded = await _get_visible_inspection_booking_or_404(
        session, booking.id, principal
    )
    return _inspection_booking_read(loaded)


@router.post(
    "/inspection-bookings/{booking_id}/reject",
    response_model=InspectionBookingRead,
)
async def reject_inspection_booking(
    booking_id: str,
    payload: InspectionBookingRejectRequest,
    session: SessionDep,
    principal: PrincipalDep,
) -> InspectionBookingRead:
    _require_inspection_booking(principal)
    if is_customer_scoped(principal):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only Admin can reject inspection bookings",
        )
    booking = await _get_visible_inspection_booking_or_404(
        session, booking_id, principal
    )
    if booking.status != InspectionBookingStatus.PENDING_APPROVAL.value:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Only pending inspection bookings can be rejected",
        )
    before = booking.to_audit_dict()
    booking.status = InspectionBookingStatus.REJECTED.value
    booking.reviewed_by_user_id = principal.persisted_user_id
    booking.reviewed_at = utc_now()
    booking.rejection_reason = _clean_optional(payload.reason)
    await record_update(
        session,
        booking,
        actor_id=principal.user_id,
        action="inspection_booking.rejected",
        before=before,
    )
    await emit_event(
        session,
        category=NotificationCategory.INSPECTION_BOOKING_REJECTED,
        aggregate_type="inspection_booking",
        aggregate_id=booking.id,
        payload=_inspection_booking_event_payload(
            booking,
            asset_count=len(booking.assets),
            reason=booking.rejection_reason or "No reason provided.",
        ),
    )
    await session.commit()
    loaded = await _get_visible_inspection_booking_or_404(
        session, booking.id, principal
    )
    return _inspection_booking_read(loaded)


@router.post(
    "/inspection-bookings/{booking_id}/cancel",
    response_model=InspectionBookingRead,
)
async def cancel_inspection_booking(
    booking_id: str,
    payload: InspectionBookingCancelRequest,
    session: SessionDep,
    principal: PrincipalDep,
) -> InspectionBookingRead:
    _require_inspection_booking(principal)
    booking = await _get_visible_inspection_booking_or_404(
        session, booking_id, principal, lock=True
    )
    if booking.status not in {
        InspectionBookingStatus.PENDING_APPROVAL.value,
        InspectionBookingStatus.APPROVED.value,
    }:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Only pending or approved inspection bookings can be cancelled",
        )
    if (
        booking.appointment is not None
        and booking.appointment.status != InspectionAppointmentStatus.CONFIRMED.value
    ):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Only confirmed inspection appointments can be cancelled",
        )
    before = booking.to_audit_dict()
    booking.status = InspectionBookingStatus.CANCELLED.value
    await record_update(
        session,
        booking,
        actor_id=principal.user_id,
        action="inspection_booking.cancelled",
        before=before,
    )
    await _cancel_pending_booking_change_requests(
        session,
        booking,
        actor_id=principal.user_id,
        user_id=principal.persisted_user_id,
    )
    if booking.appointment is not None:
        await _cancel_appointment(
            session,
            booking.appointment,
            actor_id=principal.user_id,
            user_id=principal.persisted_user_id,
            reason=_clean_optional(payload.reason) or "Cancelled",
        )
    await emit_event(
        session,
        category=NotificationCategory.INSPECTION_BOOKING_CANCELLED,
        aggregate_type="inspection_booking",
        aggregate_id=booking.id,
        payload=_inspection_booking_event_payload(
            booking,
            asset_count=len(booking.assets),
            reason=_clean_optional(payload.reason) or "Cancelled",
        ),
    )
    await session.commit()
    loaded = await _get_visible_inspection_booking_or_404(
        session, booking.id, principal
    )
    return _inspection_booking_read(loaded)


@router.get("/inspection-bookings/{booking_id}", response_model=InspectionBookingRead)
async def get_inspection_booking(
    booking_id: str,
    session: SessionDep,
    principal: PrincipalDep,
) -> InspectionBookingRead:
    _require_asset_read(principal)
    booking = await _get_visible_inspection_booking_or_404(
        session, booking_id, principal
    )
    return _inspection_booking_read(booking)


@router.post(
    "/inspection-bookings/{booking_id}/change-requests",
    response_model=InspectionAppointmentChangeRequestRead,
    status_code=status.HTTP_201_CREATED,
)
async def create_inspection_booking_change_request(
    booking_id: str,
    payload: InspectionAppointmentChangeRequestCreate,
    session: SessionDep,
    principal: PrincipalDep,
) -> InspectionAppointmentChangeRequestRead:
    _require_inspection_booking(principal)
    booking = await _get_visible_inspection_booking_or_404(
        session, booking_id, principal, lock=True
    )
    if (
        booking.status != InspectionBookingStatus.APPROVED.value
        or booking.appointment is None
        or booking.appointment.status != InspectionAppointmentStatus.CONFIRMED.value
    ):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Only a confirmed inspection booking can be rescheduled",
        )
    # Serialise creation and decisions on the booking, including the no-row-yet case.
    # The eager-loaded requests reflect the latest state after the lock is acquired.
    if any(
        change.deleted_at is None
        and change.status in {
            InspectionChangeRequestStatus.PENDING_ADMIN_APPROVAL.value,
            InspectionChangeRequestStatus.PENDING_CUSTOMER_CONFIRMATION.value,
        }
        for change in booking.change_requests
    ):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="A reschedule request is already pending for this booking",
        )
    quote = await _get_valid_availability_quote(
        session, booking, payload.availability_quote_id
    )
    customer_request = is_customer_scoped(principal)
    if customer_request and (
        payload.inspector_user_id is not None or payload.emergency
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=(
                "Customers can request a time but cannot assign or force a reschedule"
            ),
        )
    proposed_inspector: User | None = None
    if payload.inspector_user_id:
        proposed_inspector = await _get_active_inspector_or_422(
            session, payload.inspector_user_id
        )
        if proposed_inspector.id not in quote.candidate_inspector_ids:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="The inspector is no longer available for the selected time",
            )
    if not customer_request and proposed_inspector is None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Admin reschedule proposals require an active inspector",
        )
    change = InspectionAppointmentChangeRequest(
        booking=booking,
        appointment=booking.appointment,
        availability_quote=quote,
        availability_quote_id=quote.id,
        requested_by_user_id=principal.persisted_user_id,
        proposed_inspector_user_id=(
            proposed_inspector.id if proposed_inspector is not None else None
        ),
        status=(
            InspectionChangeRequestStatus.PENDING_ADMIN_APPROVAL.value
            if customer_request
            else InspectionChangeRequestStatus.PENDING_CUSTOMER_CONFIRMATION.value
        ),
        reason=_clean_optional(payload.reason),
        emergency=payload.emergency,
    )
    session.add(change)
    await record_create(
        session,
        change,
        actor_id=principal.user_id,
        action="inspection_booking_change.requested",
    )
    if payload.emergency:
        await _apply_appointment_change(
            session,
            booking,
            change,
            inspector=proposed_inspector,
            actor_id=principal.user_id,
            user_id=principal.persisted_user_id,
        )
    else:
        await emit_event(
            session,
            category=(
                NotificationCategory.INSPECTION_BOOKING_RESCHEDULE_REQUESTED
                if customer_request
                else NotificationCategory.INSPECTION_BOOKING_RESCHEDULE_PROPOSED
            ),
            aggregate_type="inspection_booking",
            aggregate_id=booking.id,
            payload=_inspection_booking_event_payload(
                booking,
                asset_count=len(booking.assets),
                reason=change.reason,
            ),
        )
    await session.commit()
    return _inspection_booking_change_request_read(change)


@router.post(
    "/inspection-booking-change-requests/{change_id}/approve",
    response_model=InspectionAppointmentChangeRequestRead,
)
async def approve_inspection_booking_change_request(
    change_id: str,
    payload: InspectionAppointmentChangeRequestApproval,
    session: SessionDep,
    principal: PrincipalDep,
) -> InspectionAppointmentChangeRequestRead:
    _require_inspection_booking(principal)
    if is_customer_scoped(principal):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only Admin can approve customer reschedule requests",
        )
    booking, change = await _get_visible_change_request_or_404(
        session, change_id, principal
    )
    if change.status != InspectionChangeRequestStatus.PENDING_ADMIN_APPROVAL.value:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Only customer reschedule requests can be approved",
        )
    inspector = await _get_active_inspector_or_422(session, payload.inspector_user_id)
    await _apply_appointment_change(
        session,
        booking,
        change,
        inspector=inspector,
        actor_id=principal.user_id,
        user_id=principal.persisted_user_id,
    )
    await session.commit()
    return _inspection_booking_change_request_read(change)


@router.post(
    "/inspection-booking-change-requests/{change_id}/confirm",
    response_model=InspectionAppointmentChangeRequestRead,
)
async def confirm_inspection_booking_change_request(
    change_id: str,
    session: SessionDep,
    principal: PrincipalDep,
) -> InspectionAppointmentChangeRequestRead:
    _require_inspection_booking(principal)
    if not is_customer_scoped(principal):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only the customer can confirm an Admin reschedule proposal",
        )
    booking, change = await _get_visible_change_request_or_404(
        session, change_id, principal
    )
    if (
        change.status
        != InspectionChangeRequestStatus.PENDING_CUSTOMER_CONFIRMATION.value
    ):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="This reschedule proposal cannot be confirmed",
        )
    if change.proposed_inspector_user_id is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="The reschedule proposal does not have an assigned inspector",
        )
    inspector = await _get_active_inspector_or_422(
        session, change.proposed_inspector_user_id
    )
    await _apply_appointment_change(
        session,
        booking,
        change,
        inspector=inspector,
        actor_id=principal.user_id,
        user_id=principal.persisted_user_id,
    )
    await session.commit()
    return _inspection_booking_change_request_read(change)


@router.post(
    "/inspection-booking-change-requests/{change_id}/withdraw",
    response_model=InspectionAppointmentChangeRequestRead,
)
async def withdraw_inspection_booking_change_request(
    change_id: str,
    session: SessionDep,
    principal: PrincipalDep,
) -> InspectionAppointmentChangeRequestRead:
    _require_inspection_booking(principal)
    _, change = await _get_visible_change_request_or_404(session, change_id, principal)
    if change.status not in {
        InspectionChangeRequestStatus.PENDING_ADMIN_APPROVAL.value,
        InspectionChangeRequestStatus.PENDING_CUSTOMER_CONFIRMATION.value,
    }:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Only a pending reschedule request can be withdrawn",
        )
    if (
        is_customer_scoped(principal)
        and change.status == InspectionChangeRequestStatus.PENDING_ADMIN_APPROVAL.value
        and change.requested_by_user_id != principal.persisted_user_id
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only the requester or an Admin can withdraw this request",
        )
    before = change.to_audit_dict()
    change.status = InspectionChangeRequestStatus.CANCELLED.value
    change.reviewed_by_user_id = principal.persisted_user_id
    change.reviewed_at = utc_now()
    await record_update(
        session,
        change,
        actor_id=principal.user_id,
        action="inspection_booking_change.withdrawn",
        before=before,
    )
    await session.commit()
    return _inspection_booking_change_request_read(change)


@router.get("/inspections/{inspection_id}", response_model=InspectionRead)
async def get_inspection(
    inspection_id: str,
    session: SessionDep,
    principal: PrincipalDep,
) -> InspectionRead:
    _require_asset_read(principal)
    inspection = await _get_inspection_or_404(session, inspection_id, principal)
    return _inspection_read(inspection)


@router.post(
    "/assets/{asset_id}/inspections",
    response_model=InspectionRead,
    status_code=status.HTTP_201_CREATED,
)
async def create_inspection(
    asset_id: str,
    payload: InspectionCreate,
    session: SessionDep,
    principal: PrincipalDep,
) -> InspectionRead:
    _require_inspection_write(principal)
    await lock_assigned_bookings(session, principal)
    asset = await _get_visible_asset_or_404(session, asset_id, principal)
    _require_active_customer(asset.customer)
    booking_id = None
    if is_inspector_scoped(principal):
        booking_ids = (await session.scalars(
            select(InspectionBookingAsset.booking_id).where(
                InspectionBookingAsset.asset_id == asset_id,
                InspectionBookingAsset.booking_id.in_(assigned_bookings(principal)),
                InspectionBookingAsset.deleted_at.is_(None),
            ).limit(2)
        )).all()
        if len(booking_ids) != 1:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="A single active assignment is required",
            )
        booking_id = booking_ids[0]
        existing_assigned_inspection = await session.scalar(
            select(Inspection.id).where(
                Inspection.booking_id == booking_id,
                Inspection.asset_id == asset_id,
                Inspection.deleted_at.is_(None),
            ).limit(1)
        )
        if existing_assigned_inspection is not None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="The assignment already has an inspection",
            )
    inspection = Inspection(
        asset=asset,
        booking_id=booking_id,
        inspection_type=payload.inspection_type,
        status=InspectionStatus.DRAFT.value,
        result=_clean_optional(payload.result),
        inspector_user_id=principal.persisted_user_id,
    )
    session.add(inspection)
    await record_create(
        session,
        inspection,
        actor_id=principal.user_id,
        action="inspection.created",
    )

    if payload.pressure_test is not None:
        pressure_test = PressureTestResult(
            inspection=inspection,
            applied_pressure_kpa=payload.pressure_test.applied_pressure_kpa,
            hold_time_seconds=payload.pressure_test.hold_time_seconds,
            passed=payload.pressure_test.passed,
            measurements=payload.pressure_test.measurements,
        )
        session.add(pressure_test)
        await record_create(
            session,
            pressure_test,
            actor_id=principal.user_id,
            action="pressure_test_result.created",
        )

    await session.commit()
    # A just-created Inspection has no relationships loaded (``pressure_test`` is
    # unset when none was supplied), and the session does not expire on commit, so
    # serialising it directly lazy-loads outside an async greenlet. Reload it with
    # the eager-loading query, as ``update_inspection`` does.
    loaded = await _get_inspection_or_404(session, inspection.id, principal)
    return _inspection_read(loaded)


@router.patch("/inspections/{inspection_id}", response_model=InspectionRead)
async def update_inspection(
    inspection_id: str,
    payload: InspectionUpdate,
    session: SessionDep,
    principal: PrincipalDep,
) -> InspectionRead:
    _require_inspection_write(principal)
    await lock_assigned_bookings(session, principal)
    inspection = await _get_inspection_or_404(
        session, inspection_id, principal, lock=True
    )
    await _require_active_inspection_booking(session, inspection)
    if not is_editable(inspection):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Only inspections in progress can be edited",
        )

    updates = payload.model_dump(exclude_unset=True)
    if "result" in updates:
        before = inspection.to_audit_dict()
        inspection.result = _clean_optional(payload.result)
        await record_update(
            session,
            inspection,
            actor_id=principal.user_id,
            action="inspection.updated",
            before=before,
        )
    if payload.pressure_test is not None:
        await _upsert_pressure_test(
            session,
            payload.pressure_test,
            inspection=inspection,
            actor_id=principal.user_id,
        )

    await session.commit()
    loaded = await _get_inspection_or_404(session, inspection.id, principal)
    return _inspection_read(loaded)


def _conflict(error: InvalidTransitionError) -> HTTPException:
    return HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(error))


@router.post("/inspections/{inspection_id}/start", response_model=InspectionRead)
async def start_inspection(
    inspection_id: str,
    session: SessionDep,
    principal: PrincipalDep,
) -> InspectionRead:
    _require_inspection_write(principal)
    await lock_assigned_bookings(session, principal)
    inspection = await _get_inspection_or_404(
        session, inspection_id, principal, lock=True
    )
    await _require_active_inspection_booking(session, inspection)
    try:
        await start(session, inspection, actor_id=principal.user_id)
    except InvalidTransitionError as error:
        raise _conflict(error) from error
    await session.commit()
    return _inspection_read(inspection)


@router.post("/inspections/{inspection_id}/rework", response_model=InspectionRead)
async def begin_inspection_rework(
    inspection_id: str,
    session: SessionDep,
    principal: PrincipalDep,
) -> InspectionRead:
    _require_inspection_write(principal)
    await lock_assigned_bookings(session, principal)
    inspection = await _get_inspection_or_404(
        session, inspection_id, principal, lock=True
    )
    await _require_active_inspection_booking(session, inspection)
    try:
        await begin_rework(session, inspection, actor_id=principal.user_id)
    except InvalidTransitionError as error:
        raise _conflict(error) from error
    await session.commit()
    return _inspection_read(inspection)


@router.post("/inspections/{inspection_id}/submit", response_model=InspectionRead)
async def submit_inspection(
    inspection_id: str,
    session: SessionDep,
    principal: PrincipalDep,
) -> InspectionRead:
    _require_inspection_write(principal)
    await lock_assigned_bookings(session, principal)
    inspection = await _get_inspection_or_404(
        session, inspection_id, principal, lock=True
    )
    await _require_active_inspection_booking(session, inspection)
    try:
        require_transition(inspection, "submit")
    except InvalidTransitionError as error:
        raise _conflict(error) from error

    gaps = submission_gaps(inspection)
    if gaps:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Inspection is incomplete: " + ", ".join(gaps),
        )
    await mark_submitted(session, inspection, actor_id=principal.user_id)
    await session.commit()
    return _inspection_read(inspection)


@router.post("/inspections/{inspection_id}/approve", response_model=InspectionRead)
async def approve_inspection(
    inspection_id: str,
    session: SessionDep,
    principal: PrincipalDep,
) -> InspectionRead:
    _require_inspection_review(principal)
    inspection = await _get_inspection_or_404(
        session, inspection_id, principal, lock=True
    )
    await _require_active_inspection_booking(session, inspection)
    try:
        await mark_approved(
            session,
            inspection,
            actor_id=principal.user_id,
            reviewer_user_id=principal.persisted_user_id,
        )
    except InvalidTransitionError as error:
        raise _conflict(error) from error
    payload = _inspection_event_payload(inspection)
    await emit_event(
        session,
        category=NotificationCategory.INSPECTION_APPROVED,
        aggregate_type="inspection",
        aggregate_id=inspection.id,
        payload=payload,
    )
    # A failed hose is a safety event to the customer/owner/reviewer.
    if is_failed(inspection):
        await emit_event(
            session,
            category=NotificationCategory.INSPECTION_FAILED,
            aggregate_type="inspection",
            aggregate_id=inspection.id,
            payload={**payload, "reviewer_user_id": principal.user_id},
        )
    if inspection.booking_id:
        await _complete_booking_appointment_if_ready(
            session, inspection.booking_id, actor_id=principal.user_id
        )
    await session.commit()
    return _inspection_read(inspection)


@router.post("/inspections/{inspection_id}/reject", response_model=InspectionRead)
async def reject_inspection(
    inspection_id: str,
    payload: InspectionRejectRequest,
    session: SessionDep,
    principal: PrincipalDep,
) -> InspectionRead:
    _require_inspection_review(principal)
    inspection = await _get_inspection_or_404(
        session, inspection_id, principal, lock=True
    )
    await _require_active_inspection_booking(session, inspection)
    try:
        await mark_rejected(
            session,
            inspection,
            actor_id=principal.user_id,
            reviewer_user_id=principal.persisted_user_id,
            reason=payload.reason,
        )
    except InvalidTransitionError as error:
        raise _conflict(error) from error
    event_payload = _inspection_event_payload(inspection)
    event_payload["reason"] = payload.reason
    await emit_event(
        session,
        category=NotificationCategory.INSPECTION_REJECTED,
        aggregate_type="inspection",
        aggregate_id=inspection.id,
        payload=event_payload,
    )
    await session.commit()
    return _inspection_read(inspection)


def _inspection_event_payload(inspection: Inspection) -> dict[str, object]:
    asset = inspection.asset
    return {
        "inspection_id": inspection.id,
        "asset_id": asset.id if asset else None,
        "asset_number": asset.asset_number if asset else None,
        "asset_name": asset.asset_name if asset else None,
        "customer_id": asset.customer_id if asset else None,
        "inspector_user_id": inspection.inspector_user_id,
        "reviewer_user_id": inspection.reviewer_user_id,
        "link": settings.public_base_url.rstrip("/"),
    }


def _inspection_booking_event_payload(
    booking: InspectionBooking,
    *,
    asset_count: int,
    reason: str | None = None,
) -> dict[str, object]:
    return {
        "booking_id": booking.id,
        "customer_id": booking.customer_id,
        "customer_name": booking.customer.name,
        "location_name": booking.location.name,
        "scheduled_at": booking.scheduled_at.isoformat(),
        "asset_count": asset_count,
        "requested_by_user_id": booking.requested_by_user_id,
        "inspector_user_id": booking.inspector_user_id,
        "reason": reason or "",
        "link": settings.public_base_url.rstrip("/"),
    }


@router.post(
    "/inspections/{inspection_id}/certificate",
    response_model=CertificateRead,
    status_code=status.HTTP_201_CREATED,
)
async def issue_certificate(
    inspection_id: str,
    payload: CertificateCreate,
    session: SessionDep,
    principal: PrincipalDep,
) -> CertificateRead:
    _require_certificate_issue(principal)
    inspection = await _get_inspection_or_404(session, inspection_id, principal)
    await _require_active_inspection_booking(session, inspection)
    if inspection.certificate is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Certificate already issued for inspection",
        )
    if inspection.status != InspectionStatus.APPROVED.value:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="certificate can only be issued from an approved inspection",
        )

    if payload.pdf_object_key:
        # Importing a pre-rendered certificate is stronger than signing a new one.
        _require_certificate_approve(principal)
        # Legacy path: caller brings a pre-rendered artifact + hash (imports).
        issued_at = datetime.now(UTC).replace(microsecond=0)
        number = (payload.number or "").strip() or generate_certificate_number(
            inspection, issued_at
        )
        public_token = (payload.public_token or "").strip() or generate_public_token()
        verification_hash = (payload.verification_hash or "").strip()
        if not verification_hash:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="verification_hash is required when pdf_object_key is supplied",
            )
        try:
            certificate = Certificate.issue_from_inspection(
                inspection,
                number=number,
                pdf_object_key=payload.pdf_object_key.strip(),
                verification_hash=verification_hash,
                public_token=public_token,
                issued_by_user_id=principal.persisted_user_id,
                valid_until=payload.valid_until,
            )
        except CertificateIssueError as exc:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=str(exc),
            ) from exc
        certificate.issued_at = issued_at
        session.add(certificate)
        await record_create(
            session,
            certificate,
            actor_id=principal.user_id,
            action="certificate.issued",
        )
    else:
        # Standard path: render + sign via the certificate engine, then store.
        try:
            certificate = await generate_and_store_certificate(
                session,
                inspection,
                actor_id=principal.user_id,
                issued_by_user_id=principal.persisted_user_id,
                valid_until=payload.valid_until,
                number=payload.number,
                public_token=payload.public_token,
                engine=get_certificate_engine(),
            )
        except CertificateEngineError as exc:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail=f"Certificate engine unavailable: {exc}",
            ) from exc
        except CertificateSignatureError as exc:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail=f"Certificate signing could not be verified: {exc}",
            ) from exc
        except CertificateStorageError as exc:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail=f"Certificate storage could not be verified: {exc}",
            ) from exc
        except (
            CertificateAlreadyIssuedError,
            CertificateConflictError,
            InspectionNotApprovedError,
            AssetNotCertifiableError,
            CertificateIssueError,
        ) as exc:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=str(exc),
            ) from exc

    await session.commit()
    return _certificate_read(certificate)


@router.get("/certificates", response_model=CertificateListResponse)
async def list_certificates(
    session: SessionDep,
    principal: PrincipalDep,
    status_filter: Annotated[str | None, Query(alias="status")] = None,
    asset_id: str | None = None,
    customer_id: str | None = None,
    product_id: str | None = None,
    inspection_id: str | None = None,
    valid_from: date | None = None,
    valid_to: date | None = None,
    search: str | None = None,
    sort: str | None = None,
    limit: LimitParam = 50,
    offset: OffsetParam = 0,
) -> CertificateListResponse:
    _require_asset_read(principal)
    statement = _certificate_statement()
    statement = _apply_asset_scope(statement, principal)
    if is_inspector_scoped(principal):
        statement = statement.where(
            Inspection.booking_id.in_(assigned_bookings(principal)),
        )
    if status_filter:
        statement = statement.where(Certificate.status == status_filter)
    if asset_id:
        statement = statement.where(Certificate.asset_id == asset_id)
    if customer_id:
        statement = statement.where(Asset.customer_id == customer_id)
    if product_id:
        statement = statement.where(Asset.product_id == product_id)
    if inspection_id:
        statement = statement.where(Certificate.inspection_id == inspection_id)
    if valid_from:
        statement = statement.where(Certificate.valid_until >= valid_from)
    if valid_to:
        statement = statement.where(Certificate.valid_until <= valid_to)
    if search:
        search_pattern = f"%{search.lower()}%"
        statement = statement.where(
            or_(
                func.lower(Certificate.number).like(search_pattern),
                func.lower(Certificate.pdf_object_key).like(search_pattern),
                func.lower(Certificate.verification_hash).like(search_pattern),
                func.lower(Certificate.public_token).like(search_pattern),
                func.lower(Certificate.issued_by_user_id).like(search_pattern),
                func.lower(Asset.asset_number).like(search_pattern),
                func.lower(Asset.asset_name).like(search_pattern),
                func.lower(Asset.tag).like(search_pattern),
                func.lower(Customer.code).like(search_pattern),
                func.lower(Customer.name).like(search_pattern),
            )
        )

    total = await _count(session, statement)
    statement = _apply_sort(
        statement,
        Certificate,
        sort,
        frozenset(
            {
                "number",
                "status",
                "issued_at",
                "valid_until",
                "created_at",
                "updated_at",
            }
        ),
        default="-issued_at",
    )
    certificates = (await session.scalars(statement.offset(offset).limit(limit))).all()
    return CertificateListResponse(
        total=total,
        limit=limit,
        offset=offset,
        items=[_certificate_read(certificate) for certificate in certificates],
    )


@router.get("/certificates/{certificate_id}", response_model=CertificateRead)
async def get_certificate(
    certificate_id: str,
    session: SessionDep,
    principal: PrincipalDep,
) -> CertificateRead:
    _require_asset_read(principal)
    certificate = await _get_certificate_or_404(session, certificate_id, principal)
    return _certificate_read(certificate)


@router.post("/certificates/{certificate_id}/revoke", response_model=CertificateRead)
async def revoke_certificate(
    certificate_id: str,
    session: SessionDep,
    principal: PrincipalDep,
) -> CertificateRead:
    _require_certificate_approve(principal)
    certificate = await _get_certificate_or_404(session, certificate_id, principal)
    await _transition_certificate_status(
        session,
        certificate,
        actor_id=principal.user_id,
        action="certificate.revoked",
        next_status=CertificateStatus.REVOKED.value,
    )
    await emit_event(
        session,
        category=NotificationCategory.CERTIFICATE_REVOKED,
        aggregate_type="certificate",
        aggregate_id=certificate.id,
        payload={
            "customer_id": certificate.asset.customer_id,
            "asset_id": certificate.asset_id,
            "asset_number": certificate.asset.asset_number,
            "asset_name": certificate.asset.asset_name,
            "certificate_number": certificate.number,
            "link": settings.public_base_url.rstrip("/"),
        },
    )
    await session.commit()
    return _certificate_read(certificate)


@router.post("/certificates/{certificate_id}/supersede", response_model=CertificateRead)
async def supersede_certificate(
    certificate_id: str,
    session: SessionDep,
    principal: PrincipalDep,
) -> CertificateRead:
    _require_certificate_approve(principal)
    certificate = await _get_certificate_or_404(session, certificate_id, principal)
    await _transition_certificate_status(
        session,
        certificate,
        actor_id=principal.user_id,
        action="certificate.superseded",
        next_status=CertificateStatus.SUPERSEDED.value,
    )
    await session.commit()
    return _certificate_read(certificate)


@router.get("/products", response_model=ProductListResponse)
async def list_products(
    session: SessionDep,
    principal: PrincipalDep,
    category: str | None = None,
    standard_code: str | None = None,
    enabled: bool | None = True,
    search: str | None = None,
    sort: str | None = None,
    limit: LimitParam = 50,
    offset: OffsetParam = 0,
) -> ProductListResponse:
    _require_asset_read(principal)
    statement = (
        select(Product)
        .options(selectinload(Product.standard))
        .where(Product.deleted_at.is_(None))
    )
    if enabled is not None:
        statement = statement.where(Product.enabled.is_(enabled))
    if category:
        statement = statement.where(func.lower(Product.category) == category.lower())
    if standard_code:
        statement = statement.where(
            Product.standard.has(func.lower(Standard.code) == standard_code.lower())
        )
    if search:
        search_pattern = f"%{search.lower()}%"
        statement = statement.where(
            or_(
                func.lower(Product.code).like(search_pattern),
                func.lower(Product.name).like(search_pattern),
            )
        )

    total = await _count(session, statement)
    statement = _apply_sort(
        statement,
        Product,
        sort,
        frozenset({"code", "name", "category", "created_at", "updated_at"}),
        default="code",
    )
    products = (await session.scalars(statement.offset(offset).limit(limit))).all()
    return ProductListResponse(
        total=total,
        limit=limit,
        offset=offset,
        items=[_product_read(product) for product in products],
    )


@router.patch("/products/{product_id}", response_model=ProductRead)
async def update_product(
    product_id: str,
    payload: ProductUpdate,
    session: SessionDep,
    principal: PrincipalDep,
    response: Response,
    if_match: IfMatchHeader = None,
) -> ProductRead:
    _require_reference_admin(principal)
    product = await session.get(Product, product_id)
    if product is None or product.deleted_at is not None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Product not found",
        )
    _enforce_if_match(if_match, product.version)

    before = product.to_audit_dict()
    updates = payload.model_dump(exclude_unset=True)
    if "category" in updates and payload.category is not None:
        product.category = payload.category.strip()
    if "sub_category" in updates:
        product.sub_category = (
            payload.sub_category.strip() if payload.sub_category else None
        )
    if "code" in updates and payload.code is not None:
        product.code = payload.code.strip().upper()
    if "name" in updates and payload.name is not None:
        product.name = payload.name.strip()
    if "standard_id" in updates:
        product.standard = await _get_standard_or_404(session, payload.standard_id)
    if "enabled" in updates and payload.enabled is not None:
        product.enabled = payload.enabled

    await record_update(
        session,
        product,
        actor_id=principal.user_id,
        action="product.updated",
        before=before,
    )
    await session.commit()
    _set_etag(response, product.version)
    return _product_read(product)


@router.delete("/products/{product_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_product(
    product_id: str,
    session: SessionDep,
    principal: PrincipalDep,
    if_match: IfMatchHeader = None,
) -> Response:
    _require_reference_admin(principal)
    require_super_admin(principal)
    product = await _get_product_or_404(session, product_id)
    _enforce_if_match(if_match, product.version)
    await ensure_not_referenced(
        session,
        Product,
        product.id,
        what="product",
        ignore={"product_pressure_ratings"},
        alternative="Disable the product instead; history keeps its reference.",
    )
    await soft_delete(
        session,
        product,
        actor_id=principal.user_id,
        action="product.deleted",
    )
    await session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/assets", response_model=AssetListResponse)
async def list_assets(
    session: SessionDep,
    principal: PrincipalDep,
    search: str | None = None,
    status_filter: Annotated[str | None, Query(alias="status")] = None,
    customer_id: str | None = None,
    product_id: str | None = None,
    location_id: str | None = None,
    due_from: date | None = None,
    due_to: date | None = None,
    new_work_only: bool = False,
    sort: str | None = None,
    limit: LimitParam = 50,
    offset: OffsetParam = 0,
) -> AssetListResponse:
    _require_asset_read(principal)
    statement = (
        _asset_statement().join(Asset.customer).where(Asset.deleted_at.is_(None))
    )
    statement = _apply_asset_scope(statement, principal)

    if new_work_only:
        # Assets that can receive new work; the default list keeps history readable.
        statement = statement.where(Customer.archived_at.is_(None))
    if customer_id:
        statement = statement.where(Asset.customer_id == customer_id)
    if product_id:
        statement = statement.where(Asset.product_id == product_id)
    if location_id:
        statement = statement.where(Asset.location_id == location_id)
    if status_filter:
        statement = statement.where(Asset.lifecycle_status == status_filter)
    if due_from:
        statement = statement.where(Asset.next_retest_due_at >= due_from)
    if due_to:
        statement = statement.where(Asset.next_retest_due_at <= due_to)
    if search:
        search_pattern = f"%{search.lower()}%"
        statement = statement.where(
            or_(
                func.lower(Asset.asset_number).like(search_pattern),
                func.lower(Asset.asset_name).like(search_pattern),
                func.lower(Asset.customer_serial_no).like(search_pattern),
                func.lower(Asset.tag).like(search_pattern),
                func.lower(Asset.purchase_order_number).like(search_pattern),
                func.lower(Customer.code).like(search_pattern),
                func.lower(Customer.name).like(search_pattern),
                Asset.product_id.in_(
                    select(Product.id).where(
                        or_(
                            func.lower(Product.code).like(search_pattern),
                            func.lower(Product.name).like(search_pattern),
                        )
                    )
                ),
            )
        )

    total = await _count(session, statement)
    statement = _apply_sort(
        statement,
        Asset,
        sort,
        frozenset(
            {
                "asset_number",
                "lifecycle_status",
                "next_retest_due_at",
                "created_at",
                "updated_at",
            }
        ),
        default="asset_number",
    )
    assets = (await session.scalars(statement.offset(offset).limit(limit))).all()
    return AssetListResponse(
        total=total,
        limit=limit,
        offset=offset,
        items=[
            await _asset_read_for_principal(session, asset, principal)
            for asset in assets
        ],
    )


@router.patch("/assets/{asset_id}", response_model=AssetRead)
async def update_asset(
    asset_id: str,
    payload: AssetUpdate,
    session: SessionDep,
    principal: PrincipalDep,
    response: Response,
    if_match: IfMatchHeader = None,
) -> AssetRead:
    _require_asset_write(principal)
    asset = await _get_visible_asset_or_404(session, asset_id, principal)
    _enforce_if_match(if_match, asset.version)
    before = asset.to_audit_dict()
    updates = payload.model_dump(exclude_unset=True)

    target_customer = asset.customer
    if "customer_id" in updates and payload.customer_id is not None:
        target_customer = await _get_customer_or_404(session, payload.customer_id)
        if target_customer.id != asset.customer_id:
            _require_active_customer(target_customer)
        asset.customer = target_customer
    if (
        "product_id" in updates
        and payload.product_id is not None
        and payload.product_id != asset.product_id
    ):
        # Keeping the product an asset already has is not new work, even if it was
        # disabled since.
        asset.product = await _get_product_for_new_work_or_409(
            session, payload.product_id
        )
    if "location_id" in updates:
        asset.location = await _get_location_or_400(
            session,
            payload.location_id,
            customer_id=target_customer.id,
        )
    elif "customer_id" in updates:
        if asset.location is None or asset.location.customer_id != target_customer.id:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="Asset location must belong to customer",
            )
    if "asset_number" in updates and payload.asset_number is not None:
        requested_number = payload.asset_number.strip()
        if not requested_number:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="Asset Number cannot be blank",
            )
        # The same lock a create takes, for the same reason and at the same point:
        # the duplicate check below is only trustworthy while no rival create or
        # rename of this number is still uncommitted. The If-Match check above is
        # unaffected — it guards this asset's own version, not the number's owner.
        await _lock_asset_number_counter(session)
        duplicate = await session.scalar(
            select(Asset.id).where(
                Asset.asset_number == requested_number,
                Asset.id != asset.id,
            )
        )
        if duplicate is not None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Asset Number is already in use",
            )
        asset.asset_number = requested_number
        await _advance_asset_number_counter(session, requested_number)
    if (
        "hose_nominal_bore_id" in updates
        and payload.hose_nominal_bore_id != asset.hose_nominal_bore_id
    ):
        asset.hose_nominal_bore = await _get_active_lookup_or_400(
            session, NominalBore, payload.hose_nominal_bore_id, "Hose nominal bore"
        )
    if "asset_name" in updates:
        asset.asset_name = _clean_optional(payload.asset_name)
    if "customer_serial_no" in updates:
        asset.customer_serial_no = _clean_optional(payload.customer_serial_no)
    if "serial_number" in updates:
        asset.customer_serial_no = _clean_optional(payload.serial_number)
    if "purchase_order_number" in updates:
        asset.purchase_order_number = _clean_optional(payload.purchase_order_number)
    if "tag" in updates:
        asset.tag = _clean_optional(payload.tag)
    if "lifecycle_status" in updates and payload.lifecycle_status is not None:
        asset.lifecycle_status = payload.lifecycle_status
    if "manufacture_date" in updates:
        asset.manufacture_date = payload.manufacture_date
    # Staff resends installation_date on every save, so the field being present is
    # not an edit: only a value that differs from the stored one reschedules.
    installation_date_changed = (
        "installation_date" in updates
        and payload.installation_date != asset.installation_date
    )
    if "installation_date" in updates:
        asset.installation_date = payload.installation_date
    if "grave_date" in updates:
        asset.grave_date = payload.grave_date
    if installation_date_changed:
        asset.next_retest_due_at = (
            _add_calendar_years(asset.installation_date)
            if asset.installation_date is not None
            else None
        )
        if asset.retest_schedule is not None:
            schedule_before = asset.retest_schedule.to_audit_dict()
            if asset.installation_date is None:
                # A schedule due date is historical data and is non-nullable. Suspend
                # and soft-delete it when its source installation date is cleared so
                # no active schedule can retain a contradictory current due date.
                asset.retest_schedule.status = RetestScheduleStatus.SUSPENDED.value
                asset.retest_schedule.deleted_at = utc_now()
                schedule_action = "retest_schedule.suspended"
            else:
                assert asset.installation_date is not None
                asset.retest_schedule.due_at = _add_calendar_years(
                    asset.installation_date
                )
                schedule_action = "retest_schedule.updated"
                if asset.retest_schedule.deleted_at is not None:
                    # Re-entering a cleared date brings back the schedule that
                    # clearing it suspended (one row per asset, history kept).
                    asset.retest_schedule.deleted_at = None
                    asset.retest_schedule.status = RetestScheduleStatus.UPCOMING.value
                    schedule_action = "retest_schedule.restored"
            await record_update(
                session,
                asset.retest_schedule,
                actor_id=principal.user_id,
                action=schedule_action,
                before=schedule_before,
            )
    elif "next_retest_due_at" in updates or "next_inspection_date" in updates:
        if asset.installation_date is not None:
            # Derived from the installation date only when that is what changed. An
            # unchanged date resent with its one-year date must not undo a due date
            # moved since, through the retest schedule; only a missing one is filled.
            if asset.next_retest_due_at is None:
                asset.next_retest_due_at = _add_calendar_years(asset.installation_date)
        else:
            asset.next_retest_due_at = (
                payload.next_inspection_date
                if "next_inspection_date" in updates
                else payload.next_retest_due_at
            )
    if "condemned_at" in updates:
        asset.condemned_at = payload.condemned_at
    if "length_m" in updates:
        asset.length_m = payload.length_m
    if "notes" in updates:
        asset.notes = _clean_optional(payload.notes)
    if "description" in updates:
        asset.notes = _clean_optional(payload.description)

    await record_update(
        session,
        asset,
        actor_id=principal.user_id,
        action="asset.updated",
        before=before,
    )
    # Safety event: newly condemned asset (spec §7 — Critical/safety).
    if (
        asset.lifecycle_status == "CONDEMNED"
        and before.get("lifecycle_status") != "CONDEMNED"
    ):
        await emit_event(
            session,
            category=NotificationCategory.ASSET_CONDEMNED,
            aggregate_type="asset",
            aggregate_id=asset.id,
            payload={
                "customer_id": asset.customer_id,
                "asset_id": asset.id,
                "asset_number": asset.asset_number,
                "asset_name": asset.asset_name,
                "link": settings.public_base_url.rstrip("/"),
            },
        )
    if "retest_schedule" in updates and payload.retest_schedule is not None:
        if (
            "installation_date" in updates
            and asset.installation_date is not None
            and asset.next_retest_due_at is not None
        ):
            # The asset's due date is the authority whenever the installation date
            # is resent: freshly derived if it changed, or the current one if not.
            payload.retest_schedule.due_at = asset.next_retest_due_at
        await _upsert_retest_schedule(
            session,
            payload.retest_schedule,
            asset=asset,
            customer=target_customer,
            actor_id=principal.user_id,
        )
    if "a_end" in updates or "material_id" in updates or "nominal_bore_id" in updates:
        await _upsert_asset_end(
            session,
            _with_shared_end_fields(
                payload.a_end,
                material_id=payload.material_id,
                nominal_bore_id=payload.nominal_bore_id,
                use_material="material_id" in updates,
                use_nominal_bore="nominal_bore_id" in updates,
            ),
            asset=asset,
            end="A",
            actor_id=principal.user_id,
        )
    if "b_end" in updates or "material_id" in updates or "nominal_bore_id" in updates:
        await _upsert_asset_end(
            session,
            _with_shared_end_fields(
                payload.b_end,
                material_id=payload.material_id,
                nominal_bore_id=payload.nominal_bore_id,
                use_material="material_id" in updates,
                use_nominal_bore="nominal_bore_id" in updates,
            ),
            asset=asset,
            end="B",
            actor_id=principal.user_id,
        )
    await session.commit()
    loaded = await _get_visible_asset_or_404(session, asset.id, principal)
    _set_etag(response, loaded.version)
    return _asset_read(loaded)


@router.delete("/assets/{asset_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_asset(
    asset_id: str,
    session: SessionDep,
    principal: PrincipalDep,
    if_match: IfMatchHeader = None,
) -> Response:
    _require_asset_write(principal)
    # A logical delete hides the asset from ordinary reads and has no undo, so it is
    # a Delete, not an Archive: Super Admin only, never while history points at it.
    require_super_admin(principal)
    asset = await _get_visible_asset_or_404(session, asset_id, principal)
    _enforce_if_match(if_match, asset.version)
    await ensure_not_referenced(
        session,
        Asset,
        asset.id,
        what="asset",
        # The asset's own end configuration is part of it, not a record about it.
        ignore={"asset_end_configurations"},
        alternative=(
            "Set its lifecycle to Retired or Condemned instead; "
            "history keeps its asset."
        ),
    )
    await soft_delete(
        session,
        asset,
        actor_id=principal.user_id,
        action="asset.deleted",
    )
    await session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/assets/{asset_id}", response_model=AssetRead)
async def get_asset(
    asset_id: str,
    session: SessionDep,
    principal: PrincipalDep,
    response: Response,
) -> AssetRead:
    _require_asset_read(principal)
    statement = _asset_statement().where(
        Asset.id == asset_id,
        Asset.deleted_at.is_(None),
    )
    statement = _apply_asset_scope(statement, principal)
    asset = (await session.scalars(statement)).first()
    if asset is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Asset not found",
        )
    _set_etag(response, asset.version)
    return await _asset_read_for_principal(session, asset, principal)


@router.get("/assets/{asset_id}/workflow", response_model=AssetWorkflowRead)
async def get_asset_workflow(
    asset_id: str,
    session: SessionDep,
    principal: PrincipalDep,
) -> AssetWorkflowRead:
    """Where the asset is in its service cycle, and what this principal may do next.

    The asset is found the way the asset itself is (same permission and tenant scope),
    so a record the caller cannot read answers 404 and nothing about its workflow. For
    an inspector the bookings and inspections are narrowed to their own assignments.
    """
    _require_asset_read(principal)
    # Only what the resolver reads is loaded. The models' default eager loading
    # (customer, product, ends and their reference rows...) is switched off with
    # lazyload("*"), and the few relationships that are needed are joined in, so each
    # read below is a single statement.
    statement = (
        select(Asset)
        .where(Asset.id == asset_id, Asset.deleted_at.is_(None))
        .options(
            load_only(
                Asset.id,
                Asset.lifecycle_status,
                Asset.next_retest_due_at,
                Asset.customer_id,
                Asset.deleted_at,
            ),
            lazyload("*"),
            joinedload(Asset.retest_schedule),
        )
    )
    asset = (await session.scalars(_apply_asset_scope(statement, principal))).first()
    if asset is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Asset not found",
        )

    booking_statement = (
        select(InspectionBooking)
        .join(
            InspectionBookingAsset,
            InspectionBookingAsset.booking_id == InspectionBooking.id,
        )
        .where(
            InspectionBookingAsset.asset_id == asset.id,
            InspectionBookingAsset.deleted_at.is_(None),
            InspectionBooking.deleted_at.is_(None),
        )
        .options(
            lazyload("*"),
            joinedload(InspectionBooking.appointment),
            joinedload(InspectionBooking.change_requests),
        )
    )
    inspection_statement = (
        select(Inspection)
        .where(Inspection.asset_id == asset.id, Inspection.deleted_at.is_(None))
        .options(lazyload("*"), joinedload(Inspection.pressure_test))
    )
    certificate_statement = (
        select(Certificate)
        .where(Certificate.asset_id == asset.id, Certificate.deleted_at.is_(None))
        .options(lazyload("*"))
    )
    if is_inspector_scoped(principal):
        visible = assigned_bookings(principal)
        booking_statement = booking_statement.where(InspectionBooking.id.in_(visible))
        inspection_statement = inspection_statement.where(
            Inspection.booking_id.in_(visible)
        )
        certificate_statement = certificate_statement.join(
            Inspection, Certificate.inspection_id == Inspection.id
        ).where(Inspection.booking_id.in_(visible))

    bookings = (await session.scalars(booking_statement)).unique().all()
    inspections = (await session.scalars(inspection_statement)).all()
    certificates = (await session.scalars(certificate_statement)).all()

    customer_scoped = is_customer_scoped(principal)
    can_book = has_permission(principal, Permission.INSPECTION_BOOK)
    workflow = resolve_asset_workflow(
        asset,
        retest_schedule=asset.retest_schedule,
        bookings=bookings,
        inspections=inspections,
        certificates=certificates,
        capabilities=Capabilities(
            edit_asset=has_permission(principal, Permission.ASSET_WRITE),
            book_inspection=can_book,
            review_scheduling=can_book and not customer_scoped,
            confirm_reschedule=can_book and customer_scoped,
            write_inspection=has_permission(principal, Permission.INSPECTION_WRITE),
            approve=has_permission(principal, Permission.INSPECTION_REVIEW),
            issue_certificate=has_permission(principal, Permission.CERTIFICATE_ISSUE),
        ),
    )
    action = workflow.next_action
    return AssetWorkflowRead(
        status=workflow.status.value,
        label=workflow.label,
        detail=workflow.detail,
        attention=workflow.attention,
        related=AssetWorkflowRelatedRead(
            booking_id=workflow.related.booking_id,
            appointment_id=workflow.related.appointment_id,
            inspection_id=workflow.related.inspection_id,
            certificate_id=workflow.related.certificate_id,
        ),
        context=AssetWorkflowContextRead(
            scheduled_at=workflow.context.scheduled_at,
            due_at=workflow.context.due_at,
            certificate_number=workflow.context.certificate_number,
        ),
        next_action=(
            AssetWorkflowActionRead(
                code=action.code.value,
                label=action.label,
                target_type=action.target_type.value,
                target_id=action.target_id,
                inspection_id=action.inspection_id,
            )
            if action is not None
            else None
        ),
    )


def _asset_statement() -> Select[tuple[Asset]]:
    return select(Asset).options(
        selectinload(Asset.customer),
        selectinload(Asset.location),
        selectinload(Asset.product),
        selectinload(Asset.hose_nominal_bore),
        selectinload(Asset.ends).selectinload(AssetEndConfiguration.nominal_bore),
        selectinload(Asset.ends).selectinload(AssetEndConfiguration.material),
        selectinload(Asset.ends).selectinload(AssetEndConfiguration.coupling),
        selectinload(Asset.ends).selectinload(AssetEndConfiguration.coupling_add_on),
        selectinload(Asset.ends).selectinload(AssetEndConfiguration.attach_method),
        selectinload(Asset.retest_schedule),
    )


def _inspection_statement() -> Select[tuple[Inspection]]:
    return (
        select(Inspection)
        .join(Inspection.asset)
        .join(Asset.customer)
        .options(
            selectinload(Inspection.asset).selectinload(Asset.customer),
            selectinload(Inspection.asset).selectinload(Asset.product),
            selectinload(Inspection.pressure_test),
            selectinload(Inspection.certificate),
        )
        .where(
            Inspection.deleted_at.is_(None),
            Asset.deleted_at.is_(None),
        )
    )


def _inspection_booking_statement() -> Select[tuple[InspectionBooking]]:
    return (
        select(InspectionBooking)
        .join(InspectionBooking.customer)
        .options(
            selectinload(InspectionBooking.customer),
            selectinload(InspectionBooking.location),
            selectinload(InspectionBooking.assets).selectinload(
                InspectionBookingAsset.asset
            ),
            selectinload(InspectionBooking.appointment)
            .selectinload(InspectionAppointment.revisions)
            .selectinload(InspectionAppointmentRevision.allocations),
            selectinload(InspectionBooking.change_requests).selectinload(
                InspectionAppointmentChangeRequest.availability_quote
            ),
        )
        .where(
            InspectionBooking.deleted_at.is_(None),
            Customer.deleted_at.is_(None),
        )
    )


def _retest_schedule_statement() -> Select[tuple[RetestSchedule]]:
    return (
        select(RetestSchedule)
        .join(RetestSchedule.asset)
        .join(Asset.customer)
        .join(Asset.product)
        .options(
            selectinload(RetestSchedule.asset).selectinload(Asset.customer),
            selectinload(RetestSchedule.asset).selectinload(Asset.product),
            selectinload(RetestSchedule.customer),
        )
        .where(
            RetestSchedule.deleted_at.is_(None),
            Asset.deleted_at.is_(None),
            Customer.deleted_at.is_(None),
        )
    )


def _certificate_statement() -> Select[tuple[Certificate]]:
    return (
        select(Certificate)
        .join(Certificate.asset)
        .join(Asset.customer)
        .join(Certificate.inspection)
        .options(
            selectinload(Certificate.asset).selectinload(Asset.customer),
            selectinload(Certificate.asset).selectinload(Asset.product),
            selectinload(Certificate.inspection),
        )
        .where(
            Certificate.deleted_at.is_(None),
            Asset.deleted_at.is_(None),
            Inspection.deleted_at.is_(None),
        )
    )


def _apply_asset_scope[StatementT: Select[Any]](
    statement: StatementT,
    principal: Principal,
) -> StatementT:
    if is_inspector_scoped(principal):
        return statement.where(Asset.id.in_(assigned_assets(principal)))
    if not is_customer_scoped(principal):
        return statement
    if not principal.customer_ids:
        return statement.where(false())
    return statement.where(Asset.customer_id.in_(principal.customer_ids))


def _customer_statement() -> Select[tuple[Customer]]:
    return select(Customer).options(
        selectinload(Customer.locations),
        selectinload(Customer.contacts),
    )


def _apply_customer_scope[StatementT: Select[Any]](
    statement: StatementT,
    principal: Principal,
) -> StatementT:
    if is_inspector_scoped(principal):
        return statement.where(
            Customer.id.in_(
                select(InspectionBooking.customer_id).where(
                    InspectionBooking.id.in_(assigned_bookings(principal))
                )
            )
        )
    if not is_customer_scoped(principal):
        return statement
    if not principal.customer_ids:
        return statement.where(false())
    return statement.where(Customer.id.in_(principal.customer_ids))


def _customer_location_read(location: CustomerLocation) -> CustomerLocationRead:
    return CustomerLocationRead(
        id=location.id,
        name=location.name,
        address_1=location.address_1,
        address_2=location.address_2,
        city=location.city,
        state=location.state,
        country=location.country,
        site_contact_name=location.site_contact_name,
        site_contact_mobile=location.site_contact_mobile,
        site_contact_email=location.site_contact_email,
        notes=location.notes,
        contacts=[
            CustomerLocationContactRead(
                id=contact.id,
                name=contact.name,
                role=contact.role,
                phone=contact.phone,
                email=contact.email,
            )
            for contact in location.contacts
            if contact.deleted_at is None
        ],
        ppe_requirements=cast(list[PpeRequirement], location.ppe_requirements),
        additional_requirements=cast(
            list[AdditionalRequirement], location.additional_requirements
        ),
        scheduling_timezone=location.scheduling_timezone,
        scheduling_open_time=location.scheduling_open_time,
        scheduling_close_time=location.scheduling_close_time,
        scheduling_weekdays=location.scheduling_weekdays,
        scheduling_blackout_dates=[
            date.fromisoformat(value) for value in location.scheduling_blackout_dates
        ],
    )


def _location_scheduling_values(payload: Any) -> dict[str, Any]:
    return {
        "scheduling_timezone": payload.scheduling_timezone,
        "scheduling_open_time": payload.scheduling_open_time,
        "scheduling_close_time": payload.scheduling_close_time,
        "scheduling_weekdays": list(payload.scheduling_weekdays),
        "scheduling_blackout_dates": [
            blackout_date.isoformat()
            for blackout_date in payload.scheduling_blackout_dates
        ],
    }


async def _replace_location_contacts(
    session: AsyncSession,
    location: CustomerLocation,
    contacts: list[Any],
    *,
    actor_id: str,
) -> None:
    """Replace the normalized location contacts while preserving audit history."""
    for existing in list(location.contacts):
        if existing.deleted_at is None:
            await soft_delete(
                session,
                existing,
                actor_id=actor_id,
                action="customer_location_contact.deleted",
            )
    for contact in contacts:
        name = contact.name.strip()
        if not name:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="Location contact name is required",
            )
        created = CustomerLocationContact(
            location=location,
            name=name,
            role=_clean_optional(contact.role),
            phone=_clean_optional(contact.phone),
            email=_clean_optional(contact.email),
        )
        session.add(created)
        await record_create(
            session,
            created,
            actor_id=actor_id,
            action="customer_location_contact.created",
        )
    if contacts:
        first = contacts[0]
        location.site_contact_name = first.name.strip()
        location.site_contact_mobile = _clean_optional(first.phone)
        location.site_contact_email = _clean_optional(first.email)
    else:
        location.site_contact_name = None
        location.site_contact_mobile = None
        location.site_contact_email = None


def _add_calendar_years(value: date, years: int = 1) -> date:
    try:
        return value.replace(year=value.year + years)
    except ValueError:
        # Calendar-year semantics for 29 February: use the last day of February.
        return value.replace(year=value.year + years, month=2, day=28)


async def _lock_asset_number_counter(session: AsyncSession) -> AssetNumberCounter:
    """Hold the allocator row for this transaction.

    Every create takes this lock, typed-in numbers included, so the duplicate check
    that follows cannot read the table while another create of the same number is
    still uncommitted. Without it two requests both see no duplicate and the unique
    index turns the loser into a 500 instead of a plain conflict.
    """
    counter = await session.scalar(
        select(AssetNumberCounter)
        .where(AssetNumberCounter.id == 1)
        .with_for_update()
    )
    if counter is None:
        counter = AssetNumberCounter(id=1, next_number=1)
        session.add(counter)
        await session.flush()
    return counter


# Keep row 1 as the shared allocation lock and legacy numeric counter. A separate
# row lets MTS start at 0001 on existing installations without resetting legacy state.
_MTS_ASSET_NUMBER_COUNTER_ID = 2
_MTS_ASSET_NUMBER_LIMIT = 9999
_MTS_ASSET_NUMBER_BATCH_SIZE = 128


async def _next_asset_number(session: AsyncSession) -> str:
    # Manual creates and renames take this same transaction lock.
    await _lock_asset_number_counter(session)
    counter = await session.get(AssetNumberCounter, _MTS_ASSET_NUMBER_COUNTER_ID)
    if counter is None:
        counter = AssetNumberCounter(id=_MTS_ASSET_NUMBER_COUNTER_ID, next_number=1)
        session.add(counter)

    for batch_start in range(
        counter.next_number, _MTS_ASSET_NUMBER_LIMIT + 1, _MTS_ASSET_NUMBER_BATCH_SIZE
    ):
        stop = min(
            batch_start + _MTS_ASSET_NUMBER_BATCH_SIZE, _MTS_ASSET_NUMBER_LIMIT + 1
        )
        candidates = [f"MTS{number:04d}" for number in range(batch_start, stop)]
        # No deleted_at filter: the global unique constraint still covers archived data.
        occupied = set(
            await session.scalars(
                select(Asset.asset_number).where(Asset.asset_number.in_(candidates))
            )
        )
        for number, candidate in enumerate(candidates, batch_start):
            if candidate not in occupied:
                counter.next_number = number + 1
                return candidate
    raise HTTPException(
        status_code=status.HTTP_409_CONFLICT,
        detail="Automatic Asset Numbers are exhausted (MTS0001 to MTS9999).",
    )


async def _advance_asset_number_counter(
    session: AsyncSession, asset_number: str
) -> None:
    if not asset_number.isdigit():
        return
    value = int(asset_number)
    counter = await session.scalar(
        select(AssetNumberCounter)
        .where(AssetNumberCounter.id == 1)
        .with_for_update()
    )
    if counter is None:
        counter = AssetNumberCounter(id=1, next_number=value + 1)
        session.add(counter)
    elif counter.next_number <= value:
        counter.next_number = value + 1


def _update_location_scheduling(
    location: CustomerLocation,
    payload: Any,
    updated_fields: set[str],
) -> None:
    for field_name in (
        "scheduling_timezone",
        "scheduling_open_time",
        "scheduling_close_time",
        "scheduling_weekdays",
        "scheduling_blackout_dates",
    ):
        if field_name not in updated_fields:
            continue
        value = getattr(payload, field_name)
        if value is None:
            continue
        setattr(
            location,
            field_name,
            [item.isoformat() for item in value]
            if field_name == "scheduling_blackout_dates"
            else list(value)
            if field_name == "scheduling_weekdays"
            else value,
        )
    _validate_location_scheduling(location)


def _validate_location_scheduling(location: CustomerLocation) -> None:
    try:
        opening = time.fromisoformat(location.scheduling_open_time)
        closing = time.fromisoformat(location.scheduling_close_time)
        ZoneInfo(location.scheduling_timezone)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Location scheduling configuration is invalid",
        ) from exc
    if opening >= closing:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Location closing time must be later than opening time",
        )


def _location_availability_slots(
    location: CustomerLocation,
    local_date: date,
    duration: timedelta,
) -> list[tuple[datetime, datetime]]:
    _validate_location_scheduling(location)
    if (
        local_date.weekday() not in location.scheduling_weekdays
        or local_date.isoformat() in location.scheduling_blackout_dates
    ):
        return []
    timezone = ZoneInfo(location.scheduling_timezone)
    opening = datetime.combine(
        local_date,
        time.fromisoformat(location.scheduling_open_time),
        tzinfo=timezone,
    )
    closing = datetime.combine(
        local_date,
        time.fromisoformat(location.scheduling_close_time),
        tzinfo=timezone,
    )
    slots: list[tuple[datetime, datetime]] = []
    cursor = opening
    while cursor + duration <= closing:
        starts_at = cursor.astimezone(UTC)
        ends_at = (cursor + duration).astimezone(UTC)
        if _is_unambiguous_local_interval(cursor, cursor + duration, timezone):
            slots.append((starts_at, ends_at))
        cursor += duration
    return slots


def _is_unambiguous_local_interval(
    start: datetime, end: datetime, timezone: ZoneInfo
) -> bool:
    return (
        _is_unambiguous_local_time(start, timezone)
        and _is_unambiguous_local_time(end, timezone)
        and start.utcoffset() == end.utcoffset()
    )


def _is_unambiguous_local_time(value: datetime, timezone: ZoneInfo) -> bool:
    wall_time = value.replace(tzinfo=None)
    candidates = [
        wall_time.replace(tzinfo=timezone, fold=fold)
        for fold in (0, 1)
    ]
    if candidates[0].utcoffset() != candidates[1].utcoffset():
        return False
    return all(
        candidate.astimezone(UTC).astimezone(timezone).replace(tzinfo=None)
        == wall_time
        for candidate in candidates
    )


def _appointment_time_snapshot(
    location: CustomerLocation, starts_at: datetime, ends_at: datetime
) -> dict[str, str]:
    timezone = ZoneInfo(location.scheduling_timezone)
    start_local = _as_utc(starts_at).astimezone(timezone)
    end_local = _as_utc(ends_at).astimezone(timezone)
    return {
        "timezone_id": timezone.key,
        "local_start_snapshot": start_local.replace(tzinfo=None).isoformat(
            timespec="seconds"
        ),
        "local_end_snapshot": end_local.replace(tzinfo=None).isoformat(
            timespec="seconds"
        ),
        "utc_offset_start": _utc_offset_text(start_local),
        "utc_offset_end": _utc_offset_text(end_local),
        "tzdata_version": tzdata.IANA_VERSION,
    }


def _utc_offset_text(value: datetime) -> str:
    offset = value.utcoffset()
    if offset is None:
        raise RuntimeError("Appointment timestamp must include a UTC offset")
    sign = "+" if offset >= timedelta() else "-"
    total_minutes = abs(int(offset.total_seconds() // 60))
    return f"{sign}{total_minutes // 60:02d}:{total_minutes % 60:02d}"


def _customer_contact_read(contact: CustomerContact) -> CustomerContactRead:
    return CustomerContactRead(
        id=contact.id,
        name=contact.name,
        email=contact.email,
        phone=contact.phone,
        role=contact.role,
        receives_retest_reminders=contact.receives_retest_reminders,
    )


def _customer_read(customer: Customer, metrics: CustomerMetricsRead) -> CustomerRead:
    locations = sorted(
        (location for location in customer.locations if location.deleted_at is None),
        key=lambda location: location.name,
    )
    contacts = sorted(
        (contact for contact in customer.contacts if contact.deleted_at is None),
        key=lambda contact: contact.name,
    )
    return CustomerRead(
        id=customer.id,
        code=customer.code,
        name=customer.name,
        notes=customer.notes,
        retest_enabled=customer.retest_enabled,
        default_retest_months=customer.default_retest_months,
        status="ARCHIVED" if customer.archived_at is not None else "ACTIVE",
        archived_at=customer.archived_at,
        locations=[_customer_location_read(location) for location in locations],
        contacts=[_customer_contact_read(contact) for contact in contacts],
        metrics=metrics,
    )


_NO_ASSETS = CustomerMetricsRead(asset_count=0, in_service_count=0)


async def _customer_asset_metrics(
    session: AsyncSession, principal: Principal, customer_ids: Sequence[str]
) -> dict[str, CustomerMetricsRead]:
    """Asset counts for many customers in one grouped query (no per-customer reads).

    Uses the asset list's own definition of an assigned asset: not deleted, any
    lifecycle status, limited to what the caller may see.
    """
    if not customer_ids:
        return {}
    statement = (
        select(
            Asset.customer_id,
            func.count(),
            func.count().filter(
                Asset.lifecycle_status == AssetLifecycleStatus.IN_SERVICE.value
            ),
        )
        .where(Asset.deleted_at.is_(None), Asset.customer_id.in_(customer_ids))
        .group_by(Asset.customer_id)
    )
    statement = _apply_asset_scope(statement, principal)
    rows = (await session.execute(statement)).all()
    return {
        customer_id: CustomerMetricsRead(
            asset_count=int(total), in_service_count=int(in_service)
        )
        for customer_id, total, in_service in rows
    }


async def _customer_read_for_principal(
    session: AsyncSession,
    customer: Customer,
    principal: Principal,
    metrics: CustomerMetricsRead | None = None,
) -> CustomerRead:
    if metrics is None:
        metrics = (
            await _customer_asset_metrics(session, principal, [customer.id])
        ).get(customer.id, _NO_ASSETS)
    result = _customer_read(customer, metrics)
    if not is_inspector_scoped(principal):
        return result
    location_ids = set((await session.scalars(
        select(InspectionBooking.location_id).where(
            InspectionBooking.id.in_(assigned_bookings(principal)),
            InspectionBooking.customer_id == customer.id,
        )
    )).all())
    return result.model_copy(update={
        "locations": [
            location for location in result.locations if location.id in location_ids
        ],
        "contacts": [],
    })


def _customer_code(value: str | None) -> str:
    if value is not None and value.strip():
        return value.strip().upper()
    return f"CUST-{uuid4().hex[:12].upper()}"


def _product_read(product: Product) -> ProductRead:
    standard_code = product.standard.code if product.standard is not None else None
    return ProductRead(
        id=product.id,
        code=product.code,
        name=product.name,
        category=product.category,
        sub_category=product.sub_category,
        standard_id=product.standard_id,
        standard_code=standard_code,
        enabled=product.enabled,
    )


async def _get_standard_or_404(
    session: AsyncSession,
    standard_id: str | None,
) -> Standard | None:
    if standard_id is None:
        return None
    standard = await session.get(Standard, standard_id)
    if standard is None or standard.deleted_at is not None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Standard not found",
        )
    return standard


def _require_active_customer(customer: Customer) -> None:
    if customer.archived_at is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="This customer is archived. Restore it before adding new work.",
        )


async def _get_customer_or_404(session: AsyncSession, customer_id: str) -> Customer:
    customer = await session.get(Customer, customer_id)
    if customer is None or customer.deleted_at is not None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Customer not found",
        )
    return customer


async def _get_visible_customer_or_404(
    session: AsyncSession,
    customer_id: str,
    principal: Principal,
) -> Customer:
    statement = _customer_statement().where(
        Customer.id == customer_id,
        Customer.deleted_at.is_(None),
    )
    statement = _apply_customer_scope(statement, principal)
    customer = (await session.scalars(statement)).first()
    if customer is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Customer not found",
        )
    return customer


async def _get_active_inspector_or_422(
    session: AsyncSession, inspector_user_id: str
) -> User:
    inspector = await session.get(User, inspector_user_id)
    if (
        inspector is None
        or inspector.deleted_at is not None
        or inspector.role != "INSPECTOR"
        or inspector.account_status != AccountStatus.ACTIVE.value
    ):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Inspector must be an active Inspector account",
        )
    return inspector


async def _get_visible_customer_location_or_404(
    session: AsyncSession,
    customer_id: str,
    location_id: str,
    principal: Principal,
) -> CustomerLocation:
    customer = await _get_visible_customer_or_404(session, customer_id, principal)
    location = await session.get(CustomerLocation, location_id)
    if (
        location is None
        or location.deleted_at is not None
        or location.customer_id != customer.id
    ):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Location not found",
        )
    await session.refresh(location, attribute_names=["contacts"])
    return location


async def _get_visible_customer_contact_or_404(
    session: AsyncSession,
    customer_id: str,
    contact_id: str,
    principal: Principal,
) -> CustomerContact:
    customer = await _get_visible_customer_or_404(session, customer_id, principal)
    contact = await session.get(CustomerContact, contact_id)
    if (
        contact is None
        or contact.deleted_at is not None
        or contact.customer_id != customer.id
    ):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Contact not found",
        )
    return contact


async def _get_product_or_404(session: AsyncSession, product_id: str) -> Product:
    product = await session.get(Product, product_id)
    if product is None or product.deleted_at is not None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Product not found",
        )
    return product


async def _get_product_for_new_work_or_409(
    session: AsyncSession, product_id: str
) -> Product:
    """A product chosen for an asset now; existing links use ``_get_product_or_404``."""
    product = await _get_product_or_404(session, product_id)
    if not product.enabled:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                "This product is disabled. "
                "Enable it before assigning it to an asset."
            ),
        )
    return product


async def _get_location_or_400(
    session: AsyncSession,
    location_id: str | None,
    *,
    customer_id: str,
) -> CustomerLocation:
    if location_id is None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Asset location is required",
        )
    location = await session.get(CustomerLocation, location_id)
    if location is None or location.deleted_at is not None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Location not found",
        )
    if location.customer_id != customer_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Location does not belong to customer",
        )
    return location


async def _get_active_lookup_or_400(
    session: AsyncSession,
    model: type[Any],
    value: str | None,
    label: str,
) -> Any | None:
    if value is None:
        return None
    record = await session.get(model, value)
    if record is None or record.deleted_at is not None or not record.enabled:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"{label} is not available",
        )
    return record


def _with_shared_end_fields(
    payload: AssetEndWrite | None,
    *,
    material_id: str | None,
    nominal_bore_id: str | None,
    use_material: bool,
    use_nominal_bore: bool,
) -> AssetEndWrite | None:
    if payload is None and not use_material and not use_nominal_bore:
        return None
    return (payload or AssetEndWrite()).model_copy(
        update={
            "material_id": material_id
            if use_material
            else (payload.material_id if payload else None),
            "nominal_bore_id": (
                nominal_bore_id
                if use_nominal_bore
                else (payload.nominal_bore_id if payload else None)
            ),
        }
    )


async def _get_visible_asset_or_404(
    session: AsyncSession,
    asset_id: str,
    principal: Principal,
) -> Asset:
    statement = _asset_statement().where(
        Asset.id == asset_id,
        Asset.deleted_at.is_(None),
    )
    statement = _apply_asset_scope(statement, principal)
    asset = (await session.scalars(statement)).first()
    if asset is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Asset not found",
        )
    return asset


async def _get_visible_inspection_booking_or_404(
    session: AsyncSession,
    booking_id: str,
    principal: Principal,
    *,
    lock: bool = False,
) -> InspectionBooking:
    statement = _apply_customer_scope(
        _inspection_booking_statement().where(InspectionBooking.id == booking_id),
        principal,
    )
    if is_inspector_scoped(principal):
        statement = statement.where(
            InspectionBooking.id.in_(assigned_bookings(principal))
        )
    if lock:
        statement = statement.with_for_update(of=InspectionBooking).execution_options(
            populate_existing=True
        )
    booking = (await session.scalars(statement)).first()
    if booking is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Inspection booking not found",
        )
    return booking


async def _get_retest_schedule_or_404(
    session: AsyncSession,
    schedule_id: str,
    principal: Principal,
) -> RetestSchedule:
    statement = _retest_schedule_statement().where(RetestSchedule.id == schedule_id)
    statement = _apply_asset_scope(statement, principal)
    schedule = (await session.scalars(statement)).first()
    if schedule is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Retest schedule not found",
        )
    return schedule


async def _get_inspection_or_404(
    session: AsyncSession,
    inspection_id: str,
    principal: Principal,
    *,
    lock: bool = False,
) -> Inspection:
    """The inspection as this principal may see it.

    ``lock`` takes a row lock on the inspection (only it, not the joined asset or
    customer), so two transitions of the same inspection run one after the other and
    the second sees the first's result instead of both acting on the state they read.
    """
    statement = _inspection_statement().where(Inspection.id == inspection_id)
    statement = _apply_asset_scope(statement, principal)
    if lock:
        statement = statement.with_for_update(of=Inspection)
    if is_inspector_scoped(principal):
        statement = statement.where(
            Inspection.booking_id.in_(assigned_bookings(principal)),
        )
    inspection = (await session.scalars(statement)).first()
    if inspection is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Inspection not found",
        )
    return inspection


async def _get_certificate_or_404(
    session: AsyncSession,
    certificate_id: str,
    principal: Principal,
) -> Certificate:
    statement = _certificate_statement().where(Certificate.id == certificate_id)
    statement = _apply_asset_scope(statement, principal)
    if is_inspector_scoped(principal):
        statement = statement.where(
            Inspection.booking_id.in_(assigned_bookings(principal)),
        )
    certificate = (await session.scalars(statement)).first()
    if certificate is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Certificate not found",
        )
    return certificate


async def _transition_certificate_status(
    session: AsyncSession,
    certificate: Certificate,
    *,
    actor_id: str,
    action: str,
    next_status: str,
) -> None:
    if certificate.status != CertificateStatus.ISSUED.value:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Only issued certificates can change lifecycle status",
        )

    before = certificate.to_audit_dict()
    certificate.status = next_status
    await record_update(
        session,
        certificate,
        actor_id=actor_id,
        action=action,
        before=before,
    )


async def _upsert_pressure_test(
    session: AsyncSession,
    payload: PressureTestWrite,
    *,
    inspection: Inspection,
    actor_id: str,
) -> None:
    pressure_test = inspection.pressure_test
    if pressure_test is None:
        pressure_test = PressureTestResult(
            inspection=inspection,
            applied_pressure_kpa=payload.applied_pressure_kpa,
            hold_time_seconds=payload.hold_time_seconds,
            passed=payload.passed,
            measurements=payload.measurements,
        )
        session.add(pressure_test)
        await record_create(
            session,
            pressure_test,
            actor_id=actor_id,
            action="pressure_test_result.created",
        )
        return

    before = pressure_test.to_audit_dict()
    pressure_test.applied_pressure_kpa = payload.applied_pressure_kpa
    pressure_test.hold_time_seconds = payload.hold_time_seconds
    pressure_test.passed = payload.passed
    pressure_test.measurements = payload.measurements
    await record_update(
        session,
        pressure_test,
        actor_id=actor_id,
        action="pressure_test_result.updated",
        before=before,
    )


def _build_retest_schedule(
    payload: RetestScheduleWrite,
    *,
    customer: Customer,
    asset: Asset,
) -> RetestSchedule:
    return RetestSchedule(
        customer=customer,
        asset=asset,
        due_at=payload.due_at,
        status=payload.status,
        reminder_interval_days=payload.reminder_interval_days,
        escalation_interval_days=payload.escalation_interval_days,
    )


async def _upsert_retest_schedule(
    session: AsyncSession,
    payload: RetestScheduleWrite,
    *,
    asset: Asset,
    customer: Customer,
    actor_id: str,
) -> None:
    schedule = asset.retest_schedule
    if schedule is None:
        # Creating a schedule is new work; an existing one may still be corrected.
        _require_active_customer(customer)
        schedule = _build_retest_schedule(payload, customer=customer, asset=asset)
        session.add(schedule)
        await record_create(
            session,
            schedule,
            actor_id=actor_id,
            action="retest_schedule.created",
        )
        return

    before = schedule.to_audit_dict()
    schedule.customer = customer
    schedule.due_at = payload.due_at
    # An update changes only what the caller sent. Staff saves the whole asset form
    # and sends the due date alone, so a schedule's status and reminder settings
    # survive an edit that never touched them.
    sent = payload.model_fields_set
    if "status" in sent:
        schedule.status = payload.status
    if "reminder_interval_days" in sent:
        schedule.reminder_interval_days = payload.reminder_interval_days
    if "escalation_interval_days" in sent:
        schedule.escalation_interval_days = payload.escalation_interval_days
    if schedule.to_audit_dict() == before:
        return
    await record_update(
        session,
        schedule,
        actor_id=actor_id,
        action="retest_schedule.updated",
        before=before,
    )


async def _upsert_asset_end(
    session: AsyncSession,
    payload: AssetEndWrite | None,
    *,
    asset: Asset,
    end: str,
    actor_id: str,
) -> None:
    if payload is None:
        return

    fitting = _clean_optional(payload.fitting)
    size = _clean_optional(payload.size)
    nominal_bore = await _get_active_lookup_or_400(
        session,
        NominalBore,
        payload.nominal_bore_id,
        "Nominal bore",
    )
    material = await _get_active_lookup_or_400(
        session,
        Material,
        payload.material_id,
        "Material",
    )
    coupling = await _get_active_lookup_or_400(
        session,
        Coupling,
        payload.coupling_id,
        "Coupling",
    )
    coupling_add_on = await _get_active_lookup_or_400(
        session,
        CouplingAddOn,
        payload.coupling_add_on_id,
        "Coupling add-on",
    )
    attach_method = await _get_active_lookup_or_400(
        session,
        AttachMethod,
        payload.attach_method_id,
        "Attach method",
    )
    existing = (
        await session.scalars(
            select(AssetEndConfiguration).where(
                AssetEndConfiguration.asset_id == asset.id,
                AssetEndConfiguration.end == end,
                AssetEndConfiguration.deleted_at.is_(None),
            )
        )
    ).first()
    if existing is None:
        if (
            fitting is None
            and size is None
            and nominal_bore is None
            and material is None
            and coupling is None
            and coupling_add_on is None
            and attach_method is None
        ):
            return
        configuration = AssetEndConfiguration(
            asset=asset,
            end=end,
            fitting=fitting,
            size=size,
            nominal_bore=nominal_bore,
            material=material,
            coupling=coupling,
            coupling_add_on=coupling_add_on,
            attach_method=attach_method,
        )
        session.add(configuration)
        await record_create(
            session,
            configuration,
            actor_id=actor_id,
            action="asset_end_configuration.created",
        )
        return

    before = existing.to_audit_dict()
    existing.fitting = fitting
    existing.size = size
    existing.nominal_bore = nominal_bore
    existing.material = material
    existing.coupling = coupling
    existing.coupling_add_on = coupling_add_on
    existing.attach_method = attach_method
    await record_update(
        session,
        existing,
        actor_id=actor_id,
        action="asset_end_configuration.updated",
        before=before,
    )


def _clean_optional(value: str | None) -> str | None:
    if value is None:
        return None
    cleaned = value.strip()
    return cleaned or None


def _pressure_test_read(pressure_test: PressureTestResult) -> PressureTestRead:
    return PressureTestRead(
        id=pressure_test.id,
        applied_pressure_kpa=pressure_test.applied_pressure_kpa,
        hold_time_seconds=pressure_test.hold_time_seconds,
        passed=pressure_test.passed,
        measurements=pressure_test.measurements,
    )


def _retest_schedule_read(schedule: RetestSchedule) -> RetestScheduleRead:
    return RetestScheduleRead(
        id=schedule.id,
        asset_id=schedule.asset_id,
        customer_id=schedule.customer_id,
        due_at=schedule.due_at,
        status=schedule.status,
        reminder_interval_days=schedule.reminder_interval_days,
        escalation_interval_days=schedule.escalation_interval_days,
        last_reminded_at=schedule.last_reminded_at,
        escalated_at=schedule.escalated_at,
        asset=InspectionAssetSummary(
            id=schedule.asset.id,
            asset_number=schedule.asset.asset_number,
            asset_name=schedule.asset.asset_name,
            tag=schedule.asset.tag,
            lifecycle_status=schedule.asset.lifecycle_status,
        ),
        customer=CustomerSummary(
            id=schedule.asset.customer.id,
            code=schedule.asset.customer.code,
            name=schedule.asset.customer.name,
        ),
        product=ProductSummary(
            id=schedule.asset.product.id,
            code=schedule.asset.product.code,
            name=schedule.asset.product.name,
            category=schedule.asset.product.category,
        ),
    )


def _inspection_read(inspection: Inspection) -> InspectionRead:
    return InspectionRead(
        id=inspection.id,
        asset_id=inspection.asset_id,
        inspection_type=inspection.inspection_type,
        status=inspection.status,
        result=inspection.result,
        inspector_user_id=inspection.inspector_user_id,
        reviewer_user_id=inspection.reviewer_user_id,
        started_at=inspection.started_at,
        submitted_at=inspection.submitted_at,
        approved_at=inspection.approved_at,
        rejected_at=inspection.rejected_at,
        rejection_reason=inspection.rejection_reason,
        asset=InspectionAssetSummary(
            id=inspection.asset.id,
            asset_number=inspection.asset.asset_number,
            asset_name=inspection.asset.asset_name,
            tag=inspection.asset.tag,
            lifecycle_status=inspection.asset.lifecycle_status,
        ),
        customer=CustomerSummary(
            id=inspection.asset.customer.id,
            code=inspection.asset.customer.code,
            name=inspection.asset.customer.name,
        ),
        product=ProductSummary(
            id=inspection.asset.product.id,
            code=inspection.asset.product.code,
            name=inspection.asset.product.name,
            category=inspection.asset.product.category,
        ),
        pressure_test=(
            _pressure_test_read(inspection.pressure_test)
            if inspection.pressure_test is not None
            else None
        ),
    )


def _as_utc(value: datetime) -> datetime:
    return value.astimezone(UTC) if value.tzinfo else value.replace(tzinfo=UTC)


async def _available_inspector_ids(
    session: AsyncSession,
    starts_at: datetime,
    ends_at: datetime,
) -> list[str]:
    inspectors = (
        await session.scalars(
            select(User.id).where(
                User.role == "INSPECTOR",
                User.account_status == AccountStatus.ACTIVE.value,
                User.deleted_at.is_(None),
            )
        )
    ).all()
    if not inspectors:
        return []
    conflicts = (
        await session.scalars(
            select(InspectionResourceAllocation.resource_id).where(
                InspectionResourceAllocation.resource_type == "INSPECTOR",
                InspectionResourceAllocation.state
                == InspectionAllocationState.CONFIRMED.value,
                InspectionResourceAllocation.starts_at < ends_at,
                InspectionResourceAllocation.ends_at > starts_at,
                InspectionResourceAllocation.deleted_at.is_(None),
            )
        )
    ).all()
    conflicting_ids = set(conflicts)
    return [
        inspector_id
        for inspector_id in inspectors
        if inspector_id not in conflicting_ids
    ]


async def _assert_resource_available(
    session: AsyncSession,
    resource_type: str,
    resource_id: str,
    starts_at: datetime,
    ends_at: datetime,
    exclude_revision_id: str | None = None,
) -> None:
    statement = (
        select(InspectionResourceAllocation.id)
        .where(
            InspectionResourceAllocation.resource_type == resource_type,
            InspectionResourceAllocation.resource_id == resource_id,
            InspectionResourceAllocation.state
            == InspectionAllocationState.CONFIRMED.value,
            InspectionResourceAllocation.starts_at < ends_at,
            InspectionResourceAllocation.ends_at > starts_at,
            InspectionResourceAllocation.deleted_at.is_(None),
        )
        .with_for_update()
    )
    if exclude_revision_id is not None:
        statement = statement.where(
            InspectionResourceAllocation.revision_id != exclude_revision_id
        )
    conflict = await session.scalar(statement)
    if conflict is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                "The inspector is no longer available for the selected time"
                if resource_type == "INSPECTOR"
                else "An asset is no longer available for the selected time"
            ),
        )


async def _assert_booking_resources_available(
    session: AsyncSession,
    booking: InspectionBooking,
    inspector_id: str,
    starts_at: datetime,
    ends_at: datetime,
    exclude_revision_id: str | None = None,
) -> None:
    await _assert_resource_available(
        session,
        "INSPECTOR",
        inspector_id,
        starts_at,
        ends_at,
        exclude_revision_id,
    )
    for booking_asset in booking.assets:
        await _assert_resource_available(
            session,
            "ASSET",
            booking_asset.asset_id,
            starts_at,
            ends_at,
            exclude_revision_id,
        )


async def _require_booking_inspector_candidate(
    booking: InspectionBooking,
    inspector_id: str,
) -> None:
    if booking.availability_quote is None:
        return
    if inspector_id not in booking.availability_quote.candidate_inspector_ids:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="The inspector was not available for the requested time",
        )


async def _confirm_booking_appointment(
    session: AsyncSession,
    booking: InspectionBooking,
    *,
    inspector: User | None,
    actor_id: str,
    change_reason: str,
    user_id: str | None = None,
) -> InspectionAppointment:
    if inspector is None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="An active inspector is required for an approved booking",
        )
    if booking.scheduled_end_at is None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="The booking does not have an end time",
        )
    await _require_booking_inspector_candidate(booking, inspector.id)
    starts_at = _as_utc(booking.scheduled_at)
    ends_at = _as_utc(booking.scheduled_end_at)
    await _assert_booking_resources_available(
        session, booking, inspector.id, starts_at, ends_at
    )
    appointment = InspectionAppointment(
        booking=booking,
        customer_id=booking.customer_id,
        location_id=booking.location_id,
        status=InspectionAppointmentStatus.CONFIRMED.value,
        current_revision_number=1,
    )
    session.add(appointment)
    await record_create(
        session,
        appointment,
        actor_id=actor_id,
        action="inspection_appointment.confirmed",
    )
    revision = InspectionAppointmentRevision(
        appointment=appointment,
        revision_number=1,
        starts_at=starts_at,
        ends_at=ends_at,
        **_appointment_time_snapshot(booking.location, starts_at, ends_at),
        inspector_user_id=inspector.id,
        change_reason=change_reason,
        created_by_user_id=user_id or actor_id,
    )
    session.add(revision)
    await record_create(
        session,
        revision,
        actor_id=actor_id,
        action="inspection_appointment_revision.created",
    )
    await _create_revision_allocations(
        session,
        revision,
        booking=booking,
        inspector_id=inspector.id,
        actor_id=actor_id,
    )
    return appointment


async def _create_revision_allocations(
    session: AsyncSession,
    revision: InspectionAppointmentRevision,
    *,
    booking: InspectionBooking,
    inspector_id: str,
    actor_id: str,
) -> None:
    try:
        for resource_type, resource_id in [
            ("INSPECTOR", inspector_id),
            *(("ASSET", booking_asset.asset_id) for booking_asset in booking.assets),
        ]:
            allocation = InspectionResourceAllocation(
                revision=revision,
                resource_type=resource_type,
                resource_id=resource_id,
                starts_at=revision.starts_at,
                ends_at=revision.ends_at,
                state=InspectionAllocationState.CONFIRMED.value,
            )
            session.add(allocation)
            await record_create(
                session,
                allocation,
                actor_id=actor_id,
                action="inspection_resource_allocation.confirmed",
            )
    except (IntegrityError, DBAPIError) as exc:
        await session.rollback()
        if not _is_allocation_conflict(exc.orig or exc):
            raise
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                "A scheduling conflict occurred. Refresh availability and try again."
            ),
        ) from exc


def _is_allocation_conflict(error: BaseException) -> bool:
    message = str(error).lower()
    return (
        "ex_inspection_resource_allocation_overlap" in message
        or "deadlock detected" in message
    )


async def _cancel_appointment(
    session: AsyncSession,
    appointment: InspectionAppointment,
    *,
    actor_id: str,
    reason: str,
    user_id: str | None = None,
) -> None:
    if appointment.status == InspectionAppointmentStatus.CANCELLED.value:
        return
    before = appointment.to_audit_dict()
    appointment.status = InspectionAppointmentStatus.CANCELLED.value
    appointment.cancelled_reason = reason
    appointment.cancelled_by_user_id = user_id or actor_id
    await record_update(
        session,
        appointment,
        actor_id=actor_id,
        action="inspection_appointment.cancelled",
        before=before,
    )
    for revision in appointment.revisions:
        for allocation in revision.allocations:
            if allocation.state != InspectionAllocationState.CONFIRMED.value:
                continue
            allocation_before = allocation.to_audit_dict()
            allocation.state = InspectionAllocationState.RELEASED.value
            await record_update(
                session,
                allocation,
                actor_id=actor_id,
                action="inspection_resource_allocation.released",
                before=allocation_before,
            )


async def _cancel_pending_booking_change_requests(
    session: AsyncSession,
    booking: InspectionBooking,
    *,
    actor_id: str,
    user_id: str | None = None,
) -> None:
    pending_statuses = {
        InspectionChangeRequestStatus.PENDING_ADMIN_APPROVAL.value,
        InspectionChangeRequestStatus.PENDING_CUSTOMER_CONFIRMATION.value,
    }
    for change in booking.change_requests:
        if change.status not in pending_statuses:
            continue
        before = change.to_audit_dict()
        change.status = InspectionChangeRequestStatus.CANCELLED.value
        change.reviewed_by_user_id = user_id or actor_id
        change.reviewed_at = utc_now()
        await record_update(
            session,
            change,
            actor_id=actor_id,
            action="inspection_booking_change.cancelled",
            before=before,
        )


async def _require_active_inspection_booking(
    session: AsyncSession, inspection: Inspection
) -> None:
    if inspection.booking_id is None:
        return
    booking_status = await session.scalar(
        select(InspectionBooking.status).where(
            InspectionBooking.id == inspection.booking_id,
            InspectionBooking.deleted_at.is_(None),
        )
    )
    if booking_status != InspectionBookingStatus.APPROVED.value:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="The inspection booking is no longer active",
        )


async def _complete_booking_appointment_if_ready(
    session: AsyncSession,
    booking_id: str,
    *,
    actor_id: str,
) -> None:
    appointment = await session.scalar(
        select(InspectionAppointment)
        .where(
            InspectionAppointment.booking_id == booking_id,
            InspectionAppointment.deleted_at.is_(None),
        )
        .options(selectinload(InspectionAppointment.revisions))
    )
    if (
        appointment is None
        or appointment.status != InspectionAppointmentStatus.CONFIRMED.value
    ):
        return
    outstanding = await session.scalar(
        select(func.count())
        .select_from(Inspection)
        .where(
            Inspection.booking_id == booking_id,
            Inspection.deleted_at.is_(None),
            Inspection.status != InspectionStatus.APPROVED.value,
        )
    )
    if outstanding:
        return
    before = appointment.to_audit_dict()
    appointment.status = InspectionAppointmentStatus.COMPLETED.value
    await record_update(
        session,
        appointment,
        actor_id=actor_id,
        action="inspection_appointment.completed",
        before=before,
    )


async def _get_valid_availability_quote(
    session: AsyncSession,
    booking: InspectionBooking,
    quote_id: str,
    *,
    deciding: bool = False,
) -> InspectionAvailabilityQuote:
    # A pending request already validated the quoted slot at creation. When deciding,
    # lock against other decisions and recheck the actual slot, not the quote's TTL.
    quote = (
        await session.get(
            InspectionAvailabilityQuote, quote_id,
            with_for_update=True, populate_existing=True,
        )
        if deciding
        else await session.get(InspectionAvailabilityQuote, quote_id)
    )
    if (
        quote is None
        or quote.customer_id != booking.customer_id
        or quote.location_id != booking.location_id
        or quote.consumed_at is not None
        or (not deciding and _as_utc(quote.expires_at) <= utc_now())
    ):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="The selected availability is no longer valid. Choose another time.",
        )
    return quote


async def _apply_appointment_change(
    session: AsyncSession,
    booking: InspectionBooking,
    change: InspectionAppointmentChangeRequest,
    *,
    inspector: User | None,
    actor_id: str,
    user_id: str | None = None,
) -> None:
    if (
        booking.status != InspectionBookingStatus.APPROVED.value
        or booking.appointment is None
        or booking.appointment.status != InspectionAppointmentStatus.CONFIRMED.value
    ):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Only a confirmed inspection booking can be rescheduled",
        )
    if inspector is None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="A confirmed appointment and active inspector are required",
        )
    quote = await _get_valid_availability_quote(
        session, booking, change.availability_quote_id, deciding=True
    )
    appointment = booking.appointment
    current_revision = next(
        item
        for item in appointment.revisions
        if item.revision_number == appointment.current_revision_number
    )
    starts_at = _as_utc(quote.starts_at)
    ends_at = _as_utc(quote.ends_at)
    # The quoted candidates are a historical snapshot; the selected inspector's
    # active status and current allocation are checked at the time of the decision.
    location_zone = ZoneInfo(booking.location.scheduling_timezone)
    local_date = starts_at.astimezone(location_zone).date()
    if starts_at <= utc_now() or ends_at <= starts_at or (
        starts_at, ends_at
    ) not in _location_availability_slots(
        booking.location, local_date, ends_at - starts_at
    ):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="The requested time is no longer available. Choose another time.",
        )
    await _assert_booking_resources_available(
        session,
        booking,
        inspector.id,
        starts_at,
        ends_at,
        exclude_revision_id=current_revision.id,
    )

    for allocation in current_revision.allocations:
        if allocation.state != InspectionAllocationState.CONFIRMED.value:
            continue
        allocation_before = allocation.to_audit_dict()
        allocation.state = InspectionAllocationState.RELEASED.value
        await record_update(
            session,
            allocation,
            actor_id=actor_id,
            action="inspection_resource_allocation.released",
            before=allocation_before,
        )

    booking_before = booking.to_audit_dict()
    booking.scheduled_at = starts_at
    booking.scheduled_end_at = ends_at
    booking.inspector_user_id = inspector.id
    await record_update(
        session,
        booking,
        actor_id=actor_id,
        action="inspection_booking.rescheduled",
        before=booking_before,
    )
    await _reassign_draft_booking_inspections(
        session, booking, inspector_id=inspector.id, actor_id=actor_id
    )
    appointment_before = appointment.to_audit_dict()
    appointment.current_revision_number += 1
    await record_update(
        session,
        appointment,
        actor_id=actor_id,
        action="inspection_appointment.rescheduled",
        before=appointment_before,
    )
    revision = InspectionAppointmentRevision(
        appointment=appointment,
        revision_number=appointment.current_revision_number,
        starts_at=starts_at,
        ends_at=ends_at,
        **_appointment_time_snapshot(booking.location, starts_at, ends_at),
        inspector_user_id=inspector.id,
        change_reason=change.reason,
        created_by_user_id=user_id or actor_id,
    )
    session.add(revision)
    await record_create(
        session,
        revision,
        actor_id=actor_id,
        action="inspection_appointment_revision.created",
    )
    await _create_revision_allocations(
        session,
        revision,
        booking=booking,
        inspector_id=inspector.id,
        actor_id=actor_id,
    )
    change_before = change.to_audit_dict()
    change.status = InspectionChangeRequestStatus.APPLIED.value
    change.proposed_inspector_user_id = inspector.id
    change.reviewed_by_user_id = user_id or actor_id
    change.reviewed_at = utc_now()
    await record_update(
        session,
        change,
        actor_id=actor_id,
        action="inspection_booking_change.applied",
        before=change_before,
    )
    quote.consumed_at = utc_now()
    await emit_event(
        session,
        category=NotificationCategory.INSPECTION_BOOKING_RESCHEDULED,
        aggregate_type="inspection_booking",
        aggregate_id=booking.id,
        payload=_inspection_booking_event_payload(
            booking,
            asset_count=len(booking.assets),
            reason=change.reason,
        ),
    )


async def _reassign_draft_booking_inspections(
    session: AsyncSession,
    booking: InspectionBooking,
    *,
    inspector_id: str,
    actor_id: str,
) -> None:
    inspections = (
        await session.scalars(
            select(Inspection).where(
                Inspection.booking_id == booking.id,
                Inspection.status.in_(
                    [InspectionStatus.DRAFT.value, InspectionStatus.IN_PROGRESS.value]
                ),
                Inspection.deleted_at.is_(None),
            )
        )
    ).all()
    for inspection in inspections:
        if inspection.inspector_user_id == inspector_id:
            continue
        before = inspection.to_audit_dict()
        inspection.inspector_user_id = inspector_id
        await record_update(
            session,
            inspection,
            actor_id=actor_id,
            action="inspection.reassigned_from_booking",
            before=before,
        )


async def _get_visible_change_request_or_404(
    session: AsyncSession,
    change_id: str,
    principal: Principal,
) -> tuple[InspectionBooking, InspectionAppointmentChangeRequest]:
    scope = (
        select(InspectionAppointmentChangeRequest.booking_id)
        .join(InspectionAppointmentChangeRequest.booking)
        .join(InspectionBooking.customer)
        .where(
            InspectionAppointmentChangeRequest.id == change_id,
            InspectionAppointmentChangeRequest.deleted_at.is_(None),
            InspectionBooking.deleted_at.is_(None),
        )
    )
    booking_id = await session.scalar(_apply_customer_scope(scope, principal))
    if booking_id is not None:
        # The booking serialises the entire reschedule lifecycle. Load the change
        # only after the lock, so a retried decision sees the committed status.
        booking = await _get_visible_inspection_booking_or_404(
            session, booking_id, principal, lock=True
        )
        for change in booking.change_requests:
            if change.id == change_id and change.deleted_at is None:
                return booking, change
    raise HTTPException(
        status_code=status.HTTP_404_NOT_FOUND,
        detail="Inspection booking change request not found",
    )


def _inspection_booking_change_request_read(
    change: InspectionAppointmentChangeRequest,
) -> InspectionAppointmentChangeRequestRead:
    return InspectionAppointmentChangeRequestRead(
        id=change.id,
        status=change.status,
        starts_at=change.availability_quote.starts_at,
        ends_at=change.availability_quote.ends_at,
        reason=change.reason,
        emergency=change.emergency,
        created_at=change.created_at,
    )


def _appointment_read(appointment: InspectionAppointment) -> InspectionAppointmentRead:
    revision = next(
        (
            item
            for item in appointment.revisions
            if item.revision_number == appointment.current_revision_number
        ),
        None,
    )
    if revision is None:
        raise RuntimeError("Appointment is missing its current revision")
    return InspectionAppointmentRead(
        id=appointment.id,
        status=appointment.status,
        starts_at=revision.starts_at,
        ends_at=revision.ends_at,
        revision_number=revision.revision_number,
        timezone_id=revision.timezone_id,
        local_start_snapshot=revision.local_start_snapshot,
        local_end_snapshot=revision.local_end_snapshot,
        utc_offset_start=revision.utc_offset_start,
        utc_offset_end=revision.utc_offset_end,
        tzdata_version=revision.tzdata_version,
    )


def _inspection_booking_read(booking: InspectionBooking) -> InspectionBookingRead:
    return InspectionBookingRead(
        id=booking.id,
        customer=CustomerSummary(
            id=booking.customer.id,
            code=booking.customer.code,
            name=booking.customer.name,
        ),
        location=LocationSummary(
            id=booking.location.id,
            name=booking.location.name,
            address_1=booking.location.address_1,
            address_2=booking.location.address_2,
            city=booking.location.city,
            state=booking.location.state,
            country=booking.location.country,
            scheduling_timezone=booking.location.scheduling_timezone,
        ),
        assets=[
            InspectionAssetSummary(
                id=booking_asset.asset.id,
                asset_number=booking_asset.asset.asset_number,
                asset_name=booking_asset.asset.asset_name,
                tag=booking_asset.asset.tag,
                lifecycle_status=booking_asset.asset.lifecycle_status,
            )
            for booking_asset in booking.assets
            if booking_asset.deleted_at is None
            and booking_asset.asset.deleted_at is None
        ],
        scheduled_at=booking.scheduled_at,
        scheduled_end_at=booking.scheduled_end_at,
        additional_information=booking.additional_information,
        status=booking.status,
        requested_by_user_id=booking.requested_by_user_id,
        inspector_user_id=booking.inspector_user_id,
        reviewed_by_user_id=booking.reviewed_by_user_id,
        reviewed_at=booking.reviewed_at,
        rejection_reason=booking.rejection_reason,
        created_at=booking.created_at,
        appointment=(
            _appointment_read(booking.appointment)
            if booking.appointment is not None
            else None
        ),
        change_requests=[
            _inspection_booking_change_request_read(change)
            for change in booking.change_requests
        ],
    )


async def _create_booking_inspections(
    session: AsyncSession,
    booking: InspectionBooking,
    *,
    actor_id: str,
) -> None:
    for booking_asset in booking.assets:
        inspection = Inspection(
            booking=booking,
            asset=booking_asset.asset,
            inspection_type="SERVICE",
            status=InspectionStatus.DRAFT.value,
            inspector_user_id=booking.inspector_user_id,
        )
        session.add(inspection)
        await record_create(
            session,
            inspection,
            actor_id=actor_id,
            action="inspection.created_from_booking",
        )


def _certificate_read(certificate: Certificate) -> CertificateRead:
    return CertificateRead(
        id=certificate.id,
        inspection_id=certificate.inspection_id,
        asset_id=certificate.asset_id,
        number=certificate.number,
        certificate_version=certificate.certificate_version,
        issued_at=certificate.issued_at,
        valid_until=certificate.valid_until,
        pdf_object_key=certificate.pdf_object_key,
        verification_hash=certificate.verification_hash,
        public_token=certificate.public_token,
        issued_by_user_id=certificate.issued_by_user_id,
        status=certificate.status,
        asset=InspectionAssetSummary(
            id=certificate.asset.id,
            asset_number=certificate.asset.asset_number,
            asset_name=certificate.asset.asset_name,
            tag=certificate.asset.tag,
            lifecycle_status=certificate.asset.lifecycle_status,
        ),
        customer=CustomerSummary(
            id=certificate.asset.customer.id,
            code=certificate.asset.customer.code,
            name=certificate.asset.customer.name,
        ),
        product=ProductSummary(
            id=certificate.asset.product.id,
            code=certificate.asset.product.code,
            name=certificate.asset.product.name,
            category=certificate.asset.product.category,
        ),
        inspection=CertificateInspectionSummary(
            id=certificate.inspection.id,
            inspection_type=certificate.inspection.inspection_type,
            status=certificate.inspection.status,
            result=certificate.inspection.result,
            approved_at=certificate.inspection.approved_at,
        ),
    )


def _lookup_read(
    record: Any | None, *, label_attribute: str = "name"
) -> LookupRead | None:
    if record is None:
        return None
    return LookupRead(
        id=record.id,
        code=record.code,
        name=getattr(record, label_attribute),
    )


def _asset_end_read(configuration: AssetEndConfiguration | None) -> AssetEndRead | None:
    if configuration is None:
        return None
    return AssetEndRead(
        fitting=configuration.fitting,
        size=configuration.size,
        nominal_bore=_lookup_read(configuration.nominal_bore, label_attribute="label"),
        material=_lookup_read(configuration.material),
        coupling=_lookup_read(configuration.coupling),
        coupling_add_on=_lookup_read(configuration.coupling_add_on),
        attach_method=_lookup_read(configuration.attach_method),
    )


async def _asset_read_for_principal(
    session: AsyncSession, asset: Asset, principal: Principal
) -> AssetRead:
    result = _asset_read(asset)
    if not is_inspector_scoped(principal):
        return result
    inspection_ids = set((await session.scalars(
        select(Inspection.id).where(
            Inspection.asset_id == asset.id,
            Inspection.booking_id.in_(assigned_bookings(principal)),
            Inspection.deleted_at.is_(None),
        )
    )).all())
    certificate_ids = {
        certificate.id
        for certificate in asset.certificates
        if certificate.inspection_id in inspection_ids
    }
    return result.model_copy(
        update={
            "inspection_history": [
                item for item in result.inspection_history if item.id in inspection_ids
            ],
            "certificate_history": [
                item
                for item in result.certificate_history
                if item.id in certificate_ids
            ],
        }
    )


def _asset_pressure_rating(asset: Asset) -> AssetPressureRatingRead | None:
    rated = rated_pressures(asset)
    if rated is None:
        return None
    bore_id, working, test = rated
    return AssetPressureRatingRead(
        nominal_bore_id=bore_id, working_pressure_kpa=working, test_pressure_kpa=test
    )


def _asset_read(asset: Asset) -> AssetRead:
    ends = {
        configuration.end: configuration
        for configuration in asset.ends
        if configuration.deleted_at is None
    }
    return AssetRead(
        id=asset.id,
        hose_nominal_bore=_lookup_read(
            asset.hose_nominal_bore, label_attribute="label"
        ),
        asset_number=asset.asset_number,
        asset_name=asset.asset_name,
        customer_serial_no=asset.customer_serial_no,
        purchase_order_number=asset.purchase_order_number,
        tag=asset.tag,
        lifecycle_status=asset.lifecycle_status,
        manufacture_date=asset.manufacture_date,
        installation_date=asset.installation_date,
        grave_date=asset.grave_date,
        next_retest_due_at=asset.next_retest_due_at,
        condemned_at=asset.condemned_at,
        length_m=asset.length_m,
        notes=asset.notes,
        description=asset.notes,
        customer=CustomerSummary(
            id=asset.customer.id,
            code=asset.customer.code,
            name=asset.customer.name,
        ),
        product=ProductSummary(
            id=asset.product.id,
            code=asset.product.code,
            name=asset.product.name,
            category=asset.product.category,
        ),
        location=(
            LocationSummary(
                id=asset.location.id,
                name=asset.location.name,
                address_1=asset.location.address_1,
                address_2=asset.location.address_2,
                city=asset.location.city,
                state=asset.location.state,
                country=asset.location.country,
                scheduling_timezone=asset.location.scheduling_timezone,
            )
            if asset.location is not None
            else None
        ),
        retest_schedule=(
            RetestScheduleSummary(
                due_at=asset.retest_schedule.due_at,
                status=asset.retest_schedule.status,
            )
            if asset.retest_schedule is not None
            else None
        ),
        a_end=_asset_end_read(ends.get("A")),
        b_end=_asset_end_read(ends.get("B")),
        pressure_rating=_asset_pressure_rating(asset),
        inspection_history=[
            AssetInspectionHistoryRead(
                id=inspection.id,
                inspection_type=inspection.inspection_type,
                status=inspection.status,
                result=inspection.result,
                submitted_at=inspection.submitted_at,
                approved_at=inspection.approved_at,
            )
            for inspection in sorted(
                (item for item in asset.inspections if item.deleted_at is None),
                key=lambda item: item.created_at,
                reverse=True,
            )[:10]
        ],
        certificate_history=[
            AssetCertificateHistoryRead(
                id=certificate.id,
                number=certificate.number,
                certificate_version=certificate.certificate_version,
                status=certificate.status,
                issued_at=certificate.issued_at,
                valid_until=certificate.valid_until,
            )
            for certificate in sorted(
                (item for item in asset.certificates if item.deleted_at is None),
                key=lambda item: item.issued_at,
                reverse=True,
            )[:10]
        ],
    )
