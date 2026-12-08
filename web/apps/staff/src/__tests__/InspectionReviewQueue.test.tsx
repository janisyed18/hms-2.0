import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { InspectionsWorkspace } from "../components/InspectionsWorkspace";
import { choose } from "../test/choose";

const client = vi.hoisted(() => ({
  listInspections: vi.fn(),
  listInspectionBookings: vi.fn(),
  listAdminUsers: vi.fn(),
  getInspection: vi.fn(),
  getAsset: vi.fn(),
  approveInspectionBookingReschedule: vi.fn(),
  withdrawInspectionBookingReschedule: vi.fn(),
  getInspectionBooking: vi.fn()
}));

vi.mock("../api/hmsClient", async (original) => ({
  ...(await original<typeof import("../api/hmsClient")>()),
  createHmsClient: () => client
}));

function record(index: number, status = "APPROVED") {
  return {
    id: `inspection-${index}`, assetId: `asset-${index}`, inspectionType: "SERVICE", status,
    result: "PASS", pressureTest: null,
    asset: { id: `asset-${index}`, assetNumber: `HMS-${index}`, assetName: `Hose ${index}` },
    customer: { id: "customer-1", name: "Synthetic Customer", code: "TEST" },
    product: { id: "product-1", name: "Synthetic Hose", code: "HOSE" }
  };
}

const list = (items: object[], total = items.length) => ({ items, total, etag: null });
const workspace = () => render(<InspectionsWorkspace canApprove canApproveBookings canBook canWrite={false} />);

beforeEach(() => {
  vi.resetAllMocks();
  client.listInspectionBookings.mockResolvedValue(list([]));
  client.listInspections.mockResolvedValue(list([record(1)]));
  client.listAdminUsers.mockResolvedValue(list([]));
  client.getAsset.mockResolvedValue({ pressureRating: null });
});

describe("inspection review queue", () => {
  it("queries for Awaiting review across the entire register and pages the matches", async () => {
    client.listInspections.mockImplementation(async (options) => {
      if (options.status !== "SUBMITTED") return list([record(1)], 53);
      if (options.offset === 1) return list([record(53, "SUBMITTED")], 2);
      return list([record(52, "SUBMITTED")], 2);
    });
    const user = userEvent.setup();
    workspace();
    await screen.findByText("Hose 1 — HMS-1");
    await user.click(screen.getByRole("tab", { name: "Awaiting review" }));
    expect(await screen.findByText("Hose 52 — HMS-52")).toBeVisible();
    expect(client.listInspections).toHaveBeenLastCalledWith({ sort: "-created_at", status: "SUBMITTED", limit: 50 });
    await user.click(screen.getByRole("button", { name: "Load more (1 of 2)" }));
    expect(await screen.findByText("Hose 53 — HMS-53")).toBeVisible();
    expect(client.listInspections).toHaveBeenLastCalledWith({ sort: "-created_at", status: "SUBMITTED", limit: 50, offset: 1 });
    expect(screen.queryByRole("button", { name: /load more/i })).not.toBeInTheDocument();
  });

  it("ignores a slower search response after the query changes", async () => {
    const user = userEvent.setup();
    let release: (value: object) => void = () => { throw new Error("Search was not requested"); };
    client.listInspections.mockImplementation(async (options) => {
      if (options.search === "first") return new Promise((resolve) => { release = resolve; });
      if (options.search === "second") return list([record(2)]);
      return list([record(1)]);
    });
    workspace();
    const input = screen.getByLabelText("Search inspections");
    await user.type(input, "first");
    await waitFor(() => expect(client.listInspections).toHaveBeenLastCalledWith(expect.objectContaining({ search: "first" })));
    await user.clear(input);
    await user.type(input, "second");
    expect(await screen.findByText("Hose 2 — HMS-2")).toBeVisible();
    await act(async () => { release(list([record(9)])); });
    expect(screen.queryByText("Hose 9 — HMS-9")).not.toBeInTheDocument();
    expect(screen.getByText("Hose 2 — HMS-2")).toBeVisible();
  });

  it("keeps the register available when booking loading fails", async () => {
    client.listInspectionBookings.mockRejectedValue(new Error("Scheduling unavailable"));
    workspace();
    expect(await screen.findByText("Booking list unavailable.")).toBeVisible();
    expect(await screen.findByText("Hose 1 — HMS-1")).toBeVisible();
    expect(screen.queryByText("Records unavailable")).not.toBeInTheDocument();
  });

  it("keeps bookings and report rows available when the inspector roster fails", async () => {
    client.listInspectionBookings.mockResolvedValue(list([{
      id: "booking-1", status: "PENDING_APPROVAL",
      customer: { name: "Synthetic Customer" },
      location: { name: "Synthetic Site", schedulingTimezone: "UTC" },
      assets: [{ assetNumber: "HMS-1" }], changeRequests: [],
      scheduledAt: "2026-12-10T10:00:00Z", appointment: null
    }]));
    client.listAdminUsers.mockRejectedValue(new Error("Roster unavailable"));
    workspace();
    expect(await screen.findByText("Inspector list unavailable.")).toBeVisible();
    expect(screen.getByText("Synthetic Site")).toBeVisible();
    expect(await screen.findByText("Hose 1 — HMS-1")).toBeVisible();
  });

  it("loads the latest submitted report before showing approval actions", async () => {
    const stale = record(52, "SUBMITTED");
    const serverReport = {
      ...stale,
      pressureTest: {
        id: "pressure-current", appliedPressureKpa: 1280, holdTimeSeconds: 300,
        passed: true, measurements: { schema_version: 1, notes: "Inspector's latest report" }
      }
    };
    let release: (value: object) => void = () => { throw new Error("Report read was not requested"); };
    client.listInspections.mockResolvedValue(list([stale]));
    client.getInspection.mockImplementationOnce(async () => new Promise((resolve) => { release = resolve; }));
    const user = userEvent.setup();
    workspace();
    await user.click(await screen.findByRole("button", { name: "Open inspection Hose 52 — HMS-52" }));
    await screen.findByText("Checking the submitted report.");
    expect(screen.queryByRole("button", { name: "Approve inspection" })).not.toBeInTheDocument();
    expect(client.getInspection).toHaveBeenCalledExactlyOnceWith("inspection-52");
    await act(async () => { release(serverReport); });
    expect(await screen.findByRole("button", { name: "Approve inspection" })).toBeVisible();
    expect(screen.getByLabelText("Inspection notes")).toHaveValue("Inspector's latest report");
  });

  it("keeps approval unavailable until a failed submitted report read is retried", async () => {
    const stale = record(52, "SUBMITTED");
    client.listInspections.mockResolvedValue(list([stale]));
    client.getInspection.mockRejectedValueOnce(new Error("Report unavailable")).mockResolvedValueOnce(stale);
    const user = userEvent.setup();
    workspace();
    await user.click(await screen.findByRole("button", { name: "Open inspection Hose 52 — HMS-52" }));
    await screen.findByText("Latest report unavailable.");
    expect(screen.queryByRole("button", { name: "Approve inspection" })).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Retry loading report" }));
    expect(await screen.findByRole("button", { name: "Approve inspection" })).toBeVisible();
  });

  it("tells the admin the new appointment is confirmed after reschedule approval", async () => {
    const booking = {
      id: "booking-1", status: "APPROVED", inspectorUserId: "inspector-1",
      customer: { name: "Synthetic Customer" },
      location: { name: "Synthetic Site", schedulingTimezone: "UTC" },
      assets: [{ assetNumber: "HMS-1" }],
      changeRequests: [{
        id: "change-1", status: "PENDING_ADMIN_APPROVAL",
        startsAt: "2026-12-10T11:00:00Z", endsAt: "2026-12-10T12:00:00Z"
      }],
      scheduledAt: "2026-12-10T10:00:00Z", appointment: { status: "CONFIRMED" }
    };
    client.listAdminUsers.mockResolvedValue(list([{ id: "inspector-1", displayName: "Synthetic Inspector" }]));
    client.listInspectionBookings.mockResolvedValue(list([booking]));
    client.approveInspectionBookingReschedule.mockResolvedValue(undefined);
    client.getInspectionBooking.mockResolvedValue({ ...booking, scheduledAt: booking.changeRequests[0].startsAt, changeRequests: [] });
    const user = userEvent.setup();
    workspace();
    const assign = await screen.findByLabelText("Assign inspector for reschedule at Synthetic Site");
    await choose(user, assign, "inspector-1");
    await user.click(screen.getByRole("button", { name: "Approve reschedule" }));
    expect(await screen.findByText("The new appointment time is confirmed.")).toBeVisible();
    expect(client.approveInspectionBookingReschedule).toHaveBeenCalledWith("change-1", "inspector-1");
  });
  it("confirms cancellation of only a pending reschedule and keeps the appointment", async () => {
    const booking = {
      id: "booking-1", status: "APPROVED", inspectorUserId: "inspector-1",
      customer: { name: "Synthetic Customer" },
      location: { name: "Synthetic Site", schedulingTimezone: "UTC" },
      assets: [{ assetNumber: "HMS-1" }], changeRequests: [{
        id: "change-1", status: "PENDING_CUSTOMER_CONFIRMATION",
        startsAt: "2026-12-10T11:00:00Z", endsAt: "2026-12-10T12:00:00Z"
      }],
      scheduledAt: "2026-12-10T10:00:00Z", appointment: { status: "CONFIRMED" }
    };
    client.listInspectionBookings.mockResolvedValue(list([booking]));
    client.withdrawInspectionBookingReschedule.mockResolvedValue(undefined);
    client.getInspectionBooking.mockResolvedValue({ ...booking, changeRequests: [] });
    const user = userEvent.setup();
    workspace();
    await user.click(await screen.findByRole("button", { name: "Cancel reschedule request" }));
    const dialog = screen.getByRole("alertdialog", { name: "Cancel this reschedule request?" });
    expect(dialog).toHaveTextContent("The current confirmed appointment time and inspector stay in place.");
    expect(client.withdrawInspectionBookingReschedule).not.toHaveBeenCalled();
    await user.click(within(dialog).getByRole("button", { name: "Cancel reschedule request" }));
    expect(await screen.findByText("The existing appointment is unchanged.")).toBeVisible();
    expect(client.withdrawInspectionBookingReschedule).toHaveBeenCalledExactlyOnceWith("change-1");
    expect(screen.queryByText("Awaiting customer confirmation")).not.toBeInTheDocument();
    expect(screen.getByText("APPROVED")).toBeVisible();
  });
});
