import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { SchedulingWorkspace } from "../components/SchedulingWorkspace";
import type { InspectionBookingRecord } from "../domain/types";
import { choose, openList } from "../test/choose";

const client = vi.hoisted(() => ({
  listInspectionSchedule: vi.fn(),
  listInspectionBookings: vi.fn(),
  listAdminUsers: vi.fn(),
  listCustomers: vi.fn(),
  listAssets: vi.fn(),
  listInspectionAvailability: vi.fn(),
  approveInspectionBooking: vi.fn(),
  rejectInspectionBooking: vi.fn(),
  cancelInspectionBooking: vi.fn(),
  approveInspectionBookingReschedule: vi.fn(),
  requestInspectionBookingReschedule: vi.fn(),
  withdrawInspectionBookingReschedule: vi.fn(),
  createInspectionBooking: vi.fn(),
  getInspectionBooking: vi.fn(),
  reassignInspectionBookingInspector: vi.fn(),
  getInspectorAvailability: vi.fn()
}));

vi.mock("../api/hmsClient", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../api/hmsClient")>()),
  createHmsClient: () => client
}));

const SYDNEY = "Australia/Sydney";
const PERTH = "Australia/Perth";
const MONDAY = "2027-03-01";

interface Seed {
  id: string;
  customer?: string;
  customerId?: string;
  location?: string;
  locationId?: string;
  zone?: string;
  start: string;
  end: string;
  inspector?: string | null;
  status?: InspectionBookingRecord["status"];
  appointmentStatus?: "CONFIRMED" | "CANCELLED" | "COMPLETED" | "NO_SHOW" | null;
  snapshot?: [string, string];
  change?: "PENDING_ADMIN_APPROVAL" | "PENDING_CUSTOMER_CONFIRMATION";
  assets?: string[];
}

function booking(seed: Seed): InspectionBookingRecord {
  const zone = seed.zone ?? SYDNEY;
  const status = seed.status ?? "APPROVED";
  const appointmentStatus =
    seed.appointmentStatus === undefined
      ? status === "APPROVED"
        ? "CONFIRMED"
        : null
      : seed.appointmentStatus;
  return {
    id: seed.id,
    customer: { id: seed.customerId ?? "cust-vopak", code: "V", name: seed.customer ?? "Vopak" },
    location: {
      id: seed.locationId ?? "loc-botany",
      name: seed.location ?? "Botany",
      address1: null,
      address2: null,
      city: null,
      state: null,
      country: null,
      schedulingTimezone: zone
    },
    assets: (seed.assets ?? ["HOS-1"]).map((number, index) => ({
      id: `${seed.id}-a${index}`,
      assetNumber: number,
      tag: null,
      lifecycleStatus: "IN_SERVICE"
    })),
    scheduledAt: seed.start,
    scheduledEndAt: seed.end,
    additionalInformation: null,
    status,
    requestedByUserId: "cust",
    inspectorUserId: seed.inspector === undefined ? "insp-a" : seed.inspector,
    reviewedByUserId: null,
    reviewedAt: null,
    rejectionReason: null,
    createdAt: "2027-02-20T00:00:00Z",
    appointment: appointmentStatus
      ? {
          id: `${seed.id}-appt`,
          status: appointmentStatus,
          startsAt: seed.start,
          endsAt: seed.end,
          revisionNumber: 1,
          timezoneId: zone,
          localStartSnapshot: seed.snapshot?.[0] ?? "2027-03-01T11:00:00",
          localEndSnapshot: seed.snapshot?.[1] ?? "2027-03-01T12:00:00",
          utcOffsetStart: zone === PERTH ? "+08:00" : "+11:00",
          utcOffsetEnd: zone === PERTH ? "+08:00" : "+11:00",
          tzdataVersion: "test"
        }
      : null,
    changeRequests: seed.change
      ? [
          {
            id: `${seed.id}-chg`,
            status: seed.change,
            startsAt: "2027-03-05T00:00:00Z",
            endsAt: "2027-03-05T01:00:00Z",
            reason: "Site closed",
            emergency: false,
            createdAt: "2027-02-25T00:00:00Z"
          }
        ]
      : []
  };
}

const confirmedA = booking({ id: "b1", start: "2027-03-01T00:00:00Z", end: "2027-03-01T01:00:00Z" });
const clashA = booking({
  id: "b2",
  customer: "Shell",
  customerId: "cust-shell",
  location: "Clyde",
  locationId: "loc-clyde",
  start: "2027-03-01T00:30:00Z",
  end: "2027-03-01T01:30:00Z",
  snapshot: ["2027-03-01T11:30:00", "2027-03-01T12:30:00"]
});
const perthB = booking({
  id: "b3",
  customer: "Orica",
  customerId: "cust-orica",
  location: "Kwinana",
  locationId: "loc-kwinana",
  zone: PERTH,
  inspector: "insp-b",
  start: "2027-03-01T01:00:00Z",
  end: "2027-03-01T03:00:00Z",
  snapshot: ["2027-03-01T09:00:00", "2027-03-01T11:00:00"]
});
const pending = booking({
  id: "b4",
  start: "2027-03-01T03:00:00Z",
  end: "2027-03-01T04:00:00Z",
  inspector: null,
  status: "PENDING_APPROVAL",
  appointmentStatus: null
});
const tuesdayCancelled = booking({
  id: "b5",
  customer: "Orica",
  customerId: "cust-orica",
  location: "Kwinana",
  locationId: "loc-kwinana",
  zone: PERTH,
  inspector: "insp-b",
  start: "2027-03-02T01:00:00Z",
  end: "2027-03-02T02:00:00Z",
  status: "CANCELLED",
  appointmentStatus: "CANCELLED"
});

const inspectors = [
  { id: "insp-a", displayName: "Ada Archer" },
  { id: "insp-b", displayName: "Ben Brook" }
];
const everything = [confirmedA, clashA, perthB, pending, tuesdayCancelled];

function scheduleResult(items: InspectionBookingRecord[], total = items.length) {
  return { total, limit: 500, items, inspectors };
}

function renderWorkspace(
  props: Partial<React.ComponentProps<typeof SchedulingWorkspace>> = {}
) {
  return render(
    <SchedulingWorkspace canApproveBookings canBook initialDate={MONDAY} {...props} />
  );
}

async function ready() {
  await screen.findByRole("group", { name: /Dispatch schedule for/ });
}

const lastScheduleCall = () => {
  const calls = client.listInspectionSchedule.mock.calls;
  return calls[calls.length - 1][0] as {
    start: Date;
    end: Date;
    inspectorUserId?: string;
    customerId?: string;
    locationId?: string;
    unassigned?: boolean;
  };
};

beforeEach(() => {
  for (const fn of Object.values(client)) fn.mockReset();
  client.listInspectionSchedule.mockResolvedValue(scheduleResult(everything));
  client.listInspectionBookings.mockResolvedValue({ total: 0, items: [], etag: null });
  client.listAdminUsers.mockResolvedValue({
    total: 2,
    items: inspectors.map((inspector) => ({
      ...inspector,
      role: "INSPECTOR",
      accountStatus: "ACTIVE"
    }))
  });
  client.listCustomers.mockResolvedValue({ total: 0, items: [] });
  client.listAssets.mockResolvedValue({ total: 0, items: [] });
  client.getInspectionBooking.mockImplementation(async (id: string) =>
    everything.find((item) => item.id === id)
  );
});

afterEach(() => {
  vi.useRealTimers();
});

describe("Day view", () => {
  it("asks for exactly the visible day, in the calendar's zone", async () => {
    renderWorkspace();
    await ready();
    const { start, end } = lastScheduleCall();
    // Monday 1 March in Sydney (AEDT, +11) is 13:00Z on the Sunday to 13:00Z on the Monday.
    expect(start.toISOString()).toBe("2027-02-28T13:00:00.000Z");
    expect(end.toISOString()).toBe("2027-03-01T13:00:00.000Z");
  });

  it("shows an Unassigned lane and one lane per working inspector with their workload", async () => {
    renderWorkspace();
    await ready();
    const grid = screen.getByRole("group", { name: /Dispatch schedule for Monday 1 March/ });
    expect(within(grid).getByText("Unassigned")).toBeInTheDocument();
    expect(within(grid).getByText("1 visit to assign")).toBeInTheDocument();
    expect(within(grid).getByText("Ada Archer")).toBeInTheDocument();
    expect(within(grid).getByText(/2 visits · 2h scheduled/)).toBeInTheDocument();
    expect(within(grid).getByText("Ben Brook")).toBeInTheDocument();
    expect(within(grid).getByText(/1 visit · 2h scheduled/)).toBeInTheDocument();
  });

  it("keeps unassigned requests on the calendar, in their own lane", async () => {
    renderWorkspace();
    await ready();
    const block = screen.getByRole("button", { name: /Vopak, Botany, Unassigned, Awaiting approval/ });
    expect(block).toBeInTheDocument();
  });

  it("describes each visit in words: time, customer, location, inspector and status", async () => {
    renderWorkspace();
    await ready();
    expect(
      screen.getByRole("button", {
        name: "Monday 1 March, 11:00 am to 12:00 pm, Vopak, Botany, Ada Archer, Confirmed, conflicts with another visit for this inspector"
      })
    ).toBeInTheDocument();
  });

  it("flags an inspector who is double-booked, in words and not just by overlap", async () => {
    renderWorkspace();
    await ready();
    expect(screen.getByText("2 overlapping visits")).toBeInTheDocument();
    expect(screen.getAllByText(/Confirmed · Conflict/)).toHaveLength(2);
  });

  it("shows a visit at its own location's time, naming the zone when it differs", async () => {
    renderWorkspace();
    await ready();
    const perth = screen.getByRole("button", { name: /Orica, Kwinana, Ben Brook, Confirmed/ });
    // 09:00-11:00 where it happens (Perth), not 12:00-14:00 Sydney time.
    expect(perth).toHaveAccessibleName(/9:00 am to 11:00 am AWST, Orica/);
  });

  it("is unaffected by the zone the browser is set to", async () => {
    const before = process.env.TZ;
    process.env.TZ = "America/Los_Angeles";
    try {
      renderWorkspace();
      await ready();
      expect(screen.getByRole("button", { name: /9:00 am to 11:00 am AWST, Orica, Kwinana/ })).toBeInTheDocument();
      expect(screen.getByRole("button", { name: /11:00 am to 12:00 pm, Vopak, Botany, Ada Archer/ })).toBeInTheDocument();
      expect(lastScheduleCall().start.toISOString()).toBe("2027-02-28T13:00:00.000Z");
    } finally {
      if (before === undefined) delete process.env.TZ;
      else process.env.TZ = before;
    }
  });

  it("explains an empty day and offers to book", async () => {
    client.listInspectionSchedule.mockResolvedValue(scheduleResult([]));
    renderWorkspace();
    const message = await screen.findByText("No inspections scheduled for Monday 1 March");
    expect(within(message.closest("div") as HTMLElement).getByRole("button", { name: "Book inspection" })).toBeInTheDocument();
  });

  it("hides idle inspectors when there are many, and can show them", async () => {
    const crowd = Array.from({ length: 30 }, (_, index) => ({
      id: `crowd-${index}`,
      displayName: `Inspector ${String(index).padStart(2, "0")}`
    }));
    client.listAdminUsers.mockResolvedValue({
      total: 30,
      items: [...inspectors, ...crowd].map((inspector) => ({
        ...inspector,
        role: "INSPECTOR",
        accountStatus: "ACTIVE"
      }))
    });
    const user = userEvent.setup();
    renderWorkspace();
    await ready();
    const toggle = await screen.findByLabelText(/Show inspectors with no visits/);
    const grid = screen.getByRole("group", { name: /Dispatch schedule/ });
    expect(within(grid).queryByText("Inspector 07")).not.toBeInTheDocument();
    expect(within(grid).getByText("Ada Archer")).toBeInTheDocument();
    await user.click(toggle);
    expect(within(screen.getByRole("group", { name: /Dispatch schedule/ })).getByText("Inspector 07")).toBeInTheDocument();
  });
});

describe("date navigation", () => {
  it("moves by a day, a week or a month depending on the range, and keeps the range", async () => {
    const user = userEvent.setup();
    renderWorkspace();
    await ready();

    await user.click(screen.getByRole("button", { name: "Next day" }));
    await waitFor(() =>
      expect(lastScheduleCall().start.toISOString()).toBe("2027-03-01T13:00:00.000Z")
    );

    await user.click(screen.getByRole("button", { name: "Week" }));
    await waitFor(() => {
      const { start, end } = lastScheduleCall();
      expect(end.getTime() - start.getTime()).toBe(7 * 86_400_000);
      expect(start.toISOString()).toBe("2027-02-28T13:00:00.000Z"); // Monday 1 March, 00:00 AEDT
    });

    await user.click(screen.getByRole("button", { name: "Next week" }));
    await waitFor(() => expect(lastScheduleCall().start.toISOString()).toBe("2027-03-07T13:00:00.000Z"));

    await user.click(screen.getByRole("button", { name: "Month" }));
    await waitFor(() => {
      const { start, end } = lastScheduleCall();
      // Six whole local weeks: 42 days, plus the hour of a 25-hour daylight-saving day.
      expect(end.getTime() - start.getTime()).toBeGreaterThanOrEqual(42 * 86_400_000);
      expect(end.getTime() - start.getTime()).toBeLessThanOrEqual(42 * 86_400_000 + 3_600_000);
    });
    await user.click(screen.getByRole("button", { name: "Next month" }));
    await waitFor(() => expect(screen.getByRole("heading", { name: /April 2027/ })).toBeInTheDocument());
    await user.click(screen.getByRole("button", { name: "Previous month" }));
    await waitFor(() => expect(screen.getByRole("heading", { name: /March 2027/ })).toBeInTheDocument());
  });

  it("jumps to a date and returns to today", async () => {
    vi.useFakeTimers({ toFake: ["Date"], now: new Date("2027-03-10T03:00:00Z") });
    renderWorkspace({ initialDate: "2027-05-20" });
    await screen.findByRole("heading", { name: /Thursday 20 May 2027/ });
    fireEvent.change(screen.getByLabelText("Jump to date"), { target: { value: "2027-06-15" } });
    await screen.findByRole("heading", { name: /Tuesday 15 June 2027/ });
    expect(lastScheduleCall().start.toISOString()).toBe("2027-06-14T14:00:00.000Z"); // AEST, +10
    fireEvent.click(screen.getByRole("button", { name: "Today" }));
    await screen.findByRole("heading", { name: /Wednesday 10 March 2027/ });
  });
});

describe("Week and Month views", () => {
  it("shows the week as seven navigable days with their visits", async () => {
    const user = userEvent.setup();
    renderWorkspace();
    await ready();
    await user.click(screen.getByRole("button", { name: "Week" }));
    const grid = await screen.findByRole("group", { name: /Schedule for the week of 1 March to 7 March 2027/ });
    expect(within(grid).getAllByRole("button", { name: /^Open .* in day view$/ })).toHaveLength(7);
    expect(within(grid).getByText("4 visits")).toBeInTheDocument(); // Monday
    expect(
      within(grid).getByRole("button", { name: /Monday 1 March, 9:00 am to 11:00 am AWST, Orica, Kwinana, Ben Brook/ })
    ).toBeInTheDocument();
    await user.click(within(grid).getByRole("button", { name: /Open Monday 1 March in day view/ }));
    await screen.findByRole("group", { name: /Dispatch schedule for Monday 1 March/ });
  });

  it("summarises each day of the month and opens a day on request", async () => {
    const user = userEvent.setup();
    renderWorkspace();
    await ready();
    await user.click(screen.getByRole("button", { name: "Month" }));
    const monday = await screen.findByRole("button", {
      name: "Monday 1 March: 4 visits, 1 unassigned, 2 overlapping. Open day view"
    });
    expect(screen.getByRole("button", { name: /Tuesday 2 March: 1 visit\./ })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Wednesday 3 March: no visits/ })).toBeInTheDocument();
    await user.click(monday);
    await screen.findByRole("group", { name: /Dispatch schedule for Monday 1 March/ });
  });

  it("says so when a month has nothing in it", async () => {
    client.listInspectionSchedule.mockResolvedValue(scheduleResult([]));
    const user = userEvent.setup();
    renderWorkspace();
    await screen.findByText(/No inspections scheduled for Monday/);
    await user.click(screen.getByRole("button", { name: "Month" }));
    expect(await screen.findByText(/No inspections scheduled in March 2027/)).toBeInTheDocument();
  });

  it("says so when a week has nothing in it", async () => {
    client.listInspectionSchedule.mockResolvedValue(scheduleResult([]));
    const user = userEvent.setup();
    renderWorkspace();
    await screen.findByText(/No inspections scheduled for Monday/);
    await user.click(screen.getByRole("button", { name: "Week" }));
    expect(await screen.findByText(/No inspections scheduled for the week of/)).toBeInTheDocument();
  });
});

describe("filters", () => {
  it("asks the server for the chosen inspector and shows only their visits", async () => {
    const user = userEvent.setup();
    renderWorkspace();
    await ready();
    await choose(user, screen.getByLabelText("Inspector"), "insp-b");
    await waitFor(() => expect(lastScheduleCall().inspectorUserId).toBe("insp-b"));
    // The mocked server ignores the filter and returns everything; the view still agrees.
    expect(screen.queryByRole("button", { name: /Vopak, Botany/ })).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Orica, Kwinana, Ben Brook/ })).toBeInTheDocument();
  });

  it("filters by customer and location and resets them", async () => {
    const user = userEvent.setup();
    renderWorkspace();
    await ready();
    await choose(user, screen.getByLabelText("Customer"), "cust-shell");
    await waitFor(() => expect(lastScheduleCall().customerId).toBe("cust-shell"));
    expect(screen.getAllByRole("button", { name: /Shell, Clyde/ })).toHaveLength(1);
    expect(screen.queryByRole("button", { name: /Orica, Kwinana/ })).not.toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: /Reset filters \(1\)/ }));
    await waitFor(() => expect(lastScheduleCall().customerId).toBeUndefined());
    expect(screen.getByRole("button", { name: /Orica, Kwinana/ })).toBeInTheDocument();

    await choose(user, screen.getByLabelText("Location"), "loc-kwinana");
    await waitFor(() => expect(lastScheduleCall().locationId).toBe("loc-kwinana"));
    expect(screen.queryByRole("button", { name: /Shell, Clyde/ })).not.toBeInTheDocument();
  });

  it("filters by status group and by unassigned work", async () => {
    const user = userEvent.setup();
    renderWorkspace();
    await ready();
    await choose(user, screen.getByLabelText("Status"), "pending");
    expect(screen.getByRole("button", { name: /Awaiting approval/ })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Ada Archer, Confirmed/ })).not.toBeInTheDocument();
    await choose(user, screen.getByLabelText("Status"), "");
    await choose(user, screen.getByLabelText("Assignment"), "unassigned");
    await waitFor(() => expect(lastScheduleCall().unassigned).toBe(true));
    expect(screen.queryByRole("button", { name: /Ada Archer/ })).not.toBeInTheDocument();
  });

  it("applies the same filters to the Month view and the List", async () => {
    const user = userEvent.setup();
    renderWorkspace();
    await ready();
    await choose(user, screen.getByLabelText("Inspector"), "insp-b");
    await user.click(screen.getByRole("button", { name: "Month" }));
    expect(await screen.findByRole("button", { name: /Monday 1 March: 1 visit\./ })).toBeInTheDocument();
    await user.click(screen.getByRole("tab", { name: "List" }));
    const table = await screen.findByRole("table", { name: "Scheduled inspections" });
    expect(within(table).getAllByRole("row")).toHaveLength(3); // header + Monday + Tuesday for Ben
    expect(within(table).queryByText("Ada Archer")).not.toBeInTheDocument();
  });

  it("explains a filter that matches nothing", async () => {
    client.listInspectionSchedule.mockImplementation(async () => scheduleResult([]));
    const user = userEvent.setup();
    renderWorkspace();
    await screen.findByText(/No inspections scheduled for Monday/);
    await choose(user, screen.getByLabelText("Assignment"), "assigned");
    expect(screen.getByText(/Nothing matches the current filters/)).toBeInTheDocument();
  });
});

describe("loading and errors", () => {
  it("shows a skeleton before the first result, never a blank calendar", async () => {
    client.listInspectionSchedule.mockReturnValue(new Promise(() => undefined));
    renderWorkspace();
    expect(screen.getByRole("status", { name: "Loading schedule" })).toBeInTheDocument();
  });

  it("reports a failed load with a retry that works", async () => {
    client.listInspectionSchedule.mockRejectedValueOnce(new Error("Gateway timeout"));
    const user = userEvent.setup();
    renderWorkspace();
    expect(await screen.findByText(/The schedule could not be loaded\. Gateway timeout/)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: /Try again/ }));
    await ready();
    expect(screen.queryByText(/could not be loaded/)).not.toBeInTheDocument();
  });

  it("keeps the last schedule on screen when a later fetch fails", async () => {
    const user = userEvent.setup();
    renderWorkspace();
    await ready();
    client.listInspectionSchedule.mockRejectedValueOnce(new Error("Offline"));
    await user.click(screen.getByRole("button", { name: "Next day" }));
    expect(await screen.findByText(/last loaded view is shown/)).toBeInTheDocument();
    expect(screen.getByRole("group", { name: /Dispatch schedule/ })).toBeInTheDocument();
  });

  it("says when only part of a busy period is shown", async () => {
    client.listInspectionSchedule.mockResolvedValue(scheduleResult(everything, 1200));
    renderWorkspace();
    await ready();
    expect(screen.getByText(/Showing the first 500 of 1200 visits/)).toBeInTheDocument();
  });
});

describe("status", () => {
  it("names every status in words and explains them in a legend", async () => {
    renderWorkspace();
    await ready();
    const legend = screen.getByRole("list", { name: "Status legend" });
    for (const label of ["Awaiting approval", "Change requested", "Confirmed", "Completed", "No show", "Cancelled", "Declined"]) {
      expect(within(legend).getByText(label)).toBeInTheDocument();
    }
  });

  it("maps server state to presentation groups", async () => {
    const done = booking({ id: "d1", start: "2027-03-01T05:00:00Z", end: "2027-03-01T06:00:00Z", appointmentStatus: "COMPLETED" });
    const asked = booking({ id: "d2", start: "2027-03-01T06:00:00Z", end: "2027-03-01T07:00:00Z", change: "PENDING_ADMIN_APPROVAL" });
    const declined = booking({ id: "d3", start: "2027-03-01T07:00:00Z", end: "2027-03-01T08:00:00Z", status: "REJECTED", appointmentStatus: null, inspector: null });
    client.listInspectionSchedule.mockResolvedValue(scheduleResult([done, asked, declined]));
    renderWorkspace();
    await ready();
    expect(screen.getByText("Completed", { selector: "em" })).toBeInTheDocument();
    expect(screen.getByText("Change requested", { selector: "em" })).toBeInTheDocument();
    expect(screen.getByText("Declined", { selector: "em" })).toBeInTheDocument();
  });
});

describe("appointment details", () => {
  it("opens from the calendar with everything an operator needs, and closes with Escape", async () => {
    const user = userEvent.setup();
    renderWorkspace();
    await ready();
    const block = screen.getByRole("button", { name: /Orica, Kwinana, Ben Brook/ });
    await user.click(block);
    const drawer = await screen.findByRole("dialog", { name: /Orica · Kwinana/ });
    expect(within(drawer).getByText("Ben Brook")).toBeInTheDocument();
    expect(within(drawer).getByText(/Australia\/Perth \(AWST, UTC\+08:00\)/)).toBeInTheDocument();
    expect(within(drawer).getByText(/The calendar is showing Australia\/Sydney/)).toBeInTheDocument();
    expect(within(drawer).getByText("HOS-1")).toBeInTheDocument();
    expect(within(drawer).getByText(/revision 1/)).toBeInTheDocument();
    expect(within(drawer).getByText(/9:00 am to 11:00 am/)).toBeInTheDocument();
    expect(drawer).toContainElement(document.activeElement as HTMLElement);

    await user.keyboard("{Escape}");
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    expect(block).toHaveFocus();
  });

  it("can be opened from the keyboard", async () => {
    const user = userEvent.setup();
    renderWorkspace();
    await ready();
    const block = screen.getByRole("button", { name: /Orica, Kwinana, Ben Brook/ });
    block.focus();
    await user.keyboard("{Enter}");
    expect(await screen.findByRole("dialog")).toBeInTheDocument();
  });

  it("shows a pending reschedule and its history", async () => {
    const changed = booking({ id: "c1", start: "2027-03-01T05:00:00Z", end: "2027-03-01T06:00:00Z", change: "PENDING_ADMIN_APPROVAL" });
    client.listInspectionSchedule.mockResolvedValue(scheduleResult([changed]));
    const user = userEvent.setup();
    renderWorkspace();
    await ready();
    await user.click(screen.getByRole("button", { name: /Change requested/ }));
    const drawer = await screen.findByRole("dialog");
    expect(within(drawer).getByText("Waiting for admin approval")).toBeInTheDocument();
    expect(within(drawer).getByText(/Site closed/)).toBeInTheDocument();
  });
});

describe("actions go through the existing validated endpoints", () => {
  it("assigns and approves a pending request, then refreshes", async () => {
    client.approveInspectionBooking.mockResolvedValue(undefined);
    const user = userEvent.setup();
    renderWorkspace();
    await ready();
    await user.click(screen.getByRole("button", { name: /Unassigned, Awaiting approval/ }));
    const drawer = await screen.findByRole("dialog");
    const assign = within(drawer).getByRole("button", { name: "Assign & approve" });
    // Without an inspector it says what is missing, focuses the chooser, and sends nothing.
    const chooser = within(drawer).getByLabelText("Inspector to assign");
    expect(chooser).toBeRequired();
    await user.click(assign);
    expect(chooser).toHaveAccessibleDescription("Choose an inspector to assign.");
    expect(chooser).toHaveFocus();
    expect(client.approveInspectionBooking).not.toHaveBeenCalled();
    await choose(user, chooser, "insp-b");
    expect(chooser).not.toHaveAttribute("aria-invalid");
    await user.click(assign);
    await waitFor(() => expect(client.approveInspectionBooking).toHaveBeenCalledWith("b4", "insp-b"));
    expect(await within(drawer).findByText("Booking approved and inspector assigned.")).toBeInTheDocument();
    expect(client.getInspectionBooking).toHaveBeenCalledWith("b4");
    expect(client.listInspectionSchedule.mock.calls.length).toBeGreaterThan(1);
  });

  it("declines and cancels only after a second, explicit click", async () => {
    client.rejectInspectionBooking.mockResolvedValue(undefined);
    client.cancelInspectionBooking.mockResolvedValue(undefined);
    const user = userEvent.setup();
    renderWorkspace();
    await ready();
    await user.click(screen.getByRole("button", { name: /Unassigned, Awaiting approval/ }));
    let drawer = await screen.findByRole("dialog");
    await user.click(within(drawer).getByRole("button", { name: "Decline" }));
    expect(client.rejectInspectionBooking).not.toHaveBeenCalled();
    await user.click(within(drawer).getByRole("button", { name: "Confirm decline" }));
    await waitFor(() => expect(client.rejectInspectionBooking).toHaveBeenCalledWith("b4"));

    await user.click(within(drawer).getByRole("button", { name: "Close appointment details" }));
    await user.click(screen.getByRole("button", { name: /Orica, Kwinana, Ben Brook/ }));
    drawer = await screen.findByRole("dialog");
    await user.click(within(drawer).getByRole("button", { name: "Cancel booking" }));
    expect(client.cancelInspectionBooking).not.toHaveBeenCalled();
    await user.click(within(drawer).getByRole("button", { name: "Confirm cancel booking" }));
    await waitFor(() => expect(client.cancelInspectionBooking).toHaveBeenCalledWith("b3"));
  });

  it("approves a customer's reschedule request with a chosen inspector", async () => {
    const asked = booking({ id: "c1", start: "2027-03-01T05:00:00Z", end: "2027-03-01T06:00:00Z", change: "PENDING_ADMIN_APPROVAL" });
    client.listInspectionSchedule.mockResolvedValue(scheduleResult([asked]));
    client.approveInspectionBookingReschedule.mockResolvedValue(undefined);
    client.getInspectionBooking.mockResolvedValue(asked);
    const user = userEvent.setup();
    renderWorkspace();
    await ready();
    await user.click(screen.getByRole("button", { name: /Change requested/ }));
    const drawer = await screen.findByRole("dialog");
    await choose(user, within(drawer).getByLabelText("Inspector to assign"), "insp-a");
    await user.click(within(drawer).getByRole("button", { name: "Approve reschedule" }));
    await waitFor(() => expect(client.approveInspectionBookingReschedule).toHaveBeenCalledWith("c1-chg", "insp-a"));
  });

  it.each(["PENDING_ADMIN_APPROVAL", "PENDING_CUSTOMER_CONFIRMATION"] as const)(
    "closes a %s request without cancelling the scheduled booking", async (change) => {
      const entry = { id: "c1", start: "2027-03-01T05:00:00Z", end: "2027-03-01T06:00:00Z" };
      const asked = booking({ ...entry, change });
      const confirmed = booking(entry);
      client.listInspectionSchedule.mockResolvedValue(scheduleResult([asked]));
      client.withdrawInspectionBookingReschedule.mockResolvedValue(undefined);
      client.getInspectionBooking.mockResolvedValue(confirmed);
      const user = userEvent.setup();
      renderWorkspace();
      await ready();
      await user.click(screen.getByRole("button", { name: /Change requested/ }));
      const drawer = await screen.findByRole("dialog");
      await user.click(within(drawer).getByRole("button", { name: "Close reschedule request" }));
      expect(client.withdrawInspectionBookingReschedule).not.toHaveBeenCalled();
      expect(within(drawer).getByText("The current appointment will stay as scheduled.")).toBeVisible();
      await user.click(within(drawer).getByRole("button", { name: "Confirm close reschedule" }));
      await waitFor(() => expect(client.withdrawInspectionBookingReschedule).toHaveBeenCalledWith("c1-chg"));
      expect(client.cancelInspectionBooking).not.toHaveBeenCalled();
    }
  );

  it("never reschedules directly: it opens the availability flow, and only a chosen quote is sent", async () => {
    client.listInspectionAvailability.mockResolvedValue([
      { quoteId: "quote-1", startsAt: "2027-03-08T01:00:00Z", endsAt: "2027-03-08T02:00:00Z", expiresAt: "2027-03-01T05:00:00Z" }
    ]);
    client.requestInspectionBookingReschedule.mockResolvedValue({ id: "chg" });
    const user = userEvent.setup();
    renderWorkspace();
    await ready();
    await user.click(screen.getByRole("button", { name: /Orica, Kwinana, Ben Brook/ }));
    const drawer = await screen.findByRole("dialog", { name: /Orica/ });
    await user.click(within(drawer).getByRole("button", { name: "Request reschedule" }));

    // Nothing was sent: the existing form had to be completed first.
    expect(client.requestInspectionBookingReschedule).not.toHaveBeenCalled();
    const form = (await screen.findByRole("heading", { name: "Request reschedule" })).closest("form") as HTMLElement;
    fireEvent.change(within(form).getByLabelText("Preferred inspection date"), { target: { value: "2027-03-08" } });
    await waitFor(() => expect(client.listInspectionAvailability).toHaveBeenCalled());
    expect(client.listInspectionAvailability).toHaveBeenCalledWith(
      expect.objectContaining({ customerId: "cust-orica", locationId: "loc-kwinana", localDate: "2027-03-08" })
    );
    const submit = within(form).getByRole("button", { name: "Request reschedule" });
    expect(submit).toBeDisabled();
    await choose(user, await within(form).findByLabelText("Available inspection time"), "quote-1");
    await choose(user, within(form).getByLabelText("Inspector for rescheduled inspection"), "insp-a");
    await user.click(submit);
    await waitFor(() =>
      expect(client.requestInspectionBookingReschedule).toHaveBeenCalledWith(
        "b3",
        expect.objectContaining({ availabilityQuoteId: "quote-1", inspectorUserId: "insp-a" })
      )
    );
  });

  it("opens the booking form on the day being viewed", async () => {
    const user = userEvent.setup();
    renderWorkspace();
    await ready();
    await user.click(screen.getByRole("button", { name: "Book inspection" }));
    const form = (await screen.findByRole("heading", { name: "Book inspection", level: 2 })).closest("form") as HTMLElement;
    // The form is seeded in an effect right after it opens, so wait for the settled value rather than the first paint.
    await waitFor(() => expect(within(form).getByLabelText("Preferred inspection date")).toHaveValue(MONDAY));
  });

  it("opens the booking form on the day navigated to, not the day first shown", async () => {
    const user = userEvent.setup();
    renderWorkspace();
    await ready();
    await user.click(screen.getByRole("button", { name: "Next day" }));
    await user.click(screen.getByRole("button", { name: "Book inspection" }));
    const form = (await screen.findByRole("heading", { name: "Book inspection", level: 2 })).closest("form") as HTMLElement;
    await waitFor(() => expect(within(form).getByLabelText("Preferred inspection date")).toHaveValue("2027-03-02"));
  });

  it("explains a conflict, refreshes the booking and keeps the user where they were", async () => {
    const { HmsApiError } = await import("../api/hmsClient");
    client.approveInspectionBooking.mockRejectedValue(
      new HmsApiError(409, "conflict", "The inspector is no longer available for the selected time", null)
    );
    const user = userEvent.setup();
    renderWorkspace();
    await ready();
    await user.click(screen.getByRole("button", { name: /Unassigned, Awaiting approval/ }));
    const drawer = await screen.findByRole("dialog");
    await choose(user, within(drawer).getByLabelText("Inspector to assign"), "insp-a");
    const callsBefore = client.listInspectionSchedule.mock.calls.length;
    await user.click(within(drawer).getByRole("button", { name: "Assign & approve" }));

    const alert = await within(drawer).findByRole("alert");
    expect(alert).toHaveTextContent(/changed while you were working/);
    expect(alert).toHaveTextContent(/no longer available/);
    expect(within(drawer).queryByText("Booking approved and inspector assigned.")).not.toBeInTheDocument();
    expect(client.getInspectionBooking).toHaveBeenCalledWith("b4"); // refreshed from the server
    await waitFor(() => expect(client.listInspectionSchedule.mock.calls.length).toBeGreaterThan(callsBefore));
    expect(screen.getByRole("dialog")).toBeInTheDocument(); // still open: nothing was lost
  });

  it("explains an ordinary state conflict as the server states it, without the stale-edit wording", async () => {
    const { HmsApiError } = await import("../api/hmsClient");
    client.rejectInspectionBooking.mockRejectedValue(
      new HmsApiError(409, "conflict", "Only pending inspection bookings can be declined.", null)
    );
    const user = userEvent.setup();
    renderWorkspace();
    await ready();
    await user.click(screen.getByRole("button", { name: /Unassigned, Awaiting approval/ }));
    const drawer = await screen.findByRole("dialog");
    await user.click(within(drawer).getByRole("button", { name: "Decline" }));
    await user.click(within(drawer).getByRole("button", { name: "Confirm decline" }));

    const alert = await within(drawer).findByRole("alert");
    expect(alert).toHaveTextContent("Only pending inspection bookings can be declined.");
    expect(alert).not.toHaveTextContent(/changed while you were working/);
    expect(client.getInspectionBooking).toHaveBeenCalledWith("b4"); // still reloaded, so the screen is true
  });

  it("offers only what the role and state allow", async () => {
    const user = userEvent.setup();
    renderWorkspace({ canApproveBookings: false, canBook: false });
    await ready();
    expect(screen.queryByRole("button", { name: "Book inspection" })).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: /Unassigned, Awaiting approval/ }));
    let drawer = await screen.findByRole("dialog");
    expect(within(drawer).queryByRole("button", { name: "Assign & approve" })).not.toBeInTheDocument();
    expect(within(drawer).getByText(/No further actions/)).toBeInTheDocument();
    await user.click(within(drawer).getByRole("button", { name: "Close appointment details" }));

    await user.click(screen.getByRole("button", { name: /Orica, Kwinana, Ben Brook/ }));
    drawer = await screen.findByRole("dialog");
    expect(within(drawer).queryByRole("button", { name: "Cancel booking" })).not.toBeInTheDocument();
  });

  it("offers no actions on a cancelled booking", async () => {
    const user = userEvent.setup();
    renderWorkspace({ initialDate: "2027-03-02" });
    await screen.findByRole("group", { name: /Dispatch schedule for Tuesday/ });
    await user.click(screen.getByRole("button", { name: /Orica, Kwinana.*Cancelled/ }));
    const drawer = await screen.findByRole("dialog");
    expect(within(drawer).queryByRole("button", { name: /Assign|Decline|Cancel booking|reschedule/i })).not.toBeInTheDocument();
    expect(within(drawer).getByText(/No further actions/)).toBeInTheDocument();
  });
});

describe("List view", () => {
  it("lists visits with their local time, searches and paginates", async () => {
    const user = userEvent.setup();
    renderWorkspace();
    await ready();
    await user.click(screen.getByRole("tab", { name: "List" }));
    const table = await screen.findByRole("table", { name: "Scheduled inspections" });
    expect(within(table).getAllByRole("row")).toHaveLength(6); // header + the 5 visits returned
    expect(within(table).getAllByText("Orica").length).toBeGreaterThan(0);
    expect(screen.getByLabelText("Scheduled inspections rows per page")).toBeInTheDocument();

    await user.type(screen.getByLabelText("Search visits"), "kwinana");
    expect(within(table).getAllByRole("row")).toHaveLength(3); // header + Monday + Tuesday
    await user.clear(screen.getByLabelText("Search visits"));
    await user.type(screen.getByLabelText("Search visits"), "zzz");
    expect(await screen.findByText("No visits match your search")).toBeInTheDocument();
  });

  it("opens a visit from the list", async () => {
    const user = userEvent.setup();
    renderWorkspace();
    await ready();
    await user.click(screen.getByRole("tab", { name: "List" }));
    await user.click((await screen.findAllByRole("button", { name: /^Open Orica at Kwinana,/ }))[0]);
    expect(await screen.findByRole("dialog", { name: /Orica · Kwinana/ })).toBeInTheDocument();
  });
});

describe("Awaiting approval", () => {
  const change = booking({ id: "p2", customer: "Shell", customerId: "cust-shell", start: "2027-03-03T00:00:00Z", end: "2027-03-03T01:00:00Z", change: "PENDING_ADMIN_APPROVAL" });

  it("lists new requests and reschedule requests with their age and requested time", async () => {
    client.listInspectionBookings.mockImplementation(async (options: { status?: string; hasPendingChange?: boolean }) =>
      options.hasPendingChange
        ? { total: 1, items: [change], etag: null }
        : { total: 1, items: [pending], etag: null }
    );
    const user = userEvent.setup();
    renderWorkspace();
    await ready();
    await user.click(screen.getByRole("tab", { name: /^Awaiting approval/ }));
    expect(await screen.findByRole("heading", { name: "New booking requests (1)" })).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Reschedule requests (1)" })).toBeInTheDocument();
    expect(screen.getByText(/Requested change to/)).toBeInTheDocument();
    expect(screen.getAllByText(/Raised .* days? ago|Raised today/).length).toBeGreaterThan(0);
    expect(client.listInspectionBookings).toHaveBeenCalledWith(expect.objectContaining({ status: "PENDING_APPROVAL" }));
    expect(client.listInspectionBookings).toHaveBeenCalledWith(expect.objectContaining({ hasPendingChange: true }));

    await user.click(screen.getByRole("button", { name: /Review reschedule for Shell/ }));
    expect(await screen.findByRole("button", { name: "Approve reschedule" })).toBeInTheDocument();
  });

  it("is honest when nothing is waiting, and when the load fails", async () => {
    const user = userEvent.setup();
    renderWorkspace();
    await ready();
    await user.click(screen.getByRole("tab", { name: /^Awaiting approval/ }));
    expect(await screen.findByText("Nothing is waiting for a decision")).toBeInTheDocument();

    client.listInspectionBookings.mockRejectedValue(new Error("Boom"));
    await user.click(screen.getByRole("tab", { name: "Calendar" }));
    await user.click(screen.getByRole("tab", { name: /^Awaiting approval/ }));
    expect(await screen.findAllByText(/could not be loaded\. Boom/)).toHaveLength(2);
    client.listInspectionBookings.mockResolvedValue({ total: 0, items: [], etag: null });
    await act(async () => screen.getAllByRole("button", { name: "Try again" })[0].click());
    await act(async () => screen.getAllByRole("button", { name: "Try again" })[0]?.click());
    expect(await screen.findByText("Nothing is waiting for a decision")).toBeInTheDocument();
  });
});

// --- work queues and roster beyond one page ---------------------------------------

function queueBooking(index: number, kind: "request" | "change"): InspectionBookingRecord {
  const stamp = String(index).padStart(4, "0");
  return booking({
    id: `${kind}-${stamp}`,
    customer: `${kind === "request" ? "Requester" : "Changer"} ${stamp}`,
    start: "2027-03-03T00:00:00Z",
    end: "2027-03-03T01:00:00Z",
    inspector: kind === "request" ? null : "insp-a",
    status: kind === "request" ? "PENDING_APPROVAL" : "APPROVED",
    appointmentStatus: kind === "request" ? null : "CONFIRMED",
    change: kind === "change" ? "PENDING_ADMIN_APPROVAL" : undefined
  });
}

function serveQueues(requestTotal: number, changeTotal: number) {
  const requests = Array.from({ length: requestTotal }, (_, index) => queueBooking(index, "request"));
  const changes = Array.from({ length: changeTotal }, (_, index) => queueBooking(index, "change"));
  const calls: Array<{ kind: "requests" | "changes"; offset: number; limit: number }> = [];
  client.listInspectionBookings.mockImplementation(
    async (options: { status?: string; hasPendingChange?: boolean; limit?: number; offset?: number }) => {
      const kind = options.hasPendingChange ? "changes" : "requests";
      const rows = kind === "changes" ? changes : requests;
      const offset = options.offset ?? 0;
      const limit = options.limit ?? 50;
      calls.push({ kind, offset, limit });
      return { total: rows.length, items: rows.slice(offset, offset + limit), etag: null };
    }
  );
  return { calls, requests, changes };
}

describe("Awaiting approval beyond one page", () => {
  const reviewButtons = () => screen.getAllByRole("button", { name: /^Review / });

  it("reports the server's total, not how many happen to be loaded", async () => {
    const served = serveQueues(137, 120);
    const user = userEvent.setup();
    renderWorkspace();
    await ready();
    await user.click(screen.getByRole("tab", { name: /Awaiting approval/ }));

    expect(await screen.findByRole("heading", { name: "New booking requests (137)" })).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Reschedule requests (120)" })).toBeInTheDocument();
    expect(screen.getByText("Showing 50 of 137")).toBeInTheDocument();
    expect(screen.getByText("Showing 50 of 120")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Load more booking requests \(87 not yet shown\)/ })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Load more reschedule requests \(70 not yet shown\)/ })).toBeInTheDocument();
    // The first page is a page: nothing pretends the queue ends at what was fetched.
    expect(served.calls.every((call) => call.limit <= 50)).toBe(true);
  });

  it("reaches every record exactly once by loading more, independently per queue", async () => {
    const served = serveQueues(137, 120);
    const user = userEvent.setup();
    renderWorkspace();
    await ready();
    await user.click(screen.getByRole("tab", { name: /Awaiting approval/ }));
    await screen.findByRole("heading", { name: "New booking requests (137)" });
    const loadMoreRequests = () => screen.queryByRole("button", { name: /Load more booking requests/ });

    await user.click(loadMoreRequests() as HTMLElement);
    await screen.findByText("Showing 100 of 137");
    expect(screen.getByText("Showing 50 of 120")).toBeInTheDocument(); // the other queue did not move
    await user.click(loadMoreRequests() as HTMLElement);
    await screen.findByText("Showing 137 of 137");
    expect(loadMoreRequests()).not.toBeInTheDocument();

    const names = reviewButtons().map((button) => button.getAttribute("aria-label"));
    expect(new Set(names).size).toBe(names.length); // no duplicates
    const requestNames = names.filter((name) => name?.includes("request from"));
    expect(requestNames).toHaveLength(137);
    for (let index = 0; index < 137; index += 1) {
      expect(requestNames).toContain(
        `Review request from Requester ${String(index).padStart(4, "0")} at Botany`
      ); // none skipped
    }

    await user.click(screen.getByRole("button", { name: /Load more reschedule requests/ }));
    await screen.findByText("Showing 100 of 120");
    const pages = (kind: string) =>
      served.calls.filter((call) => call.kind === kind && call.limit === 50).map((call) => call.offset);
    expect(pages("requests")).toEqual([0, 50, 100]);
    expect(pages("changes")).toEqual([0, 50]);
  });

  it("keeps what is loaded when a later page fails, and carries on from there on retry", async () => {
    const served = serveQueues(137, 3);
    const original = client.listInspectionBookings.getMockImplementation()!;
    let failNext = false;
    client.listInspectionBookings.mockImplementation(async (options: { offset?: number; hasPendingChange?: boolean }) => {
      if (failNext && (options.offset ?? 0) === 50 && !options.hasPendingChange) {
        failNext = false;
        throw new Error("Gateway timeout");
      }
      return original(options);
    });
    const user = userEvent.setup();
    renderWorkspace();
    await ready();
    await user.click(screen.getByRole("tab", { name: /Awaiting approval/ }));
    await screen.findByText("Showing 50 of 137");

    failNext = true;
    await user.click(screen.getByRole("button", { name: /Load more booking requests/ }));
    const alert = await screen.findByText(/the 50 already loaded are still shown/);
    expect(alert).toHaveTextContent("Gateway timeout");
    expect(reviewButtons().filter((button) => button.getAttribute("aria-label")?.includes("request from"))).toHaveLength(50);

    await user.click(screen.getByRole("button", { name: "Try again" }));
    await screen.findByText("Showing 100 of 137");
    const names = reviewButtons().map((button) => button.getAttribute("aria-label"));
    expect(new Set(names).size).toBe(names.length);
    expect(
      served.calls.filter((call) => call.kind === "requests" && call.limit === 50).map((call) => call.offset)
    ).toEqual([0, 50]); // the failed attempt at 50 never reached the server; the retry resumed there
  });

  it("shows the badge from the server totals before the tab is ever opened", async () => {
    const served = serveQueues(137, 120);
    renderWorkspace();
    await ready();
    expect(await screen.findByLabelText("257 waiting")).toBeInTheDocument();
    // Counting needed no more than a one-row read of each queue.
    expect(served.calls.every((call) => call.limit === 1)).toBe(true);
  });
});

describe("the inspector roster beyond one page", () => {
  function serveUsers(activeInspectors: number) {
    const users = [
      ...Array.from({ length: activeInspectors }, (_, index) => ({
        id: `ins-${String(index).padStart(3, "0")}`,
        displayName: `Inspector ${String(index).padStart(3, "0")}`,
        role: "INSPECTOR",
        accountStatus: "ACTIVE"
      })),
      ...Array.from({ length: 12 }, (_, index) => ({
        id: `off-${index}`,
        displayName: `Retired ${index}`,
        role: "INSPECTOR",
        accountStatus: "DISABLED"
      })),
      ...Array.from({ length: 25 }, (_, index) => ({
        id: `adm-${index}`,
        displayName: `Office ${index}`,
        role: "HMS_ADMIN",
        accountStatus: "ACTIVE"
      }))
    ];
    const calls: Array<{ limit: number; after: string | undefined }> = [];
    client.listAdminUsers.mockImplementation(async (options: { limit: number; after?: string }) => {
      calls.push({ limit: options.limit, after: options.after });
      const start = options.after === undefined ? 0 : users.findIndex((u) => u.id === options.after) + 1;
      // A user at a page boundary can appear on two pages; the roster must still list them once.
      const items = users.slice(Math.max(start - (start > 0 ? 1 : 0), 0), start + options.limit);
      return { total: users.length, items, nextAfter: users.length - start > options.limit ? items[items.length - 1].id : null };
    });
    return { calls, users };
  }

  const filterOptions = async () =>
    within(screen.getByRole("group", { name: "Schedule filters" }).querySelector("select") as HTMLElement)
      .getAllByRole("option")
      .map((option) => option.textContent);

  it("pages through every active inspector with bounded requests, once", async () => {
    const served = serveUsers(130);
    const user = userEvent.setup();
    renderWorkspace();
    await ready();
    await waitFor(() => expect(served.calls.length).toBe(Math.ceil(167 / 100)));
    expect(served.calls.every((call) => call.limit <= 100)).toBe(true);
    expect(served.calls.map((call) => call.after)).toEqual([undefined, "ins-099"]);

    const options = await waitFor(async () => {
      const found = await filterOptions();
      expect(found).toContain("Inspector 129");
      return found;
    });
    expect(options.filter((name) => name === "Inspector 129")).toHaveLength(1); // not duplicated
    expect(options.filter((name) => name?.startsWith("Inspector "))).toHaveLength(130);
    expect(options.some((name) => name?.startsWith("Retired"))).toBe(false);
    expect(options.some((name) => name?.startsWith("Office"))).toBe(false);

    // Moving through dates does not read the whole roster again.
    await user.click(screen.getByRole("button", { name: "Next day" }));
    await user.click(screen.getByRole("button", { name: "Previous day" }));
    expect(served.calls).toHaveLength(2);
  });

  it("offers an inspector from a later page for assignment and for reschedule", async () => {
    serveUsers(130);
    client.approveInspectionBooking.mockResolvedValue(undefined);
    client.listInspectionAvailability.mockResolvedValue([
      { quoteId: "quote-1", startsAt: "2027-03-08T01:00:00Z", endsAt: "2027-03-08T02:00:00Z", expiresAt: "2027-03-01T05:00:00Z" }
    ]);
    client.requestInspectionBookingReschedule.mockResolvedValue({ id: "chg" });
    const user = userEvent.setup();
    renderWorkspace();
    await ready();
    await waitFor(async () => expect(await filterOptions()).toContain("Inspector 129"));

    // Assignment
    await user.click(screen.getByRole("button", { name: /Unassigned, Awaiting approval/ }));
    let drawer = await screen.findByRole("dialog");
    await choose(user, within(drawer).getByLabelText("Inspector to assign"), "ins-129");
    await user.click(within(drawer).getByRole("button", { name: "Assign & approve" }));
    await waitFor(() => expect(client.approveInspectionBooking).toHaveBeenCalledWith("b4", "ins-129"));
    await user.click(within(drawer).getByRole("button", { name: "Close appointment details" }));

    // Reschedule / reassignment
    await user.click(screen.getByRole("button", { name: /Orica, Kwinana, Ben Brook/ }));
    drawer = await screen.findByRole("dialog");
    await user.click(within(drawer).getByRole("button", { name: "Request reschedule" }));
    const form = (await screen.findByRole("heading", { name: "Request reschedule" })).closest("form") as HTMLElement;
    fireEvent.change(within(form).getByLabelText("Preferred inspection date"), { target: { value: "2027-03-08" } });
    await choose(user, await within(form).findByLabelText("Available inspection time"), "quote-1");
    const picker = within(form).getByLabelText("Inspector for rescheduled inspection");
    const offered = await openList(user, picker);
    expect(within(offered).getAllByRole("option", { name: "Inspector 129" })).toHaveLength(1);
    await user.keyboard("{Escape}");
    await choose(user, picker, "ins-129");
    await user.click(within(form).getByRole("button", { name: "Request reschedule" }));
    await waitFor(() =>
      expect(client.requestInspectionBookingReschedule).toHaveBeenCalledWith(
        "b3",
        expect.objectContaining({ inspectorUserId: "ins-129" })
      )
    );
  });

  it("keeps what loaded, and the inspectors seen in the schedule, when a roster page fails", async () => {
    serveUsers(130);
    const original = client.listAdminUsers.getMockImplementation()!;
    let failed = false;
    client.listAdminUsers.mockImplementation(async (options: { limit: number; after?: string }) => {
      if (options.after !== undefined && !failed) {
        failed = true;
        throw new Error("Users unavailable");
      }
      return original(options);
    });
    const user = userEvent.setup();
    renderWorkspace();
    await ready();
    expect(await screen.findByText(/Not every inspector could be loaded/)).toHaveTextContent("Users unavailable");
    const partial = await filterOptions();
    expect(partial).toContain("Inspector 099"); // first page
    expect(partial).not.toContain("Inspector 129"); // second page missing
    expect(partial).toContain("Ada Archer"); // still represented from the schedule

    await user.click(within(screen.getByText(/Not every inspector could be loaded/).closest("div") as HTMLElement).getByRole("button", { name: /Try again/ }));
    await waitFor(async () => expect(await filterOptions()).toContain("Inspector 129"));
  });
});

describe("Pending badge", () => {
  const badge = () => screen.queryByLabelText(/\d+ waiting/);

  it("stays hidden while either count read has failed, rather than understating the queue", async () => {
    client.listInspectionBookings.mockImplementation(async (options: { hasPendingChange?: boolean }) => {
      if (options.hasPendingChange) throw new Error("Count unavailable");
      return { total: 4, items: [], etag: null };
    });
    renderWorkspace();
    await ready();
    await waitFor(() => expect(client.listInspectionBookings).toHaveBeenCalledTimes(2));
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(badge()).toBeNull();
  });

  it("shows the sum once both totals are known", async () => {
    serveQueues(4, 3);
    renderWorkspace();
    await ready();
    expect(await screen.findByLabelText("7 waiting")).toBeInTheDocument();
  });
});

// --- final calendar polish: keyboard, small screens, crowded lanes, hard dates ----------

describe("view tabs and the folding filters", () => {
  it("is one tab stop: arrows, Home and End move between views and the panel follows", async () => {
    const user = userEvent.setup();
    renderWorkspace();
    await ready();
    const calendar = screen.getByRole("tab", { name: "Calendar" });
    const list = screen.getByRole("tab", { name: "List" });
    expect(calendar).toHaveAttribute("tabindex", "0");
    expect(list).toHaveAttribute("tabindex", "-1");

    calendar.focus();
    await user.keyboard("{ArrowRight}");
    expect(list).toHaveFocus();
    expect(list).toHaveAttribute("aria-selected", "true");
    expect(screen.getByRole("tabpanel")).toHaveAccessibleName("List");

    await user.keyboard("{End}");
    expect(screen.getByRole("tab", { name: /^Awaiting approval/ })).toHaveFocus();
    await user.keyboard("{ArrowRight}");
    expect(calendar).toHaveFocus(); // wraps round
    await user.keyboard("{ArrowLeft}");
    expect(screen.getByRole("tab", { name: /^Awaiting approval/ })).toHaveFocus();
    await user.keyboard("{Home}");
    expect(calendar).toHaveFocus();
    expect(screen.getByRole("tabpanel")).toHaveAccessibleName("Calendar");
  });

  it("lets small screens open and close the filters, announcing the state and the active count", async () => {
    const user = userEvent.setup();
    renderWorkspace();
    await ready();
    const toggle = screen.getByRole("button", { name: "Filters" });
    expect(toggle).toHaveAttribute("aria-expanded", "false");
    const filters = screen.getByRole("group", { name: "Schedule filters" });
    expect(toggle).toHaveAttribute("aria-controls", expect.stringContaining(filters.id));
    expect(filters).not.toHaveClass("is-open");

    await user.click(toggle);
    expect(toggle).toHaveAttribute("aria-expanded", "true");
    expect(filters).toHaveClass("is-open");
    await choose(user, within(filters).getByLabelText("Status"), "pending");
    expect(screen.getByRole("button", { name: "Filters (1)" })).toBeInTheDocument();
  });
});

describe("crowded lanes and hard dates", () => {
  const overlapping = (index: number) =>
    booking({
      id: `o${index}`,
      customer: `Customer ${index}`,
      customerId: `cust-${index}`,
      start: "2027-03-01T03:00:00Z",
      end: "2027-03-01T04:00:00Z",
      inspector: null,
      status: "PENDING_APPROVAL",
      appointmentStatus: null
    });

  it("keeps visits that overlap separately clickable and gives the lane room for all of them", async () => {
    client.listInspectionSchedule.mockResolvedValue(scheduleResult([overlapping(1), overlapping(2), overlapping(3)]));
    renderWorkspace();
    await ready();
    const names = ["Customer 1", "Customer 2", "Customer 3"];
    for (const name of names) {
      expect(screen.getByRole("button", { name: new RegExp(`${name},.*Unassigned, Awaiting approval`) })).toBeInTheDocument();
    }
    // Three side by side need three readable widths, not a third of one narrow lane.
    const grid = screen.getByRole("group", { name: /Dispatch schedule for/ });
    expect(grid.style.getPropertyValue("--grid-lanes")).toContain(`${3 * 124}px`);
    expect(grid.style.getPropertyValue("--grid-min")).toContain(`${3 * 124}px`);
  });

  it("does not widen a lane that has no overlap", async () => {
    client.listInspectionSchedule.mockResolvedValue(scheduleResult([confirmedA]));
    renderWorkspace();
    await ready();
    const grid = screen.getByRole("group", { name: /Dispatch schedule for/ });
    expect(grid.style.getPropertyValue("--grid-lanes")).toContain("max(var(--lane-min), 124px)");
  });

  it("keeps long customer, location and inspector names whole for assistive technology", async () => {
    const customer = "Vopak Terminals Australia Pty Ltd Port Botany Bulk Liquids Division";
    const location = "Port Botany Bulk Liquids Terminal Berth 4 Extended Name";
    client.listInspectionSchedule.mockResolvedValue(
      scheduleResult([booking({ id: "long", customer, location, start: "2027-03-01T00:00:00Z", end: "2027-03-01T01:00:00Z" })])
    );
    renderWorkspace();
    await ready();
    const block = screen.getByRole("button", { name: new RegExp(`${customer}, ${location}, Ada Archer, Confirmed`) });
    expect(block).toHaveTextContent(customer); // truncation is CSS only; the text is all there
  });

  it("widens the day to fit early and late visits, in the visit's own wall-clock time", async () => {
    client.listInspectionSchedule.mockResolvedValue(
      scheduleResult([
        booking({ id: "early", start: "2027-02-28T17:30:00Z", end: "2027-02-28T18:30:00Z", snapshot: ["2027-03-01T04:30:00", "2027-03-01T05:30:00"] }),
        booking({ id: "late", customer: "Shell", customerId: "cust-shell", start: "2027-03-01T10:00:00Z", end: "2027-03-01T11:30:00Z", snapshot: ["2027-03-01T21:00:00", "2027-03-01T22:30:00"] })
      ])
    );
    renderWorkspace();
    await ready();
    const grid = screen.getByRole("group", { name: /Dispatch schedule for/ });
    expect(within(grid).getByText("4:00 am")).toBeInTheDocument();
    expect(within(grid).getByText("10:00 pm")).toBeInTheDocument();
    expect(within(grid).getByRole("button", { name: /4:30 am to 5:30 am/ })).toBeInTheDocument();
    expect(within(grid).getByRole("button", { name: /9:00 pm to 10:30 pm/ })).toBeInTheDocument();
  });

  it("shows a visit that runs past midnight on both of the days it touches", async () => {
    // 23:30 to 00:30 Sydney time across 1 and 2 March.
    const overnight = booking({
      id: "night",
      start: "2027-03-01T12:30:00Z",
      end: "2027-03-01T13:30:00Z",
      snapshot: ["2027-03-01T23:30:00", "2027-03-02T00:30:00"]
    });
    client.listInspectionSchedule.mockResolvedValue(scheduleResult([overnight]));
    const user = userEvent.setup();
    renderWorkspace();
    await ready();
    expect(screen.getByRole("button", { name: /Monday 1 March, 11:30 pm to 12:30 am/ })).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Next day" }));
    await waitFor(() => expect(screen.getByRole("group", { name: /Dispatch schedule for Tuesday 2 March/ })).toBeInTheDocument());
    expect(screen.getByRole("button", { name: /Tuesday 2 March, 11:30 pm to 12:30 am/ })).toBeInTheDocument();
  });

  it("lays out the 23-hour spring-forward day without a missing or repeated hour", async () => {
    // Sunday 3 October 2027: at 2:00 am the clocks go forward to 3:00 am.
    client.listInspectionSchedule.mockResolvedValue(
      scheduleResult([
        booking({ id: "spring", start: "2027-10-02T14:30:00Z", end: "2027-10-02T15:30:00Z", snapshot: ["2027-10-03T00:30:00", "2027-10-03T01:30:00"] })
      ])
    );
    renderWorkspace({ initialDate: "2027-10-03" });
    const grid = await screen.findByRole("group", { name: /Dispatch schedule for Sunday 3 October/ });
    const hours = Array.from(grid.querySelectorAll(".time-grid__hours span")).map((span) => span.textContent);
    expect(hours.slice(0, 3)).toEqual(["12:00 am", "1:00 am", "3:00 am"]);
    expect(hours).not.toContain("2:00 am"); // that hour does not exist on this date
    expect(hours).toContain("3:00 am");
    expect(new Set(hours).size).toBe(hours.length);
  });
});

describe("drawer focus and back-out", () => {
  it("lets a confirm step be abandoned without calling the server", async () => {
    const user = userEvent.setup();
    renderWorkspace();
    await ready();
    await user.click(screen.getByRole("button", { name: /Unassigned, Awaiting approval/ }));
    let drawer = await screen.findByRole("dialog");
    await user.click(within(drawer).getByRole("button", { name: "Decline" }));
    await user.click(within(drawer).getByRole("button", { name: "Keep request" }));
    expect(within(drawer).getByRole("button", { name: "Decline" })).toBeInTheDocument();
    expect(client.rejectInspectionBooking).not.toHaveBeenCalled();

    await user.click(within(drawer).getByRole("button", { name: "Close appointment details" }));
    await user.click(screen.getByRole("button", { name: /Orica, Kwinana, Ben Brook/ }));
    drawer = await screen.findByRole("dialog");
    await user.click(within(drawer).getByRole("button", { name: "Cancel booking" }));
    await user.click(within(drawer).getByRole("button", { name: "Keep booking" }));
    expect(within(drawer).getByRole("button", { name: "Cancel booking" })).toBeInTheDocument();
    expect(client.cancelInspectionBooking).not.toHaveBeenCalled();
  });

  it("returns focus to the open view's tab when the opening request has left the queue", async () => {
    client.approveInspectionBooking.mockResolvedValue(undefined);
    let waiting = [pending];
    client.listInspectionBookings.mockImplementation(async (options: { hasPendingChange?: boolean }) =>
      options.hasPendingChange ? { total: 0, items: [], etag: null } : { total: waiting.length, items: waiting, etag: null }
    );
    const user = userEvent.setup();
    renderWorkspace();
    await ready();
    await user.click(screen.getByRole("tab", { name: /^Awaiting approval/ }));
    await user.click(await screen.findByRole("button", { name: /Review request from Vopak/ }));
    const drawer = await screen.findByRole("dialog");
    await choose(user, within(drawer).getByLabelText("Inspector to assign"), "insp-a");
    waiting = [];
    await user.click(within(drawer).getByRole("button", { name: "Assign & approve" }));
    await within(drawer).findByText("Booking approved and inspector assigned.");
    await waitFor(() => expect(screen.queryByRole("button", { name: /Review request from Vopak/ })).not.toBeInTheDocument());

    await user.keyboard("{Escape}");
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    expect(screen.getByRole("tab", { name: /^Awaiting approval/ })).toHaveFocus();
  });

  it("keeps keyboard focus in the drawer when an action removes the focused button", async () => {
    const approved = booking({ id: "b4", start: "2027-03-01T03:00:00Z", end: "2027-03-01T04:00:00Z", inspector: "insp-a" });
    client.approveInspectionBooking.mockImplementation(async () => {
      client.listInspectionSchedule.mockResolvedValue(
        scheduleResult(everything.map((item) => (item.id === "b4" ? approved : item)))
      );
    });
    client.getInspectionBooking.mockResolvedValue(approved);
    const user = userEvent.setup();
    renderWorkspace();
    await ready();
    await user.click(screen.getByRole("button", { name: /Unassigned, Awaiting approval/ }));
    const drawer = await screen.findByRole("dialog");
    await choose(user, within(drawer).getByLabelText("Inspector to assign"), "insp-a");
    await user.click(within(drawer).getByRole("button", { name: "Assign & approve" }));
    await within(drawer).findByText("Booking approved and inspector assigned.");
    await waitFor(() => expect(within(drawer).queryByRole("button", { name: "Assign & approve" })).not.toBeInTheDocument());

    expect(drawer).toContainElement(document.activeElement as HTMLElement);
    await user.keyboard("{Escape}"); // still reaches the drawer
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
  });

  it("behaves as a modal on a phone-width screen: Tab wraps inside the drawer", async () => {
    vi.stubGlobal("matchMedia", (query: string) => ({ matches: true, media: query, addEventListener: vi.fn(), removeEventListener: vi.fn() }));
    try {
      const user = userEvent.setup();
      renderWorkspace();
      await ready();
      await user.click(screen.getByRole("button", { name: /Unassigned, Awaiting approval/ }));
      const drawer = await screen.findByRole("dialog");
      expect(drawer).toHaveAttribute("aria-modal", "true");
      const close = within(drawer).getByRole("button", { name: "Close appointment details" });
      const decline = within(drawer).getByRole("button", { name: "Decline" });
      decline.focus();
      await user.tab();
      expect(close).toHaveFocus(); // from the last control back to the first
      await user.tab({ shift: true });
      expect(decline).toHaveFocus();
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it("disables every action while one is in flight, so nothing is submitted twice", async () => {
    let finish: () => void = () => undefined;
    client.approveInspectionBooking.mockImplementation(() => new Promise<void>((resolve) => { finish = resolve; }));
    const user = userEvent.setup();
    renderWorkspace();
    await ready();
    await user.click(screen.getByRole("button", { name: /Unassigned, Awaiting approval/ }));
    const drawer = await screen.findByRole("dialog");
    await choose(user, within(drawer).getByLabelText("Inspector to assign"), "insp-a");
    const assign = within(drawer).getByRole("button", { name: "Assign & approve" });
    await user.click(assign);
    await waitFor(() => expect(assign).toBeDisabled());
    expect(within(drawer).getByRole("button", { name: "Decline" })).toBeDisabled();
    await user.click(assign);
    expect(client.approveInspectionBooking).toHaveBeenCalledTimes(1);
    await act(async () => finish());
  });
});

describe("Change inspector in the appointment drawer", () => {
  async function openDrawer(user: ReturnType<typeof userEvent.setup>, name: RegExp = /Orica, Kwinana, Ben Brook, Confirmed/) {
    renderWorkspace();
    await ready();
    await user.click(screen.getByRole("button", { name }));
    return screen.findByRole("dialog", { name: /Orica · Kwinana/ });
  }
  const pickInspector = async (user: ReturnType<typeof userEvent.setup>, name: string) => {
    await user.click(within(changeDialog()).getByRole("combobox", { name: /New inspector/ }));
    await user.click(within(changeDialog()).getByRole("option", { name: new RegExp(name) }));
  };
  const changeDialog = () => screen.getByRole("dialog", { name: "Change inspector" });
  beforeEach(() => client.getInspectorAvailability.mockResolvedValue({ eligible: true, blockedReason: null, available: true, reason: null, suggestedInspectorIds: [] }));

  it("shows the assigned inspector with Change inspector beside it, and only a replacement can be chosen", async () => {
    const user = userEvent.setup();
    const drawer = await openDrawer(user);
    expect(within(drawer).getByText("Assigned inspector")).toBeInTheDocument();
    expect(within(drawer).getByText("Ben Brook")).toBeInTheDocument();
    // The old "Reassign inspector" / "Confirm reassignment" two-step is gone from the drawer.
    expect(within(drawer).queryByRole("button", { name: /Reassign inspector|Confirm reassignment/ })).not.toBeInTheDocument();

    await user.click(within(drawer).getByRole("button", { name: "Change inspector" }));
    const box = within(changeDialog());
    expect(box.getByText(/appointment date, time, location and assets stay the same/i)).toBeInTheDocument();
    await user.click(box.getByRole("combobox", { name: /New inspector/ }));
    const options = box.getAllByRole("option").map((option) => option.querySelector("span")?.textContent?.trim());
    expect(options).toContain("Ada Archer");
    expect(options).not.toContain("Ben Brook");
    expect(client.reassignInspectionBookingInspector).not.toHaveBeenCalled();
  });

  it("warns inside the dialog when the chosen inspector is booked, and does not save", async () => {
    client.getInspectorAvailability.mockResolvedValue({ eligible: true, blockedReason: null, available: false, reason: "inspector_busy", suggestedInspectorIds: [] });
    const user = userEvent.setup();
    const drawer = await openDrawer(user);
    await user.click(within(drawer).getByRole("button", { name: "Change inspector" }));
    await pickInspector(user, "Ada Archer");
    expect(await within(changeDialog()).findByText(/already scheduled during the selected time/)).toBeInTheDocument();
    expect(within(changeDialog()).getByRole("button", { name: "Save change" })).toBeDisabled();
    expect(client.reassignInspectionBookingInspector).not.toHaveBeenCalled();
  });

  it("a saved change stays a success when the follow-up refresh fails, and says the view is stale", async () => {
    client.reassignInspectionBookingInspector.mockResolvedValue({ ...perthB, inspectorUserId: "insp-a" });
    const user = userEvent.setup();
    const drawer = await openDrawer(user);
    await user.click(within(drawer).getByRole("button", { name: "Change inspector" }));
    await pickInspector(user, "Ada Archer");
    client.getInspectionBooking.mockRejectedValue(new Error("offline"));
    await user.click(within(changeDialog()).getByRole("button", { name: "Save change" }));

    await waitFor(() => expect(screen.queryByRole("dialog", { name: "Change inspector" })).not.toBeInTheDocument());
    expect(client.reassignInspectionBookingInspector).toHaveBeenCalledTimes(1);
    expect(await screen.findByText(/could not be refreshed/)).toBeInTheDocument();
    expect(screen.queryByText(/could not be reassigned/)).not.toBeInTheDocument();
  });

  it("a refusal whose recovery reload also fails still shows the refusal and leaves the dialog usable", async () => {
    const { HmsApiError } = await import("../api/hmsClient");
    client.reassignInspectionBookingInspector.mockRejectedValue(new HmsApiError(409, "conflict", "That inspector already has an appointment at this time.", null));
    const user = userEvent.setup();
    const drawer = await openDrawer(user);
    await user.click(within(drawer).getByRole("button", { name: "Change inspector" }));
    await pickInspector(user, "Ada Archer");
    client.getInspectionBooking.mockRejectedValue(new Error("offline"));
    await user.click(within(changeDialog()).getByRole("button", { name: "Save change" }));

    expect(await within(changeDialog()).findByText(/already has an appointment/)).toBeInTheDocument();
    // Not stuck on "Saving…": the choice is kept and Save works again.
    await waitFor(() => expect(within(changeDialog()).getByRole("button", { name: "Save change" })).toBeEnabled());
    expect(within(changeDialog()).getByRole("combobox", { name: /New inspector/ })).toHaveTextContent("Ada Archer");
  });

  it("saves through the existing reassignment call and closes on success", async () => {
    client.reassignInspectionBookingInspector.mockResolvedValue({ ...perthB, inspectorUserId: "insp-a" });
    const user = userEvent.setup();
    const drawer = await openDrawer(user);
    await user.click(within(drawer).getByRole("button", { name: "Change inspector" }));
    await pickInspector(user, "Ada Archer");
    await user.click(within(changeDialog()).getByRole("button", { name: "Save change" }));

    await waitFor(() => expect(client.reassignInspectionBookingInspector).toHaveBeenCalledWith("b3", "insp-a"));
    await waitFor(() => expect(screen.queryByRole("dialog", { name: "Change inspector" })).not.toBeInTheDocument());
  });

  it.each([
    [409, "That inspector already has an appointment at this time."],
    [403, "You do not have permission to do this."],
    [409, "Inspector cannot be changed after inspection work has been submitted or approved."]
  ])("a %i refusal (%s) keeps the dialog open with the replacement still chosen", async (status, message) => {
    const { HmsApiError } = await import("../api/hmsClient");
    client.reassignInspectionBookingInspector.mockRejectedValue(new HmsApiError(status, "refused", message, null));
    const user = userEvent.setup();
    const drawer = await openDrawer(user);
    await user.click(within(drawer).getByRole("button", { name: "Change inspector" }));
    await pickInspector(user, "Ada Archer");
    await user.click(within(changeDialog()).getByRole("button", { name: "Save change" }));

    expect(await within(changeDialog()).findByText(new RegExp(message.replace(/[.]/g, "\\.")))).toBeInTheDocument();
    expect(within(changeDialog()).getByRole("combobox", { name: /New inspector/ })).toHaveTextContent("Ada Archer");
  });

  it("Escape closes only the dialog, not the drawer behind it", async () => {
    const user = userEvent.setup();
    const drawer = await openDrawer(user);
    await user.click(within(drawer).getByRole("button", { name: "Change inspector" }));
    await user.keyboard("{Escape}");
    expect(screen.queryByRole("dialog", { name: "Change inspector" })).not.toBeInTheDocument();
    expect(screen.getByRole("dialog", { name: /Orica · Kwinana/ })).toBeInTheDocument();
  });

  it("says why it is unavailable while a reschedule is pending, rather than hiding the control", async () => {
    const waiting = booking({
      id: "b6", customer: "Orica", customerId: "cust-orica", location: "Kwinana", locationId: "loc-kwinana", zone: PERTH,
      inspector: "insp-b", start: "2027-03-01T01:00:00Z", end: "2027-03-01T03:00:00Z", change: "PENDING_CUSTOMER_CONFIRMATION"
    });
    client.listInspectionSchedule.mockResolvedValue(scheduleResult([waiting]));
    client.getInspectionBooking.mockResolvedValue(waiting);
    const user = userEvent.setup();
    const drawer = await openDrawer(user, /Orica, Kwinana, Ben Brook/);
    expect(within(drawer).getByText("Cannot change inspector while a reschedule is pending.")).toBeInTheDocument();
    expect(within(drawer).queryByRole("button", { name: "Change inspector" })).not.toBeInTheDocument();
  });

  it("is not offered to someone who cannot approve bookings", async () => {
    renderWorkspace({ canApproveBookings: false });
    await ready();
    const user = userEvent.setup();
    await user.click(screen.getByRole("button", { name: /Orica, Kwinana, Ben Brook, Confirmed/ }));
    const drawer = await screen.findByRole("dialog", { name: /Orica · Kwinana/ });
    expect(within(drawer).queryByRole("button", { name: "Change inspector" })).not.toBeInTheDocument();
  });
});
