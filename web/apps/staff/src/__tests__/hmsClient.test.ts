import { afterEach, describe, expect, it, vi } from "vitest";

import { configureHmsRuntimeAuth, createHmsClient } from "../api/hmsClient";
import { reportingPeriodForPreset } from "../utils/reportingPeriod";

const apiCustomer = {
  id: "cust-api-1",
  code: "NSD",
  name: "North Sea Drilling Ltd.",
  notes: "Coordinate vessel access before retests.",
  retest_enabled: true,
  default_retest_months: 12,
  locations: [
    {
      id: "loc-1",
      name: "Aberdeen Yard",
      address_1: "1 Harbour Road",
      address_2: null,
      city: "Aberdeen",
      state: null,
      country: "UK"
    }
  ],
  contacts: [
    {
      id: "contact-1",
      name: "Michael Grant",
      email: "michael.grant@example.com",
      phone: "+44 20 1000 1000",
      role: "Operations Manager",
      receives_retest_reminders: true
    }
  ],
  metrics: { asset_count: 7, in_service_count: 5 }
};

const apiProduct = {
  id: "product-api-1",
  code: "1000GY",
  name: "FUELFLEX GREEN",
  category: "Composite",
  sub_category: "Petrol & Oil",
  standard_code: "AS2683"
};

const apiStandard = {
  id: "standard-api-1",
  code: "AS2683",
  name: "AS 2683"
};

const apiAsset = {
  id: "asset-api-1",
  asset_number: "997950",
  customer_serial_no: "VOPA-SN-1",
  tag: "HMS-997950",
  lifecycle_status: "OVERDUE",
  manufacture_date: "2023-05-02",
  next_retest_due_at: "2023-11-02",
  condemned_at: null,
  length_m: "6.100",
  notes: "Stored in Bay 3 for scheduled retest.",
  customer: {
    id: "cust-api-1",
    code: "VOPA",
    name: "Vopak"
  },
  product: {
    id: "product-api-1",
    code: "1000GY",
    name: "FUELFLEX GREEN",
    category: "Composite"
  },
  location: {
    id: "loc-api-1",
    name: "Site A",
    address_1: "1 Friendship Road",
    address_2: "Bay 3",
    city: "Port Botany",
    state: "NSW",
    country: "AU"
  },
  retest_schedule: {
    due_at: "2023-11-02",
    status: "OVERDUE"
  },
  a_end: {
    fitting: "Camlock M",
    size: "2 inch"
  },
  b_end: {
    fitting: "Flange W",
    size: "2 inch"
  },
  inspection_history: [
    {
      id: "inspection-history-1",
      inspection_type: "PRESSURE_TEST",
      status: "APPROVED",
      result: "PASS",
      submitted_at: "2026-06-29T10:00:00Z",
      approved_at: "2026-06-29T11:00:00Z"
    }
  ],
  certificate_history: [
    {
      id: "certificate-history-1",
      number: "CERT-997950-1",
      certificate_version: 1,
      status: "ACTIVE",
      issued_at: "2026-06-29T12:00:00Z",
      valid_until: "2027-06-29"
    }
  ]
};

const apiInspection = {
  id: "inspection-api-1",
  asset_id: "asset-api-1",
  inspection_type: "SERVICE",
  status: "DRAFT",
  result: "REVIEW",
  inspector_user_id: "inspector-1",
  reviewer_user_id: null,
  submitted_at: null,
  approved_at: null,
  rejected_at: null,
  asset: {
    id: "asset-api-1",
    asset_number: "997950",
    tag: "HMS-997950",
    lifecycle_status: "OVERDUE"
  },
  customer: {
    id: "cust-api-1",
    code: "VOPA",
    name: "Vopak"
  },
  product: {
    id: "product-api-1",
    code: "1000GY",
    name: "FUELFLEX GREEN",
    category: "Composite"
  },
  pressure_test: {
    id: "pressure-api-1",
    applied_pressure_kpa: 1750,
    hold_time_seconds: 360,
    passed: true,
    measurements: {
      leak: "none",
      visual: "ok"
    }
  }
};

const apiInspectionBooking = {
  id: "booking-api-1",
  customer: {
    id: "cust-api-1",
    code: "VOPA",
    name: "Vopak"
  },
  location: {
    id: "loc-api-1",
    name: "Site A",
    address_1: "1 Friendship Road",
    address_2: "Bay 3",
    city: "Port Botany",
    state: "NSW",
    country: "AU"
  },
  assets: [
    {
      id: "asset-api-1",
      asset_number: "997950",
      tag: "HMS-997950",
      lifecycle_status: "OVERDUE"
    }
  ],
  scheduled_at: "2026-10-02T10:30:00Z",
  additional_information: "Access via gate three.",
  status: "PENDING_APPROVAL",
  requested_by_user_id: "customer-user-1",
  inspector_user_id: null,
  reviewed_by_user_id: null,
  reviewed_at: null,
  rejection_reason: null,
  created_at: "2026-09-08T10:00:00Z"
};

const apiInspectionBookingChangeRequest = {
  id: "change-api-1",
  status: "PENDING_CUSTOMER_CONFIRMATION" as const,
  starts_at: "2026-10-03T10:30:00Z",
  ends_at: "2026-10-03T11:30:00Z",
  reason: "Customer requested an earlier appointment.",
  emergency: false,
  created_at: "2026-09-08T11:00:00Z"
};

const apiCertificate = {
  id: "certificate-api-1",
  inspection_id: "inspection-api-1",
  asset_id: "asset-api-1",
  number: "CERT-997950-1",
  certificate_version: 1,
  issued_at: "2026-06-29T12:00:00Z",
  valid_until: "2027-06-29",
  pdf_object_key: "certificates/CERT-997950-1.pdf",
  verification_hash: "hash-997950-1",
  public_token: "public-token-997950-1",
  issued_by_user_id: "staff-ui-dev",
  status: "ISSUED",
  asset: {
    id: "asset-api-1",
    asset_number: "997950",
    tag: "HMS-997950",
    lifecycle_status: "OVERDUE"
  },
  customer: {
    id: "cust-api-1",
    code: "VOPA",
    name: "Vopak"
  },
  product: {
    id: "product-api-1",
    code: "1000GY",
    name: "FUELFLEX GREEN",
    category: "Composite"
  },
  inspection: {
    id: "inspection-api-1",
    inspection_type: "SERVICE",
    status: "APPROVED",
    result: "PASS",
    approved_at: "2026-06-29T11:00:00Z"
  }
};

const apiRetestSchedule = {
  id: "retest-api-1",
  asset_id: "asset-api-1",
  customer_id: "cust-api-1",
  due_at: "2026-07-15",
  status: "OVERDUE",
  reminder_interval_days: 30,
  escalation_interval_days: 7,
  last_reminded_at: null,
  escalated_at: null,
  asset: {
    id: "asset-api-1",
    asset_number: "997950",
    tag: "HMS-997950",
    lifecycle_status: "OVERDUE"
  },
  customer: {
    id: "cust-api-1",
    code: "VOPA",
    name: "Vopak"
  },
  product: {
    id: "product-api-1",
    code: "1000GY",
    name: "FUELFLEX GREEN",
    category: "Composite"
  }
};

const apiAdminUser = {
  id: "user-api-1",
  oidc_subject: "staff-ui-dev",
  email: "staff@example.com",
  first_name: "Alex",
  last_name: "Williams",
  role: "HMS_ADMIN",
  customer_id: null,
  account_status: "ACTIVE",
  must_change_password: false,
  mfa_enabled: true,
  locked_until: null,
  last_login_at: "2026-07-07T02:00:00Z",
  created_at: "2026-07-07T00:00:00Z",
  updated_at: "2026-07-07T00:00:00Z"
};

const apiDevice = {
  device_id: "field-tablet-01",
  user_id: "inspector-1",
  platform: "ios",
  app_version: "26.4.1",
  last_sync_at: "2026-07-07T01:30:00Z",
  offline_window_days: 7,
  revoked: false
};

const apiAuditEvent = {
  sequence: 42,
  actor_id: "staff-ui-dev",
  action: "user.created",
  entity: "User",
  entity_id: "user-api-1",
  before: null,
  after: { email: "staff@example.com" },
  timestamp: "2026-07-07T01:35:00Z",
  hash: "audit-hash-42"
};

const apiAuthSession = {
  user_id: "inspector-1",
  roles: ["INSPECTOR"],
  permissions: ["customer:read", "asset:read", "inspection:write"],
  customer_ids: [],
  auth_mode: "bearer"
};

function okJson(body: unknown, headers: Record<string, string> = {}) {
  return {
    ok: true,
    status: 200,
    headers: new Headers(headers),
    json: async () => body
  };
}

function noContent(headers: Record<string, string> = {}) {
  return {
    ok: true,
    status: 204,
    headers: new Headers(headers),
    json: async () => undefined
  };
}

describe("hmsClient", () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("uses runtime bearer auth and retries a protected request once after refresh", async () => {
    let accessToken = "expired-access-token";
    const refreshAccessToken = vi.fn(async () => {
      accessToken = "fresh-access-token";
      return accessToken;
    });
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce({
        ok: false,
        status: 401,
        headers: new Headers(),
        json: async () => ({ detail: "Expired access token" })
      })
      .mockResolvedValueOnce(
        okJson({ total: 1, limit: 50, offset: 0, items: [apiCustomer] })
      );
    const clearRuntimeAuth = configureHmsRuntimeAuth({
      getAccessToken: () => accessToken,
      refreshAccessToken,
      onAuthFailure: vi.fn()
    });

    try {
      const result = await createHmsClient({ fetcher: fetchMock }).listCustomers();

      expect(result.items).toHaveLength(1);
      expect(refreshAccessToken).toHaveBeenCalledTimes(1);
      expect(fetchMock).toHaveBeenCalledTimes(2);
      expect((fetchMock.mock.calls[0][1]?.headers as Record<string, string>).authorization)
        .toBe("Bearer expired-access-token");
      expect((fetchMock.mock.calls[1][1]?.headers as Record<string, string>).authorization)
        .toBe("Bearer fresh-access-token");
    } finally {
      clearRuntimeAuth();
    }
  });

  it("does not synthesize mock records after an authenticated request fails", async () => {
    const clearRuntimeAuth = configureHmsRuntimeAuth({
      getAccessToken: () => "staff-access-token",
      refreshAccessToken: vi.fn().mockRejectedValue(new Error("No refresh session")),
      onAuthFailure: vi.fn()
    });

    try {
      await expect(
        createHmsClient({
          fetcher: vi.fn().mockRejectedValue(new TypeError("Network unavailable"))
        }).listAssets()
      ).rejects.toThrow("Network unavailable");
    } finally {
      clearRuntimeAuth();
    }
  });

  it("sends HMS identity headers and maps customer list responses", async () => {
    const fetchMock = vi.fn().mockResolvedValue(
      okJson(
        {
          total: 1,
          limit: 50,
          offset: 0,
          items: [apiCustomer]
        },
        { ETag: '"customers-1"' }
      )
    );

    const client = createHmsClient({ fetcher: fetchMock, baseUrl: "" });
    const result = await client.listCustomers("north");

    expect(fetchMock).toHaveBeenCalledWith(
      "/api/v1/customers?limit=50&offset=0&search=north",
      expect.objectContaining({
        headers: expect.objectContaining({
          "x-hms-user-id": "staff-ui-dev",
          "x-hms-roles": "HMS_ADMIN,INSPECTOR,REVIEWER"
        })
      })
    );
    expect(result.etag).toBe('"customers-1"');
    expect(result.items[0]).toMatchObject({
      id: "cust-api-1",
      code: "NSD",
      name: "North Sea Drilling Ltd.",
      notes: "Coordinate vessel access before retests.",
      locations: expect.arrayContaining([
        expect.objectContaining({ name: "Aberdeen Yard" })
      ])
    });
  });

  it("loads every page of assets rather than only the first 50", async () => {
    const page = (offset: number, count: number) => ({
      total: 250,
      limit: 100,
      offset,
      items: Array.from({ length: count }, (_, i) => ({ ...apiAsset, id: `asset-${offset + i}` }))
    });
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = new URL(String(input), "http://x");
      expect(url.searchParams.get("limit")).toBe("100");
      const offset = Number(url.searchParams.get("offset"));
      return okJson(page(offset, Math.min(100, 250 - offset)));
    });
    const client = createHmsClient({ fetcher: fetchMock as unknown as typeof fetch, baseUrl: "" });
    const result = await client.listAllAssets({ sort: "asset_number" });

    expect(fetchMock).toHaveBeenCalledTimes(3);
    expect(result.items).toHaveLength(250);
    expect(new Set(result.items.map((asset) => asset.id)).size).toBe(250);
  });

  it("takes the asset counts from the API and reports unavailable metrics as null, not zero", async () => {
    const fetchMock = vi.fn().mockResolvedValue(
      okJson({ total: 1, limit: 50, offset: 0, items: [apiCustomer] })
    );
    const client = createHmsClient({ fetcher: fetchMock, baseUrl: "" });
    const metrics = (await client.listCustomers()).items[0].metrics;

    expect(metrics.assetCount).toBe(7);
    expect(metrics.inServiceCount).toBe(5);
    expect(metrics.inspectionDueCount).toBeNull();
    expect(metrics.certificateValidPercent).toBeNull();
    expect(metrics.inspectionDueLabel).toBe("Not available");
    expect(metrics.certificateStatusLabel).toBe("Not available");
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it("passes a selected reporting period to dashboard and analytics endpoints", async () => {
    const requestUrl = (input: RequestInfo | URL) =>
      typeof input === "string" ? input : input instanceof URL ? input.href : input.url;
    const fetchMock = vi.fn((input: RequestInfo | URL): Promise<Response> => {
      const url = requestUrl(input);
      const path = new URL(url, "http://test").pathname;
      const payload = path === "/api/v1/dashboard"
        ? {
            as_of: "2026-09-18T12:00:00Z",
            timezone: "Australia/Sydney",
            total_assets: 0,
            total_customers: 0,
            in_service_assets: 0,
            fleet_status: { on_track: 0, due_soon: 0, overdue: 0, suspended: 0, unscheduled: 0, total: 0, on_track_percent: null },
            due_soon_assets: 0,
            overdue_assets: 0,
            overdue_schedules: 0,
            overdue_escalated: 0,
            escalation_eligible_total: 0,
            escalated_today: 0,
            awaiting_review_inspections: 0,
            overdue_total: 0,
            overdue_limit: 5,
            overdue_offset: 0,
            overdue_retests: [],
            due_this_week: [],
            awaiting_review: []
          }
        : {
            generated_at: "2026-09-18T12:00:00Z",
            as_of: "2026-09-18T12:00:00Z",
            timezone: "Australia/Sydney",
            total_assets: 0,
            in_service_assets: 0,
            due_soon_assets: 0,
            overdue_assets: 0,
            awaiting_review_inspections: 0,
            fleet_status: { on_track: 0, due_soon: 0, overdue: 0, suspended: 0, unscheduled: 0, total: 0, on_track_percent: null },
            fleet_posture: { clear: 0, due_soon: 0, overdue: 0 },
            certificate_coverage: {
              eligible_assets: 0,
              covered_assets: 0,
              unverified_assets: 0,
              expired_assets: 0,
              missing_assets: 0,
              expiring_assets: 0,
              coverage_percent: 0,
              issued: 0,
              expiring_soon: 0,
              expired: 0,
              issued_in_period: 0
            },
            customer_risk: [],
            inspection_outcomes: []
          };
      return Promise.resolve(new Response(JSON.stringify(payload), { status: 200 }));
    });
    const period = reportingPeriodForPreset("last_hour", new Date("2026-09-18T12:00:00Z"));
    const client = createHmsClient({ fetcher: fetchMock, baseUrl: "" });

    await client.getDashboard(5, 0, period);
    await client.getAnalyticsOverview(period);

    for (const [url] of fetchMock.mock.calls) {
      const params = new URL(requestUrl(url), "http://test").searchParams;
      expect(params.get("start_at")).toBe(period.startAt);
      expect(params.get("end_at")).toBe(period.endAt);
    }
  });

  it("uses bearer authorization without dev identity headers", async () => {
    const fetchMock = vi.fn().mockResolvedValue(
      okJson({
        total: 1,
        limit: 50,
        offset: 0,
        items: [apiCustomer]
      })
    );

    const client = createHmsClient({
      fetcher: fetchMock,
      baseUrl: "",
      identity: { accessToken: "staff-access-token" }
    });
    await client.listCustomers();

    const headers = fetchMock.mock.calls[0][1]?.headers as Record<string, string>;
    expect(headers.authorization).toBe("Bearer staff-access-token");
    expect(headers["x-hms-user-id"]).toBeUndefined();
    expect(headers["x-hms-roles"]).toBeUndefined();
  });

  it("maps the authenticated staff session", async () => {
    const fetchMock = vi.fn().mockResolvedValue(okJson(apiAuthSession));
    const client = createHmsClient({
      fetcher: fetchMock,
      baseUrl: "",
      identity: { accessToken: "staff-access-token" }
    });

    const session = await client.getAuthSession();

    expect(fetchMock).toHaveBeenCalledWith(
      "/api/v1/auth/me",
      expect.objectContaining({
        headers: expect.objectContaining({
          authorization: "Bearer staff-access-token"
        })
      })
    );
    expect(session).toMatchObject({
      userId: "inspector-1",
      roles: ["INSPECTOR"],
      permissions: ["customer:read", "asset:read", "inspection:write"],
      authMode: "bearer"
    });
  });

  it("maps product, asset, and reference-data list responses", async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(
        okJson(
          {
            total: 1,
            limit: 50,
            offset: 0,
            items: [apiProduct]
          },
          { ETag: '"products-1"' }
        )
      )
      .mockResolvedValueOnce(
        okJson(
          {
            total: 1,
            limit: 50,
            offset: 0,
            items: [apiAsset]
          },
          { ETag: '"assets-1"' }
        )
      )
      .mockResolvedValueOnce(
        okJson(
          {
            items: [apiStandard]
          },
          { ETag: '"standards-1"' }
        )
      );

    const client = createHmsClient({ fetcher: fetchMock, baseUrl: "" });
    const products = await client.listProducts({
      standardCode: "AS2683",
      enabled: true,
      search: "fuel",
      sort: "-code"
    });
    const assets = await client.listAssets({
      status: "OVERDUE",
      productId: "product-api-1",
      locationId: "location-api-1",
      dueFrom: "2023-11-01",
      dueTo: "2023-11-30",
      sort: "asset_number"
    });
    const standards = await client.listReferenceCatalog("standards");

    expect(fetchMock).toHaveBeenNthCalledWith(
      1,
      "/api/v1/products?limit=50&offset=0&standard_code=AS2683&enabled=true&search=fuel&sort=-code",
      expect.any(Object)
    );
    expect(fetchMock).toHaveBeenNthCalledWith(
      2,
      "/api/v1/assets?limit=50&offset=0&status=OVERDUE&product_id=product-api-1&location_id=location-api-1&due_from=2023-11-01&due_to=2023-11-30&sort=asset_number",
      expect.any(Object)
    );
    expect(fetchMock).toHaveBeenNthCalledWith(
      3,
      "/api/v1/reference/catalog/standards",
      expect.any(Object)
    );
    expect(products.etag).toBe('"products-1"');
    expect(products.items[0]).toMatchObject({
      id: "product-api-1",
      code: "1000GY",
      subCategory: "Petrol & Oil",
      standardCode: "AS2683"
    });
    expect(assets.etag).toBe('"assets-1"');
    expect(assets.items[0]).toMatchObject({
      id: "asset-api-1",
      assetNumber: "997950",
      lifecycleStatus: "OVERDUE",
      notes: "Stored in Bay 3 for scheduled retest.",
      inspectionHistory: [expect.objectContaining({ inspectionType: "PRESSURE_TEST" })],
      certificateHistory: [expect.objectContaining({ number: "CERT-997950-1" })],
      customer: expect.objectContaining({ code: "VOPA" }),
      product: expect.objectContaining({ code: "1000GY" }),
      retestSchedule: expect.objectContaining({ status: "OVERDUE" })
    });
    expect(standards.etag).toBe('"standards-1"');
    expect(standards.items[0]).toEqual({
      id: "standard-api-1",
      code: "AS2683",
      name: "AS 2683",
      enabled: true,
      etag: '"standards-1"'
    });
  });

  it("reads the deletion check as camelCase with the blocking records", async () => {
    const fetchMock = vi.fn().mockResolvedValueOnce(
      new Response(
        JSON.stringify({
          can_delete: false, archived: false, blockers: [{ kind: "assets", label: "assets", count: 3, records: [{ id: "a1", name: "A-1" }] }],
          customer_name: "Vopak", customer_code: "VOPA", version: 2, fingerprint: "fp", retention_years: 7, deletion_enabled: false,
          impact: { total_records: 4, items: [{ kind: "assets", label: "Assets", count: 4 }], evidence_files: 1 }
        }),
        { status: 200, headers: { "content-type": "application/json" } }
      )
    );
    const client = createHmsClient({ fetcher: fetchMock, baseUrl: "" });

    await expect(client.getCustomerDeletionCheck("cust-1")).resolves.toEqual({
      canDelete: false,
      archived: false,
      blockers: [{ kind: "assets", label: "assets", count: 3, records: [{ id: "a1", name: "A-1" }] }],
      customerName: "Vopak", customerCode: "VOPA", totalRecords: 4, items: [{ kind: "assets", label: "Assets", count: 4 }],
      evidenceFiles: 1, fingerprint: "fp", retentionYears: 7, deletionEnabled: false
    });
    expect(fetchMock).toHaveBeenCalledWith("/api/v1/customers/cust-1/deletion-check", expect.anything());
  });

  it("reads inspector availability as camelCase for one booking and one inspector", async () => {
    const fetchMock = vi.fn().mockResolvedValueOnce(
      new Response(
        JSON.stringify({ booking_id: "bk-1", eligible: true, blocked_reason: null, available: false, reason: "inspector_busy", suggested_inspector_ids: ["i-3"] }),
        { status: 200, headers: { "content-type": "application/json" } }
      )
    );
    const client = createHmsClient({ fetcher: fetchMock, baseUrl: "" });

    await expect(client.getInspectorAvailability("bk-1", "i-2")).resolves.toEqual({
      eligible: true, blockedReason: null, available: false, reason: "inspector_busy", suggestedInspectorIds: ["i-3"]
    });
    expect(fetchMock).toHaveBeenCalledWith("/api/v1/inspection-bookings/bk-1/inspector-availability?inspector_user_id=i-2", expect.anything());
  });

  it("deletes core records with DELETE and optional If-Match headers; archive is a separate POST", async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(noContent())
      .mockResolvedValueOnce(noContent())
      .mockResolvedValueOnce(noContent());

    const client = createHmsClient({ fetcher: fetchMock, baseUrl: "" });
    await client.deleteProduct("product-api-1", '"3"');
    await client.deleteAsset("asset-api-1", '"4"');
    await client.deleteReferenceCatalogItem("standards", "standard-api-1", '"5"');

    expect(fetchMock).toHaveBeenNthCalledWith(
      1,
      "/api/v1/products/product-api-1",
      expect.objectContaining({
        method: "DELETE",
        headers: expect.objectContaining({ "If-Match": '"3"' })
      })
    );
    expect(fetchMock).toHaveBeenNthCalledWith(
      2,
      "/api/v1/assets/asset-api-1",
      expect.objectContaining({
        method: "DELETE",
        headers: expect.objectContaining({ "If-Match": '"4"' })
      })
    );
    expect(fetchMock).toHaveBeenNthCalledWith(
      3,
      "/api/v1/reference/catalog/standards/standard-api-1",
      expect.objectContaining({
        method: "DELETE",
        headers: expect.objectContaining({ "If-Match": '"5"' })
      })
    );
  });

  it("treats a deletion check without deletion_enabled as deletion not enabled", async () => {
    const fetchMock = vi.fn().mockResolvedValueOnce(
      new Response(
        JSON.stringify({
          can_delete: true, archived: false, blockers: [], customer_name: "Vopak", customer_code: "VOPA", version: 2,
          fingerprint: "fp", retention_years: 7, impact: { total_records: 0, items: [], evidence_files: 0 }
        }),
        { status: 200, headers: { "content-type": "application/json" } }
      )
    );
    const client = createHmsClient({ fetcher: fetchMock, baseUrl: "" });

    await expect(client.getCustomerDeletionCheck("cust-1")).resolves.toMatchObject({ canDelete: true, deletionEnabled: false });
  });

  it("deletes a customer with history through a POST carrying the name, fingerprint, If-Match and Idempotency-Key", async () => {
    const fetchMock = vi.fn().mockResolvedValueOnce(
      okJson({
        id: "b1", deletion_number: "DEL-2026-000001", status: "completed", customer_id: "c1", customer_code: "SMG",
        customer_name: "Summit", actor_name: "Sam", reason: null, created_at: "2026-11-10T01:00:00Z", total_records: 3,
        record_counts: [{ kind: "assets", label: "Assets", count: 3 }], evidence_files: 0, manifest_sha256: "x", retention_until: "2033-11-10"
      })
    );
    const client = createHmsClient({ fetcher: fetchMock, baseUrl: "" });
    const result = await client.deleteCustomer("c1", { confirmName: "Summit", fingerprint: "fp", etag: '"2"', idempotencyKey: "key-12345678" });

    expect(fetchMock).toHaveBeenCalledWith(
      "/api/v1/customers/c1/delete-with-history",
      expect.objectContaining({
        method: "POST",
        headers: expect.objectContaining({ "If-Match": '"2"', "Idempotency-Key": "key-12345678" }),
        body: expect.stringContaining('"confirm_name":"Summit"')
      })
    );
    expect(result.deletionNumber).toBe("DEL-2026-000001");
  });

  it("manages category-scoped reference catalog values", async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(
        okJson(
          { items: [{ id: "material-api-1", code: "COMPOSITE", name: "Composite" }] },
          { ETag: '"materials-1"' }
        )
      )
      .mockResolvedValueOnce(
        okJson({ id: "material-api-2", code: "CARBON_STEEL", name: "Carbon steel" })
      )
      .mockResolvedValueOnce(
        okJson(
          { id: "material-api-2", code: "CARBON_STEEL", name: "Carbon steel alloy" },
          { ETag: '"materials-2"' }
        )
      )
      .mockResolvedValueOnce(noContent());

    const client = createHmsClient({ fetcher: fetchMock, baseUrl: "" });
    const materials = await client.listReferenceCatalog("materials");
    await client.createReferenceCatalogItem("materials", {
      code: "carbon_steel",
      name: "Carbon steel"
    });
    await client.updateReferenceCatalogItem(
      "materials",
      "material-api-2",
      { code: "CARBON_STEEL", name: "Carbon steel alloy" },
      '"materials-1"'
    );
    await client.deleteReferenceCatalogItem(
      "materials",
      "material-api-2",
      '"materials-2"'
    );

    expect(materials.items).toEqual([
      { id: "material-api-1", code: "COMPOSITE", name: "Composite", enabled: true, etag: '"materials-1"' }
    ]);
    expect(fetchMock).toHaveBeenNthCalledWith(
      1,
      "/api/v1/reference/catalog/materials",
      expect.any(Object)
    );
    expect(fetchMock).toHaveBeenNthCalledWith(
      2,
      "/api/v1/reference/catalog/materials",
      expect.objectContaining({ method: "POST" })
    );
    expect(fetchMock).toHaveBeenNthCalledWith(
      3,
      "/api/v1/reference/catalog/materials/material-api-2",
      expect.objectContaining({
        method: "PATCH",
        headers: expect.objectContaining({ "If-Match": '"materials-1"' })
      })
    );
    expect(fetchMock).toHaveBeenNthCalledWith(
      4,
      "/api/v1/reference/catalog/materials/material-api-2",
      expect.objectContaining({
        method: "DELETE",
        headers: expect.objectContaining({ "If-Match": '"materials-2"' })
      })
    );
  });

  it("sends additional locations in the same create request, after the first", async () => {
    const fetchMock = vi.fn().mockResolvedValue(okJson(apiCustomer));
    const client = createHmsClient({ fetcher: fetchMock, baseUrl: "" });
    const location = (name: string) => ({
      name, address1: "", address2: "", city: "", state: "", country: "", siteContactName: "", siteContactMobile: "", siteContactEmail: "",
      contacts: [], ppeRequirements: [], additionalRequirements: [], schedulingTimezone: "Australia/Sydney",
      schedulingOpenTime: "08:00", schedulingCloseTime: "17:00", schedulingWeekdays: [0, 1, 2, 3, 4], schedulingBlackoutDates: []
    });
    await client.createCustomer({ name: "Summit", notes: "", firstLocation: location("First"), additionalLocations: [location("Second"), location("Third")] });

    expect(fetchMock).toHaveBeenCalledTimes(1);
    const body = JSON.parse(fetchMock.mock.calls[0][1].body as string);
    expect(body.locations.map((entry: { name: string }) => entry.name)).toEqual(["First", "Second", "Third"]);
  });

  it("sends location-specific contacts and requirements in create payloads", async () => {
    const fetchMock = vi.fn().mockResolvedValue(
      okJson({
        ...apiCustomer,
        code: "SUM",
        name: "Summit Marine Group",
        locations: [{
          ...apiCustomer.locations[0],
          ppe_requirements: ["High Vis", "Safety Boots"],
          additional_requirements: ["2-way radio"]
        }]
      })
    );

    const client = createHmsClient({ fetcher: fetchMock, baseUrl: "" });
    const created = await client.createCustomer({
      name: "Summit Marine Group",
      notes: "Coordinate access with the terminal team.",
      firstLocation: {
        name: "Newcastle operations yard",
        address1: "1 Wharf Rd",
        address2: "",
        city: "Newcastle",
        state: "NSW",
        country: "Australia",
        siteContactName: "",
        siteContactMobile: "",
        siteContactEmail: "",
        contacts: [{ name: "Alex Nguyen", role: "Supervisor", phone: "+61 412 345 678", email: "alex.nguyen@example.test" }],
        ppeRequirements: ["High Vis", "Safety Boots"],
        additionalRequirements: ["2-way radio"],
        schedulingTimezone: "Australia/Sydney",
        schedulingOpenTime: "07:00",
        schedulingCloseTime: "15:30",
        schedulingWeekdays: [0, 1, 2],
        schedulingBlackoutDates: ["2026-12-25"]
      }
    });

    expect(fetchMock).toHaveBeenCalledWith(
      "/api/v1/customers",
      expect.objectContaining({
        method: "POST",
        body: JSON.stringify({
          name: "Summit Marine Group",
          notes: "Coordinate access with the terminal team.",
          locations: [
            {
              name: "Newcastle operations yard",
              address_1: "1 Wharf Rd",
              address_2: null,
              city: "Newcastle",
              state: "NSW",
              country: "Australia",
              site_contact_name: "Alex Nguyen",
              site_contact_mobile: "+61 412 345 678",
              site_contact_email: "alex.nguyen@example.test",
              ppe_requirements: ["High Vis", "Safety Boots"],
              additional_requirements: ["2-way radio"],
              scheduling_timezone: "Australia/Sydney",
              scheduling_open_time: "07:00",
              scheduling_close_time: "15:30",
              scheduling_weekdays: [0, 1, 2],
              scheduling_blackout_dates: ["2026-12-25"],
              notes: null,
              contacts: [{ name: "Alex Nguyen", role: "Supervisor", phone: "+61 412 345 678", email: "alex.nguyen@example.test" }]
            }
          ]
        })
      })
    );
    expect(created.locations[0].ppeRequirements).toEqual(["High Vis", "Safety Boots"]);
  });

  it("updates the customer profile with its current ETag", async () => {
    const fetchMock = vi.fn().mockResolvedValue(
      okJson({
        ...apiCustomer,
        name: "Summit Marine Services",
        locations: [{
          ...apiCustomer.locations[0],
          ppe_requirements: ["Hard Hat"],
          additional_requirements: ["Vehicle Site Approval"]
        }]
      }, { ETag: '"4"' })
    );
    const client = createHmsClient({ fetcher: fetchMock, baseUrl: "" });

    await client.updateCustomer("customer-api-1", {
      name: "Summit Marine Services",
      notes: "Confirm the annual service window."
    }, '"3"');

    expect(fetchMock).toHaveBeenCalledWith(
      "/api/v1/customers/customer-api-1",
      expect.objectContaining({
        method: "PATCH",
        headers: expect.objectContaining({ "If-Match": '"3"' }),
        body: JSON.stringify({
          name: "Summit Marine Services",
          notes: "Confirm the annual service window."
        })
      })
    );
  });

  it("archives and restores a customer with POST, which is not a delete", async () => {
    const fetchMock = vi.fn().mockResolvedValue(okJson({ ...apiCustomer, status: "ARCHIVED", archived_at: "2026-11-02T00:00:00Z" }));
    const client = createHmsClient({ fetcher: fetchMock, baseUrl: "" });

    const archived = await client.archiveCustomer("customer-api-1");
    await client.restoreCustomer("customer-api-1");

    expect(fetchMock).toHaveBeenNthCalledWith(1, "/api/v1/customers/customer-api-1/archive", expect.objectContaining({ method: "POST" }));
    expect(fetchMock).toHaveBeenNthCalledWith(2, "/api/v1/customers/customer-api-1/restore", expect.objectContaining({ method: "POST" }));
    expect(archived.status).toBe("Archived");
  });

  it("manages locations and contacts on their own endpoints", async () => {
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(okJson(apiCustomer.locations[0]))
      .mockResolvedValueOnce(okJson(apiCustomer.locations[0]))
      .mockResolvedValueOnce(noContent())
      .mockResolvedValueOnce(okJson({ id: "contact-1", name: "Sam", email: null, phone: null, role: null, receives_retest_reminders: false }))
      .mockResolvedValueOnce(noContent());
    const client = createHmsClient({ fetcher: fetchMock, baseUrl: "" });
    const location = {
      name: "Dock", address1: "", address2: "", city: "", state: "", country: "", siteContactName: "",
      siteContactMobile: "", siteContactEmail: "", ppeRequirements: [], additionalRequirements: [],
      schedulingTimezone: "Australia/Perth", schedulingOpenTime: "06:00", schedulingCloseTime: "14:00",
      schedulingWeekdays: [0], schedulingBlackoutDates: []
    };

    await client.createCustomerLocation("c1", location);
    await client.updateCustomerLocation("c1", "l1", location);
    await client.deleteCustomerLocation("c1", "l1");
    await client.createCustomerContact("c1", { name: "Sam", email: "", phone: "", role: "", receivesRetestReminders: false });
    await client.deleteCustomerContact("c1", "contact-1");

    expect(fetchMock).toHaveBeenNthCalledWith(1, "/api/v1/customers/c1/locations", expect.objectContaining({ method: "POST" }));
    expect(JSON.parse(fetchMock.mock.calls[0][1].body)).toMatchObject({ scheduling_timezone: "Australia/Perth", scheduling_open_time: "06:00" });
    expect(fetchMock).toHaveBeenNthCalledWith(2, "/api/v1/customers/c1/locations/l1", expect.objectContaining({ method: "PATCH" }));
    expect(fetchMock).toHaveBeenNthCalledWith(3, "/api/v1/customers/c1/locations/l1", expect.objectContaining({ method: "DELETE" }));
    expect(fetchMock).toHaveBeenNthCalledWith(4, "/api/v1/customers/c1/contacts", expect.objectContaining({ method: "POST" }));
    expect(JSON.parse(fetchMock.mock.calls[3][1].body)).toMatchObject({ receives_retest_reminders: false });
    expect(fetchMock).toHaveBeenNthCalledWith(5, "/api/v1/customers/c1/contacts/contact-1", expect.objectContaining({ method: "DELETE" }));
  });

  it("keeps a product's standard when other fields are edited and disables with PATCH enabled", async () => {
    const apiProduct = { id: "p1", code: "HOSE", name: "Hose", category: "Fuel", sub_category: null, standard_id: "std-1", standard_code: "AS2683", enabled: true };
    const fetchMock = vi.fn().mockResolvedValue(okJson(apiProduct));
    const client = createHmsClient({ fetcher: fetchMock, baseUrl: "" });

    const product = await client.createProduct({ code: "HOSE", name: "Hose", category: "Fuel", subCategory: null, standardId: "std-1" });
    await client.updateProduct("p1", { code: "HOSE", name: "Hose renamed", category: "Fuel", subCategory: null, standardId: product.standardId }, '"1"');
    await client.setProductEnabled("p1", false, '"2"');

    expect(product.standardId).toBe("std-1");
    expect(JSON.parse(fetchMock.mock.calls[1][1].body).standard_id).toBe("std-1");
    expect(JSON.parse(fetchMock.mock.calls[2][1].body)).toEqual({ enabled: false });
  });

  it("sends the asset profile and end configuration payload", async () => {
    const fetchMock = vi.fn().mockResolvedValue(
      okJson({
        ...apiAsset,
        asset_name: "Bay transfer hose",
        customer_serial_no: "SER-E2E-001",
        purchase_order_number: "PO-E2E-001",
        installation_date: "2026-01-15",
        grave_date: "2031-01-15",
        next_retest_due_at: "2026-09-15",
        notes: "Install after pressure test approval.",
        retest_schedule: {
          due_at: "2026-09-15",
          status: "UPCOMING"
        },
        a_end: {
          fitting: null,
          size: null,
          material: { id: "material-api-1", code: "COMPOSITE", name: "Composite" },
          nominal_bore: { id: "bore-api-1", code: "2IN", name: "2 inch" },
          coupling: { id: "coupling-api-1", code: "CAMLOCK", name: "Camlock" },
          coupling_add_on: null,
          attach_method: { id: "attach-api-1", code: "CRIMP", name: "Crimp" }
        },
        b_end: {
          fitting: null,
          size: null,
          material: { id: "material-api-1", code: "COMPOSITE", name: "Composite" },
          nominal_bore: { id: "bore-api-1", code: "2IN", name: "2 inch" },
          coupling: { id: "coupling-api-1", code: "CAMLOCK", name: "Camlock" },
          coupling_add_on: null,
          attach_method: { id: "attach-api-1", code: "CRIMP", name: "Crimp" }
        }
      })
    );

    const client = createHmsClient({ fetcher: fetchMock, baseUrl: "" });
    const created = await client.createAsset({
      customerId: "cust-api-1",
      locationId: "loc-1",
      productId: "product-api-1",
      assetName: "Bay transfer hose",
      serialNumber: "SER-E2E-001",
      tag: "  TAG-E2E-001  ",
      notes: "Install after pressure test approval.",
      purchaseOrderNumber: "PO-E2E-001",
      installationDate: "2026-01-15",
      graveDate: "2031-01-15",
      nextInspectionDate: "2026-09-15",
      lengthM: "6.100",
      aEnd: {
        fitting: "",
        size: "",
        nominalBore: { id: "bore-api-1", code: "2IN", name: "2 inch" },
        material: { id: "material-api-1", code: "COMPOSITE", name: "Composite" },
        coupling: { id: "coupling-api-1", code: "CAMLOCK", name: "Camlock" },
        couplingAddOn: null,
        attachMethod: { id: "attach-api-1", code: "CRIMP", name: "Crimp" }
      },
      bEnd: {
        fitting: "",
        size: "",
        nominalBore: { id: "bore-api-2", code: "3IN", name: "3 inch" },
        material: { id: "material-api-2", code: "RUBBER", name: "Rubber" },
        coupling: { id: "coupling-api-1", code: "CAMLOCK", name: "Camlock" },
        couplingAddOn: null,
        attachMethod: { id: "attach-api-1", code: "CRIMP", name: "Crimp" }
      }
    });

    expect(fetchMock).toHaveBeenCalledWith(
      "/api/v1/assets",
      expect.objectContaining({
        method: "POST",
        body: JSON.stringify({
          customer_id: "cust-api-1",
          location_id: "loc-1",
          product_id: "product-api-1",
          asset_name: "Bay transfer hose",
          serial_number: "SER-E2E-001",
          tag: "TAG-E2E-001",
          notes: "Install after pressure test approval.",
          purchase_order_number: "PO-E2E-001",
          installation_date: "2026-01-15",
          grave_date: "2031-01-15",
          next_inspection_date: "2026-09-15",
          length_m: "6.100",
          retest_schedule: {
            due_at: "2026-09-15",
            status: "UPCOMING"
          },
          a_end: {
            fitting: null,
            size: null,
            coupling_id: "coupling-api-1",
            coupling_add_on_id: null,
            attach_method_id: "attach-api-1",
            nominal_bore_id: "bore-api-1",
            material_id: "material-api-1"
          },
          b_end: {
            fitting: null,
            size: null,
            coupling_id: "coupling-api-1",
            coupling_add_on_id: null,
            attach_method_id: "attach-api-1",
            nominal_bore_id: "bore-api-2",
            material_id: "material-api-2"
          }
        })
      })
    );
    expect(created.assetName).toBe("Bay transfer hose");
    expect(created.nextRetestDueAt).toBe("2026-09-15");
    expect(created.retestSchedule).toEqual({
      dueAt: "2026-09-15",
      status: "UPCOMING"
    });
    expect(created.description).toBe("Install after pressure test approval.");
    expect(created.aEnd.coupling?.name).toBe("Camlock");
    expect(created.bEnd.attachMethod?.name).toBe("Crimp");
  });

  it("keeps the asset number on an update but never sends the create-only numbering flag", async () => {
    const fetchMock = vi.fn().mockResolvedValue(okJson(apiAsset));
    const client = createHmsClient({ fetcher: fetchMock, baseUrl: "" });
    const blankEnd = { fitting: "", size: "", nominalBore: null, material: null, coupling: null, couplingAddOn: null, attachMethod: null };
    const edited = {
      customerId: "cust-api-1",
      locationId: "loc-1",
      productId: "product-api-1",
      assetNumber: "E2E-FORM-1",
      generateAssetNumber: false,
      assetName: "Form Test Hose edited",
      serialNumber: "SN-FORM-1",
      notes: "",
      purchaseOrderNumber: "",
      installationDate: null,
      graveDate: null,
      nextInspectionDate: null,
      lengthM: null,
      aEnd: blankEnd,
      bEnd: blankEnd
    };

    await client.updateAsset("asset-api-1", edited, '"1"');
    const updateBody = JSON.parse(fetchMock.mock.calls[0][1].body);
    expect(updateBody.asset_number).toBe("E2E-FORM-1");
    // AssetUpdate forbids unknown fields, so sending this would make every edit a 422.
    expect(updateBody).not.toHaveProperty("generate_asset_number");

    // Creating still declares the choice, because the API needs it there.
    await client.createAsset(edited);
    const createBody = JSON.parse(fetchMock.mock.calls[1][1].body);
    expect(createBody.generate_asset_number).toBe(false);
    expect(createBody.asset_number).toBe("E2E-FORM-1");
  });

  it("sends only the due date for an existing schedule, and a starting status only for a new one", async () => {
    const fetchMock = vi.fn().mockResolvedValue(okJson(apiAsset));
    const client = createHmsClient({ fetcher: fetchMock, baseUrl: "" });
    const blankEnd = { fitting: "", size: "", nominalBore: null, material: null, coupling: null, couplingAddOn: null, attachMethod: null };
    const values = {
      customerId: "cust-api-1",
      locationId: "loc-1",
      productId: "product-api-1",
      assetNumber: "E2E-FORM-1",
      generateAssetNumber: false,
      assetName: "Renamed",
      serialNumber: "",
      notes: "",
      purchaseOrderNumber: "",
      installationDate: "2026-01-15",
      graveDate: null,
      nextInspectionDate: "2027-01-15",
      lengthM: null,
      aEnd: blankEnd,
      bEnd: blankEnd
    };

    await client.updateAsset("asset-api-1", values, '"1"');
    await client.createAsset(values);

    // A save must not reset a schedule that is DUE, or its reminder settings, to UPCOMING and the defaults.
    expect(JSON.parse(fetchMock.mock.calls[0][1].body).retest_schedule).toEqual({ due_at: "2027-01-15" });
    expect(JSON.parse(fetchMock.mock.calls[1][1].body).retest_schedule).toEqual({ due_at: "2027-01-15", status: "UPCOMING" });
  });

  it("preserves an untouched asset tag and sends null for a deliberate clear", async () => {
    const fetchMock = vi.fn().mockResolvedValue(okJson(apiAsset));
    const client = createHmsClient({ fetcher: fetchMock, baseUrl: "" });
    const blankEnd = { fitting: "", size: "", nominalBore: null, material: null, coupling: null, couplingAddOn: null, attachMethod: null };
    const values = {
      customerId: "cust-api-1", locationId: "loc-1", productId: "product-api-1",
      assetName: "Hose", serialNumber: "SN-1", notes: "", purchaseOrderNumber: "",
      installationDate: null, graveDate: null, nextInspectionDate: null, lengthM: null,
      aEnd: blankEnd, bEnd: blankEnd
    };

    const record = await client.updateAsset("asset-api-1", values, '"1"');
    await client.updateAsset("asset-api-1", { ...values, tag: null }, '"2"');

    expect(record.tag).toBe("HMS-997950");
    expect(JSON.parse(fetchMock.mock.calls[0][1].body)).not.toHaveProperty("tag");
    expect(JSON.parse(fetchMock.mock.calls[1][1].body)).toHaveProperty("tag", null);
  });

  it("maps inspection list responses and workflow mutations", async () => {
    const submittedInspection = {
      ...apiInspection,
      status: "SUBMITTED",
      submitted_at: "2026-06-29T10:00:00Z"
    };
    const approvedInspection = {
      ...submittedInspection,
      status: "APPROVED",
      reviewer_user_id: "staff-ui-dev",
      approved_at: "2026-06-29T11:00:00Z"
    };
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(
        okJson(
          {
            total: 1,
            limit: 50,
            offset: 0,
            items: [apiInspection]
          },
          { ETag: '"inspections-1"' }
        )
      )
      .mockResolvedValueOnce(okJson(apiInspection))
      .mockResolvedValueOnce(okJson(apiInspection))
      .mockResolvedValueOnce(okJson(submittedInspection))
      .mockResolvedValueOnce(okJson(approvedInspection));

    const client = createHmsClient({ fetcher: fetchMock, baseUrl: "" });
    const list = await client.listInspections({
      status: "DRAFT",
      inspectionType: "SERVICE",
      result: "PASS",
      productId: "product-api-1",
      search: "997",
      sort: "-created_at"
    });
    const created = await client.createInspection({
      assetId: "asset-api-1",
      inspectionType: "SERVICE",
      result: "REVIEW",
      pressureTest: null
    });
    const updated = await client.updateInspection("inspection-api-1", {
      result: "PASS",
      pressureTest: {
        appliedPressureKpa: 1750,
        holdTimeSeconds: 360,
        passed: true,
        measurements: { leak: "none" }
      }
    });
    const submitted = await client.submitInspection("inspection-api-1");
    const approved = await client.approveInspection("inspection-api-1");

    expect(fetchMock).toHaveBeenNthCalledWith(
      1,
      "/api/v1/inspections?limit=50&offset=0&status=DRAFT&inspection_type=SERVICE&result=PASS&product_id=product-api-1&search=997&sort=-created_at",
      expect.any(Object)
    );
    expect(fetchMock).toHaveBeenNthCalledWith(
      2,
      "/api/v1/assets/asset-api-1/inspections",
      expect.objectContaining({
        method: "POST",
        body: JSON.stringify({
          inspection_type: "SERVICE",
          result: "REVIEW",
          pressure_test: null
        })
      })
    );
    expect(fetchMock).toHaveBeenNthCalledWith(
      3,
      "/api/v1/inspections/inspection-api-1",
      expect.objectContaining({
        method: "PATCH",
        body: JSON.stringify({
          result: "PASS",
          pressure_test: {
            applied_pressure_kpa: 1750,
            hold_time_seconds: 360,
            passed: true,
            measurements: { leak: "none" }
          }
        })
      })
    );
    expect(fetchMock).toHaveBeenNthCalledWith(
      4,
      "/api/v1/inspections/inspection-api-1/submit",
      expect.objectContaining({ method: "POST" })
    );
    expect(fetchMock).toHaveBeenNthCalledWith(
      5,
      "/api/v1/inspections/inspection-api-1/approve",
      expect.objectContaining({ method: "POST" })
    );
    expect(list.etag).toBe('"inspections-1"');
    expect(list.items[0]).toMatchObject({
      id: "inspection-api-1",
      assetId: "asset-api-1",
      inspectionType: "SERVICE",
      status: "DRAFT",
      asset: expect.objectContaining({ assetNumber: "997950" }),
      customer: expect.objectContaining({ code: "VOPA" }),
      pressureTest: expect.objectContaining({ appliedPressureKpa: 1750 })
    });
    expect(created.result).toBe("REVIEW");
    expect(updated.pressureTest?.measurements).toMatchObject({ visual: "ok" });
    expect(submitted.status).toBe("SUBMITTED");
    expect(approved.reviewerUserId).toBe("staff-ui-dev");
  });

  it("maps inspection booking requests and approval", async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(
        okJson({ total: 1, limit: 50, offset: 0, items: [apiInspectionBooking] })
      )
      .mockResolvedValueOnce(okJson(apiInspectionBooking))
      .mockResolvedValueOnce(
        okJson({ ...apiInspectionBooking, status: "APPROVED", reviewed_by_user_id: "admin-1" })
      )
      .mockResolvedValueOnce(okJson({ ...apiInspectionBooking, status: "CANCELLED" }));
    const client = createHmsClient({ fetcher: fetchMock, baseUrl: "" });

    const bookings = await client.listInspectionBookings({ status: "PENDING_APPROVAL" });
    const created = await client.createInspectionBooking({
      customerId: "cust-api-1",
      locationId: "loc-api-1",
      assetIds: ["asset-api-1"],
      availabilityQuoteId: "quote-api-1",
      additionalInformation: "Access via gate three."
    });
    const approved = await client.approveInspectionBooking("booking-api-1", "inspector-api-1");
    const cancelled = await client.cancelInspectionBooking("booking-api-1");

    expect(fetchMock).toHaveBeenNthCalledWith(
      1,
      "/api/v1/inspection-bookings?limit=50&offset=0&status=PENDING_APPROVAL",
      expect.any(Object)
    );
    expect(fetchMock).toHaveBeenNthCalledWith(
      2,
      "/api/v1/inspection-bookings",
      expect.objectContaining({
        method: "POST",
        body: JSON.stringify({
          customer_id: "cust-api-1",
          location_id: "loc-api-1",
          asset_ids: ["asset-api-1"],
          availability_quote_id: "quote-api-1",
          additional_information: "Access via gate three."
        })
      })
    );
    expect(fetchMock).toHaveBeenNthCalledWith(
      3,
      "/api/v1/inspection-bookings/booking-api-1/approve",
      expect.objectContaining({
        method: "POST",
        body: JSON.stringify({ inspector_user_id: "inspector-api-1" })
      })
    );
    expect(fetchMock).toHaveBeenNthCalledWith(
      4,
      "/api/v1/inspection-bookings/booking-api-1/cancel",
      expect.objectContaining({
        method: "POST",
        body: JSON.stringify({ reason: null })
      })
    );
    expect(bookings.items[0]).toMatchObject({
      status: "PENDING_APPROVAL",
      assets: [expect.objectContaining({ assetNumber: "997950" })]
    });
    expect(created.location.name).toBe("Site A");
    expect(approved.status).toBe("APPROVED");
    expect(cancelled.status).toBe("CANCELLED");
  });

  it("returns the authoritative reschedule response", async () => {
    const fetchMock = vi.fn().mockResolvedValueOnce(okJson(apiInspectionBookingChangeRequest));
    const client = createHmsClient({ fetcher: fetchMock, baseUrl: "" });

    const change = await client.requestInspectionBookingReschedule("booking-api-1", {
      availabilityQuoteId: "quote-api-1",
      reason: apiInspectionBookingChangeRequest.reason,
      inspectorUserId: "inspector-api-1"
    });

    expect(fetchMock).toHaveBeenCalledWith(
      "/api/v1/inspection-bookings/booking-api-1/change-requests",
      expect.objectContaining({
        method: "POST",
        body: JSON.stringify({
          availability_quote_id: "quote-api-1",
          reason: apiInspectionBookingChangeRequest.reason,
          inspector_user_id: "inspector-api-1"
        })
      })
    );
    expect(change).toMatchObject({
      id: "change-api-1",
      status: "PENDING_CUSTOMER_CONFIRMATION",
      startsAt: "2026-10-03T10:30:00Z"
    });
  });

  it("maps certificate list responses and issue mutations", async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(
        okJson(
          {
            total: 1,
            limit: 50,
            offset: 0,
            items: [apiCertificate]
          },
          { ETag: '"certificates-1"' }
        )
      )
      .mockResolvedValueOnce(okJson(apiCertificate));

    const client = createHmsClient({ fetcher: fetchMock, baseUrl: "" });
    const list = await client.listCertificates({
      status: "ISSUED",
      productId: "product-api-1",
      validFrom: "2027-06-01",
      validTo: "2027-06-30",
      search: "997",
      sort: "-issued_at"
    });
    const issued = await client.issueCertificate({
      inspectionId: "inspection-api-1",
      number: "CERT-997950-1",
      validUntil: "2027-06-29"
    });

    expect(fetchMock).toHaveBeenNthCalledWith(
      1,
      "/api/v1/certificates?limit=50&offset=0&status=ISSUED&product_id=product-api-1&valid_from=2027-06-01&valid_to=2027-06-30&search=997&sort=-issued_at",
      expect.any(Object)
    );
    expect(fetchMock).toHaveBeenNthCalledWith(
      2,
      "/api/v1/inspections/inspection-api-1/certificate",
      expect.objectContaining({
        method: "POST",
        body: JSON.stringify({
          number: "CERT-997950-1",
          valid_until: "2027-06-29"
        })
      })
    );
    expect(list.etag).toBe('"certificates-1"');
    expect(list.items[0]).toMatchObject({
      id: "certificate-api-1",
      number: "CERT-997950-1",
      status: "ISSUED",
      asset: expect.objectContaining({ assetNumber: "997950" }),
      customer: expect.objectContaining({ code: "VOPA" }),
      inspection: expect.objectContaining({ status: "APPROVED" })
    });
    expect(issued.publicToken).toBe("public-token-997950-1");
  });

  it("maps retest schedule list/update and certificate lifecycle mutations", async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(
        okJson(
          {
            total: 1,
            limit: 50,
            offset: 0,
            items: [apiRetestSchedule]
          },
          { ETag: '"retests-1"' }
        )
      )
      .mockResolvedValueOnce(
        okJson(
          {
            ...apiRetestSchedule,
            due_at: "2026-09-15",
            status: "UPCOMING",
            reminder_interval_days: 45,
            escalation_interval_days: 10
          },
          { ETag: '"retest-2"' }
        )
      )
      .mockResolvedValueOnce(
        okJson({ ...apiCertificate, status: "REVOKED" })
      )
      .mockResolvedValueOnce(
        okJson({ ...apiCertificate, status: "SUPERSEDED" })
      );

    const client = createHmsClient({ fetcher: fetchMock, baseUrl: "" });
    const list = await client.listRetestSchedules({
      status: "OVERDUE",
      productId: "product-api-1",
      dueFrom: "2023-11-01",
      dueTo: "2023-11-30",
      search: "997",
      sort: "due_at"
    });
    const updated = await client.updateRetestSchedule("retest-api-1", {
      dueAt: "2026-09-15",
      status: "UPCOMING",
      reminderIntervalDays: 45,
      escalationIntervalDays: 10
    });
    const revoked = await client.revokeCertificate("certificate-api-1");
    const superseded = await client.supersedeCertificate("certificate-api-1");

    expect(fetchMock).toHaveBeenNthCalledWith(
      1,
      "/api/v1/retest-schedules?limit=50&offset=0&status=OVERDUE&product_id=product-api-1&due_from=2023-11-01&due_to=2023-11-30&search=997&sort=due_at",
      expect.any(Object)
    );
    expect(fetchMock).toHaveBeenNthCalledWith(
      2,
      "/api/v1/retest-schedules/retest-api-1",
      expect.objectContaining({
        method: "PATCH",
        body: JSON.stringify({
          due_at: "2026-09-15",
          status: "UPCOMING",
          reminder_interval_days: 45,
          escalation_interval_days: 10
        })
      })
    );
    expect(fetchMock).toHaveBeenNthCalledWith(
      3,
      "/api/v1/certificates/certificate-api-1/revoke",
      expect.objectContaining({ method: "POST" })
    );
    expect(fetchMock).toHaveBeenNthCalledWith(
      4,
      "/api/v1/certificates/certificate-api-1/supersede",
      expect.objectContaining({ method: "POST" })
    );
    expect(list.etag).toBe('"retests-1"');
    expect(list.items[0]).toMatchObject({
      id: "retest-api-1",
      asset: expect.objectContaining({ assetNumber: "997950" }),
      status: "OVERDUE"
    });
    expect(updated.dueAt).toBe("2026-09-15");
    expect(updated.status).toBe("UPCOMING");
    expect(revoked.status).toBe("REVOKED");
    expect(superseded.status).toBe("SUPERSEDED");
  });

  it("maps admin user, device, and audit APIs", async () => {
    const updatedUser = {
      ...apiAdminUser,
      role: "REVIEWER",
      first_name: "Alicia"
    };
    const updatedDevice = {
      ...apiDevice,
      revoked: true,
      offline_window_days: 3
    };
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(
        okJson({
          total: 1,
          limit: 50,
          offset: 0,
          items: [apiAdminUser]
        })
      )
      .mockResolvedValueOnce(
        okJson({ user: apiAdminUser, temporary_password: "Temp-Password-1234" })
      )
      .mockResolvedValueOnce(okJson(updatedUser))
      .mockResolvedValueOnce(noContent())
      .mockResolvedValueOnce(
        okJson({
          total: 1,
          limit: 50,
          offset: 0,
          items: [apiDevice]
        })
      )
      .mockResolvedValueOnce(okJson(updatedDevice))
      .mockResolvedValueOnce(
        okJson({
          total: 1,
          limit: 50,
          offset: 0,
          items: [apiAuditEvent]
        })
      );

    const client = createHmsClient({ fetcher: fetchMock, baseUrl: "" });
    const users = await client.listAdminUsers({ search: "staff", sort: "email" });
    const created = await client.createAdminUser({
      oidcSubject: "staff-ui-dev",
      email: "staff@example.com",
      firstName: "Alex",
      lastName: "Williams",
      role: "HMS_ADMIN",
      customerId: null
    });
    const updated = await client.updateAdminUser("user-api-1", {
      firstName: "Alicia",
      role: "REVIEWER",
      customerId: null
    });
    await client.deleteAdminUser("user-api-1");
    const devices = await client.listDevices({ search: "tablet", sort: "device_id" });
    const device = await client.updateDevice("field-tablet-01", {
      revoked: true,
      offlineWindowDays: 3
    });
    const audit = await client.listAuditEvents({
      entity: "User",
      search: "staff",
      sort: "-sequence"
    });

    expect(fetchMock).toHaveBeenNthCalledWith(
      1,
      "/api/v1/admin/users?limit=50&offset=0&search=staff&sort=email",
      expect.any(Object)
    );
    expect(fetchMock).toHaveBeenNthCalledWith(
      2,
      "/api/v1/admin/users",
      expect.objectContaining({
        method: "POST",
        body: JSON.stringify({
          oidc_subject: "staff-ui-dev",
          email: "staff@example.com",
          first_name: "Alex",
          last_name: "Williams",
          role: "HMS_ADMIN",
          customer_id: null
        })
      })
    );
    expect(fetchMock).toHaveBeenNthCalledWith(
      3,
      "/api/v1/admin/users/user-api-1",
      expect.objectContaining({
        method: "PATCH",
        body: JSON.stringify({
          first_name: "Alicia",
          role: "REVIEWER",
          customer_id: null
        })
      })
    );
    expect(fetchMock).toHaveBeenNthCalledWith(
      4,
      "/api/v1/admin/users/user-api-1",
      expect.objectContaining({ method: "DELETE" })
    );
    expect(fetchMock).toHaveBeenNthCalledWith(
      5,
      "/api/v1/admin/devices?limit=50&offset=0&search=tablet&sort=device_id",
      expect.any(Object)
    );
    expect(fetchMock).toHaveBeenNthCalledWith(
      6,
      "/api/v1/admin/devices/field-tablet-01",
      expect.objectContaining({
        method: "PATCH",
        body: JSON.stringify({
          revoked: true,
          offline_window_days: 3
        })
      })
    );
    expect(fetchMock).toHaveBeenNthCalledWith(
      7,
      "/api/v1/admin/audit-events?limit=50&offset=0&entity=User&search=staff&sort=-sequence",
      expect.any(Object)
    );
    expect(users.items[0]).toMatchObject({
      oidcSubject: "staff-ui-dev",
      email: "staff@example.com",
      displayName: "Alex Williams",
      role: "HMS_ADMIN"
    });
    expect(created.user.oidcSubject).toBe("staff-ui-dev");
    expect(created.temporaryPassword).toBe("Temp-Password-1234");
    expect(updated.displayName).toBe("Alicia Williams");
    expect(devices.items[0]).toMatchObject({
      deviceId: "field-tablet-01",
      state: "Active"
    });
    expect(device.revoked).toBe(true);
    expect(audit.items[0]).toMatchObject({
      sequence: 42,
      action: "user.created",
      actorId: "staff-ui-dev"
    });
  });

  it("loads the signed-in user's in-app notifications and marks a record read", async () => {
    const notification = {
      id: "notification-1",
      event_ref: "inspection:INS-100",
      category: "INSPECTION_SUBMITTED",
      tier: "IMPORTANT",
      channel: "IN_APP",
      recipient_type: "USER",
      recipient_id: "staff-ui-dev",
      recipient_address: null,
      subject: "Inspection awaiting review",
      body: "Inspection INS-100 is ready for review.",
      status: "SENT",
      attempts: 1,
      provider_message_id: null,
      error: null,
      customer_id: "customer-1",
      asset_id: "asset-1",
      created_at: "2026-07-17T09:00:00Z",
      sent_at: "2026-07-17T09:00:00Z",
      read_at: null
    };
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(
        okJson({
          total: 1,
          unread_total: 1,
          limit: 12,
          offset: 0,
          items: [notification]
        })
      )
      .mockResolvedValueOnce(
        okJson({ ...notification, read_at: "2026-07-17T09:01:00Z" })
      );

    const client = createHmsClient({ fetcher: fetchMock, baseUrl: "" });
    const feed = await client.listNotifications();
    const readNotification = await client.markNotificationRead("notification-1");

    expect(fetchMock).toHaveBeenNthCalledWith(
      1,
      "/api/v1/notifications/me?limit=12&offset=0",
      expect.any(Object)
    );
    expect(fetchMock).toHaveBeenNthCalledWith(
      2,
      "/api/v1/notifications/notification-1/read",
      expect.objectContaining({ method: "POST" })
    );
    expect(feed).toMatchObject({ total: 1, unreadTotal: 1 });
    expect(feed.items[0]).toMatchObject({
      id: "notification-1",
      subject: "Inspection awaiting review",
      assetId: "asset-1",
      readAt: null
    });
    expect(readNotification.readAt).toBe("2026-07-17T09:01:00Z");
  });

  it("maps secure admin-user lifecycle commands", async () => {
    const disabled = { ...apiAdminUser, account_status: "DISABLED" };
    const locked = {
      ...apiAdminUser,
      account_status: "LOCKED",
      locked_until: "2026-07-07T03:00:00Z"
    };
    const unlocked = {
      ...apiAdminUser,
      account_status: "ACTIVE",
      locked_until: null
    };
    const mfaReset = { ...apiAdminUser, mfa_enabled: false };
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(okJson(disabled))
      .mockResolvedValueOnce(okJson(apiAdminUser))
      .mockResolvedValueOnce(okJson(locked))
      .mockResolvedValueOnce(okJson(unlocked))
      .mockResolvedValueOnce(
        okJson({ user_id: "user-api-1", temporary_password: "Reset-Password-5678" })
      )
      .mockResolvedValueOnce(okJson(mfaReset));

    const client = createHmsClient({ fetcher: fetchMock, baseUrl: "" });
    const disabledUser = await client.disableAdminUser("user-api-1");
    const enabledUser = await client.enableAdminUser("user-api-1");
    await client.disableAdminUser("user-api-1");
    const unlockedUser = await client.unlockAdminUser("user-api-1");
    const reset = await client.resetAdminUserPassword("user-api-1");
    const resetMfaUser = await client.resetAdminUserMfa("user-api-1");

    expect(disabledUser.accountStatus).toBe("DISABLED");
    expect(enabledUser.accountStatus).toBe("ACTIVE");
    expect(unlockedUser.lockedUntil).toBeNull();
    expect(reset).toEqual({
      userId: "user-api-1",
      temporaryPassword: "Reset-Password-5678"
    });
    expect(resetMfaUser.mfaEnabled).toBe(false);
    expect(fetchMock.mock.calls.map(([url]) => url)).toEqual([
      "/api/v1/admin/users/user-api-1/disable",
      "/api/v1/admin/users/user-api-1/enable",
      "/api/v1/admin/users/user-api-1/disable",
      "/api/v1/admin/users/user-api-1/unlock",
      "/api/v1/admin/users/user-api-1/password-reset",
      "/api/v1/admin/users/user-api-1/mfa-reset"
    ]);
    fetchMock.mock.calls.forEach(([, init]) => {
      expect(init).toEqual(expect.objectContaining({ method: "POST" }));
    });
  });

  it("passes the keyset cursor to the admin users list and returns the next one", async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      status: 200,
      headers: new Headers(),
      json: async () => ({ total: 0, limit: 100, offset: 0, items: [], next_after: "u-9" })
    });
    const client = createHmsClient({ fetcher: fetchMock, baseUrl: "" });

    const page = await client.listAdminUsers({ sort: "id", limit: 100, after: "u-1" });

    expect(fetchMock).toHaveBeenCalledWith(
      "/api/v1/admin/users?limit=100&offset=0&sort=id&after=u-1",
      expect.any(Object)
    );
    expect(page.nextAfter).toBe("u-9");
  });

  it("surfaces structured HMS API errors", async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      ok: false,
      status: 403,
      headers: new Headers(),
      json: async () => ({
        error: {
          code: "forbidden",
          message: "Missing permission: user:admin",
          details: null
        }
      })
    });

    const client = createHmsClient({ fetcher: fetchMock, baseUrl: "" });

    await expect(client.listAdminUsers()).rejects.toMatchObject({
      name: "HmsApiError",
      status: 403,
      code: "forbidden",
      message: "Missing permission: user:admin"
    });
  });

});
