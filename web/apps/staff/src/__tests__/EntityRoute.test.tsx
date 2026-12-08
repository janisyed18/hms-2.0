import { act, render, renderHook, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { AssetsWorkspace } from "../components/AssetsWorkspace";
import { CustomerPortalWorkspace } from "../components/CustomerPortalWorkspace";
import type { AssetRecord, StaffSession } from "../domain/types";
import { useInspectionsWorkspace } from "../hooks/useInspectionsWorkspace";

const client = vi.hoisted(() => ({
  listAssets: vi.fn(),
  getAsset: vi.fn(),
  getInspection: vi.fn(),
  createInspection: vi.fn(),
  getAssetWorkflow: vi.fn(),
  listCustomers: vi.fn(),
  listProducts: vi.fn(),
  getAssetConfigurationOptions: vi.fn(),
  listInspections: vi.fn(),
  listAllAssets: vi.fn(),
  listInspectionBookings: vi.fn(),
  listCertificates: vi.fn(),
  listNotifications: vi.fn(),
  listRetestSchedules: vi.fn()
}));

vi.mock("../api/hmsClient", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../api/hmsClient")>()),
  createHmsClient: () => client
}));

const blankEnd = { fitting: "", size: "", nominalBore: null, material: null, coupling: null, couplingAddOn: null, attachMethod: null };
const asset = (id: string, name: string) => ({
  id, assetNumber: `HMS-${id}`, assetName: name, customerSerialNo: "SN", purchaseOrderNumber: null, tag: null,
  lifecycleStatus: "IN_SERVICE", nextRetestDueAt: null, notes: null, description: null, etag: "a1", lengthM: null,
  customer: { id: "cust-1", code: "ORIC", name: "Orica" },
  product: { id: "prod-1", code: "P", name: "Hydraulic Hose", category: "Hose" },
  location: { id: "loc-1", name: "Kooragang", address1: null, address2: null, city: null, state: null, country: null },
  aEnd: blankEnd, bEnd: blankEnd, inspectionHistory: [], certificateHistory: [], pressureRating: null
}) as unknown as AssetRecord;
const list = (items: unknown[]) => ({ total: items.length, limit: 100, offset: 0, etag: null, items });

beforeEach(() => {
  for (const fn of Object.values(client)) fn.mockReset();
  client.getAssetWorkflow.mockResolvedValue({ status: "CURRENT", label: "Current", detail: "", attention: false, related: { bookingId: null, appointmentId: null, inspectionId: null, certificateId: null }, context: { scheduledAt: null, dueAt: null, certificateNumber: null }, nextAction: null });
  client.listAssets.mockResolvedValue(list([asset("1", "Main Pump Hose"), asset("2", "Spare Hose")]));
  client.listCustomers.mockResolvedValue(list([]));
  client.listProducts.mockResolvedValue(list([]));
  client.getAssetConfigurationOptions.mockResolvedValue({ materials: [], couplings: [], couplingAddOns: [], attachMethods: [], nominalBores: [] });
});

function AssetsHarness({ initial, onChange }: { initial: string | null; onChange: (id: string | null, options?: { replace?: boolean }) => void }) {
  const [routeId, setRouteId] = useState<string | null>(initial);
  return (
    <>
      <button onClick={() => setRouteId(null)} type="button">Route: Back</button>
      <button onClick={() => setRouteId("2")} type="button">Route: Forward</button>
      <AssetsWorkspace canWrite onAssetRouteChange={(id, options) => { onChange(id, options); setRouteId(id); }} routeAssetId={routeId} />
    </>
  );
}

describe("the asset detail follows the URL", () => {
  it("opens the asset a link names, from the loaded register", async () => {
    const onChange = vi.fn();
    render(<AssetsHarness initial="2" onChange={onChange} />);
    expect(await screen.findByRole("complementary", { name: "Asset detail" })).toHaveTextContent("Spare Hose");
    expect(onChange).not.toHaveBeenCalled(); // opening from the link is not a new navigation
  });

  it("fetches an asset that is not in the loaded page, and shows it", async () => {
    client.getAsset.mockResolvedValue(asset("9", "Far Hose"));
    render(<AssetsHarness initial="9" onChange={vi.fn()} />);
    expect(await screen.findByRole("complementary", { name: "Asset detail" })).toHaveTextContent("Far Hose");
    expect(client.getAsset).toHaveBeenCalledWith("9");
  });

  it("shows nothing for an asset that cannot be opened, and the link stops naming it", async () => {
    client.getAsset.mockRejectedValue(new Error("404"));
    const onChange = vi.fn();
    render(<AssetsHarness initial="gone" onChange={onChange} />);
    await waitFor(() => expect(onChange).toHaveBeenCalledWith(null, { replace: true }));
    expect(screen.queryByRole("complementary", { name: "Asset detail" })).toBeNull();
    expect(await screen.findByText("The selected asset could not be opened.")).toBeInTheDocument();
  });

  it("tells the URL when the person opens and closes an asset, and closes when the URL does", async () => {
    const onChange = vi.fn();
    render(<AssetsHarness initial={null} onChange={onChange} />);
    const actor = userEvent.setup();
    await screen.findByText("Main Pump Hose");
    await actor.click(screen.getByText("Main Pump Hose"));
    await screen.findByRole("complementary", { name: "Asset detail" });
    expect(onChange).toHaveBeenCalledWith("1", undefined);

    await actor.click(screen.getByRole("button", { name: "Route: Back" }));
    await waitFor(() => expect(screen.queryByRole("complementary", { name: "Asset detail" })).toBeNull());
    await actor.click(screen.getByRole("button", { name: "Route: Forward" }));
    expect(await screen.findByRole("complementary", { name: "Asset detail" })).toHaveTextContent("Spare Hose");

    onChange.mockClear();
    await actor.click(screen.getByRole("button", { name: "Close asset detail" }));
    expect(onChange).toHaveBeenCalledWith(null, undefined);
  });
});

describe("a slow asset lookup cannot undo where the person went", () => {
  const deferred = <T,>() => {
    let resolve!: (value: T) => void;
    let reject!: (reason: unknown) => void;
    const promise = new Promise<T>((res, rej) => { resolve = res; reject = rej; });
    return { promise, resolve, reject };
  };

  function RaceHarness({ onChange }: { onChange: (id: string | null, options?: { replace?: boolean }) => void }) {
    const [routeId, setRouteId] = useState<string | null>("far-a");
    return (
      <>
        <button onClick={() => setRouteId("far-b")} type="button">Route: to B</button>
        <button onClick={() => setRouteId(null)} type="button">Route: close</button>
        <AssetsWorkspace canWrite onAssetRouteChange={(id, options) => { onChange(id, options); setRouteId(id); }} routeAssetId={routeId} />
      </>
    );
  }

  it("A pending, route moves to B, A answers last: B stays open and the URL is never pointed back at A", async () => {
    const a = deferred<AssetRecord>();
    const b = deferred<AssetRecord>();
    client.getAsset.mockImplementation((id: string) => (id === "far-a" ? a.promise : b.promise));
    const onChange = vi.fn();
    render(<RaceHarness onChange={onChange} />);
    await waitFor(() => expect(client.getAsset).toHaveBeenCalledWith("far-a"));
    await userEvent.setup().click(screen.getByRole("button", { name: "Route: to B" }));
    await waitFor(() => expect(client.getAsset).toHaveBeenCalledWith("far-b"));

    await act(async () => b.resolve(asset("far-b", "Asset B")));
    expect(await screen.findByRole("complementary", { name: "Asset detail" })).toHaveTextContent("Asset B");
    await act(async () => a.resolve(asset("far-a", "Asset A")));

    expect(screen.getByRole("complementary", { name: "Asset detail" })).toHaveTextContent("Asset B");
    expect(onChange).not.toHaveBeenCalled(); // nothing wrote A (or anything) back into the URL
  });

  it("A pending, the person closes it, A answers: it stays closed and A is not added to the URL", async () => {
    const a = deferred<AssetRecord>();
    client.getAsset.mockReturnValue(a.promise);
    const onChange = vi.fn();
    render(<RaceHarness onChange={onChange} />);
    await waitFor(() => expect(client.getAsset).toHaveBeenCalledWith("far-a"));
    await userEvent.setup().click(screen.getByRole("button", { name: "Route: close" }));
    await act(async () => a.resolve(asset("far-a", "Asset A")));

    expect(screen.queryByRole("complementary", { name: "Asset detail" })).toBeNull();
    expect(onChange).not.toHaveBeenCalled();
  });

  it("a lookup that fails after the person has moved on does not clear where they went", async () => {
    const a = deferred<AssetRecord>();
    const b = deferred<AssetRecord>();
    client.getAsset.mockImplementation((id: string) => (id === "far-a" ? a.promise : b.promise));
    const onChange = vi.fn();
    render(<RaceHarness onChange={onChange} />);
    await waitFor(() => expect(client.getAsset).toHaveBeenCalledWith("far-a"));
    await userEvent.setup().click(screen.getByRole("button", { name: "Route: to B" }));
    await act(async () => b.resolve(asset("far-b", "Asset B")));
    await screen.findByRole("complementary", { name: "Asset detail" });
    await act(async () => a.reject(new Error("404")));

    expect(screen.getByRole("complementary", { name: "Asset detail" })).toHaveTextContent("Asset B");
    expect(onChange).not.toHaveBeenCalled();
  });
});

describe("the inspection detail follows the URL", () => {
  const inspection = { id: "insp-1", status: "DRAFT", inspectionType: "ANNUAL", result: null, asset: { assetNumber: "A", tag: null }, customer: { code: "C", name: "C" }, product: { code: "P", name: "P" } };
  beforeEach(() => {
    client.listInspections.mockResolvedValue(list([inspection]));
    client.listAllAssets.mockResolvedValue(list([]));
    client.listInspectionBookings.mockResolvedValue(list([]));
  });

  it("selects the inspection a link names once the list is loaded", async () => {
    const onChange = vi.fn();
    const { result } = renderHook(() => useInspectionsWorkspace(false, "insp-1", onChange));
    await waitFor(() => expect(result.current.selectedInspection?.id).toBe("insp-1"));
    expect(onChange).not.toHaveBeenCalled();
  });

  it("asks for an inspection that is not on the loaded page by id, and opens it when that works", async () => {
    client.getInspection.mockResolvedValue({ ...inspection, id: "insp-far" });
    const onChange = vi.fn();
    const { result } = renderHook(() => useInspectionsWorkspace(false, "insp-far", onChange));
    await waitFor(() => expect(result.current.selectedInspection?.id).toBe("insp-far"));
    expect(client.getInspection).toHaveBeenCalledTimes(1);
    expect(client.getInspection).toHaveBeenCalledWith("insp-far");
    // A deep link can open a record without changing the filtered register.
    expect(result.current.inspections.map((item) => item.id)).not.toContain("insp-far");
    expect(onChange).not.toHaveBeenCalled();
  });

  it("selects nothing for an inspection that cannot be read, says so, and the link stops naming it", async () => {
    client.getInspection.mockRejectedValue(new Error("404"));
    const onChange = vi.fn();
    const { result } = renderHook(() => useInspectionsWorkspace(false, "nobody", onChange));
    await waitFor(() => expect(onChange).toHaveBeenCalledWith(null, { replace: true }));
    expect(result.current.selectedInspection).toBeNull();
    expect(result.current.notice).toMatchObject({ kind: "error", title: "Inspection unavailable" });
  });

  it("ignores a slow inspection lookup once the URL has moved on", async () => {
    let resolveFar: (value: unknown) => void = () => undefined;
    client.getInspection.mockReturnValue(new Promise((resolve) => { resolveFar = resolve; }));
    const onChange = vi.fn();
    const { result, rerender } = renderHook(({ route }: { route: string | null }) => useInspectionsWorkspace(false, route, onChange), { initialProps: { route: "insp-far" as string | null } });
    await waitFor(() => expect(client.getInspection).toHaveBeenCalled());
    rerender({ route: null });
    await act(async () => resolveFar({ ...inspection, id: "insp-far" }));
    expect(result.current.selectedInspection).toBeNull();
    expect(onChange).not.toHaveBeenCalled();
  });

  it("opens a newly created inspection and stays open while the address catches up", async () => {
    client.createInspection.mockResolvedValue({ ...inspection, id: "insp-new", status: "DRAFT" });
    const { result } = renderHook(() => {
      const [route, setRoute] = useState<string | null>(null);
      return { route, workspace: useInspectionsWorkspace(false, route, setRoute) };
    });
    await waitFor(() => expect(result.current.workspace.isLoading).toBe(false));
    await act(async () => {
      await result.current.workspace.saveInspection({ assetId: "a", inspectionType: "SERVICE", result: null, pressureTest: null });
    });
    await waitFor(() => expect(result.current.route).toBe("insp-new"));
    expect(result.current.workspace.selectedInspection?.id).toBe("insp-new");
    // Settled, not flickering between open and closed.
    await act(async () => new Promise((resolve) => setTimeout(resolve, 50)));
    expect(result.current.workspace.selectedInspection?.id).toBe("insp-new");
    expect(result.current.route).toBe("insp-new");
  });

  it("reports opening and closing to the URL and follows it back", async () => {
    const onChange = vi.fn();
    const { result, rerender } = renderHook(({ route }: { route: string | null }) => useInspectionsWorkspace(false, route, onChange), { initialProps: { route: null as string | null } });
    await waitFor(() => expect(result.current.isLoading).toBe(false));
    act(() => result.current.openDetail(inspection as never));
    expect(onChange).toHaveBeenCalledWith("insp-1");
    rerender({ route: "insp-1" });
    rerender({ route: null });
    await waitFor(() => expect(result.current.selectedInspection).toBeNull());
  });
});

describe("the customer portal asset follows the URL", () => {
  const session = { userId: "c", displayName: "Customer", roles: ["CUSTOMER_USER"], permissions: [], customerIds: ["org-1"], authMode: "dev" } as StaffSession;
  const org = { id: "org-1", code: "ORG", name: "Orica", notes: null, locations: [], contacts: [], metrics: { assetCount: 2, inServiceCount: 2 } };
  const portalAsset = (id: string) => ({ ...asset(id, "x"), assetNumber: `HMS-${id}` });

  beforeEach(() => {
    client.listCustomers.mockResolvedValue(list([org]));
    client.listAssets.mockResolvedValue(list([portalAsset("1"), portalAsset("2")]));
    client.listInspectionBookings.mockResolvedValue(list([]));
    client.listCertificates.mockResolvedValue(list([]));
    client.listInspections.mockResolvedValue(list([]));
    client.listNotifications.mockResolvedValue({ total: 0, unreadTotal: 0, items: [] });
    client.listRetestSchedules.mockResolvedValue(list([]));
  });

  const portal = (props: { customerId: string | null; assetId: string | null; onAssetChange?: () => void; onCustomerChange?: () => void }) =>
    render(<CustomerPortalWorkspace activeModule="assets" customerId={props.customerId} assetId={props.assetId} onAssetChange={props.onAssetChange ?? vi.fn()} onCustomerChange={props.onCustomerChange ?? vi.fn()} onModuleChange={vi.fn()} session={session} />);

  it("restores the asset detail named by the link", async () => {
    portal({ customerId: "org-1", assetId: "2" });
    // The name is the heading; the number stays on the page as the secondary identifier.
    const heading = await screen.findByRole("heading", { name: "x" });
    expect(heading).toBeInTheDocument();
    expect(screen.getByText(/Asset #HMS-2/)).toBeInTheDocument();
  });

  it("never shows an asset that is not among this organisation's, and the link stops naming it", async () => {
    const onAssetChange = vi.fn();
    portal({ customerId: "org-1", assetId: "someone-elses", onAssetChange });
    await waitFor(() => expect(onAssetChange).toHaveBeenCalledWith(null, { replace: true }));
    expect(screen.queryByRole("heading", { name: /HMS-someone-elses/ })).toBeNull();
    expect(await screen.findByRole("alert")).toHaveTextContent("That asset could not be found for this organisation.");
  });

  it("does not swap an organisation the account cannot see for another one", async () => {
    const onCustomerChange = vi.fn();
    portal({ customerId: "org-of-someone-else", assetId: null, onCustomerChange });
    expect(await screen.findByText("Organisation unavailable")).toBeInTheDocument();
    expect(onCustomerChange).not.toHaveBeenCalled();
    expect(client.listAssets).not.toHaveBeenCalled(); // nothing of anyone else's was asked for
  });

  it("selects the first organisation without adding a history entry when none is chosen", async () => {
    const onCustomerChange = vi.fn();
    portal({ customerId: null, assetId: null, onCustomerChange });
    await waitFor(() => expect(onCustomerChange).toHaveBeenCalledWith("org-1", { replace: true }));
  });
});

describe("the asset register's customer filter follows the URL", () => {
  function CustomerHarness({ onCustomerRouteChange }: { onCustomerRouteChange: (id: string | null) => void }) {
    const [customer, setCustomer] = useState<string | null>("cust-1");
    return (
      <>
        <button onClick={() => setCustomer(null)} type="button">Route: Back</button>
        <button onClick={() => setCustomer("cust-1")} type="button">Route: Forward</button>
        <AssetsWorkspace
          canWrite
          onCustomerRouteChange={(id) => { onCustomerRouteChange(id); setCustomer(id); }}
          routeCustomerId={customer}
          routeCustomerLabel="Orica"
        />
      </>
    );
  }
  const lastQuery = () => client.listAssets.mock.calls.at(-1)?.[0] as { customerId?: string } | undefined;

  it("applies the filter from the link, drops it when Back removes it, and re-applies it on Forward, without a loop", async () => {
    const onCustomerRouteChange = vi.fn();
    render(<CustomerHarness onCustomerRouteChange={onCustomerRouteChange} />);
    const actor = userEvent.setup();
    await waitFor(() => expect(lastQuery()?.customerId).toBe("cust-1"));

    await actor.click(screen.getByRole("button", { name: "Route: Back" }));
    await waitFor(() => expect(lastQuery()?.customerId).toBeUndefined());
    expect(screen.queryByText("Orica", { selector: ".filter-chip *, [class*=chip] *" })).toBeNull();

    await actor.click(screen.getByRole("button", { name: "Route: Forward" }));
    await waitFor(() => expect(lastQuery()?.customerId).toBe("cust-1"));
    // Only the person clearing the filter tells the URL; URL-driven changes never answer back.
    expect(onCustomerRouteChange).not.toHaveBeenCalled();
  });
});
