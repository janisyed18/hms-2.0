import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { AssetForm } from "../components/AssetForm";
import type { AssetRecord } from "../domain/types";

vi.mock("../api/hmsClient", async (original) => {
  const { lookupClient } = await import("../test/lookupClient");
  return { ...(await original<typeof import("../api/hmsClient")>()), createHmsClient: () => lookupClient };
});

const options = { materials: [], couplings: [], couplingAddOns: [], attachMethods: [], nominalBores: [] };
const blankEnd = { fitting: "", size: "", nominalBore: null, material: null, coupling: null, couplingAddOn: null, attachMethod: null };
const asset = {
  id: "asset-1", assetNumber: "MTS0001", assetName: "Test hose", customerSerialNo: "SERIAL-1",
  tag: "TAG-1", customer: { id: "c1", code: "TEST", name: "Test customer" },
  product: { id: "p1", code: "HOSE", name: "Test hose" }, location: { id: "l1", name: "Test site" },
  aEnd: blankEnd, bEnd: blankEnd
} as AssetRecord;

function renderAsset(record: AssetRecord | null, isCopy = false) {
  const onSubmit = vi.fn().mockResolvedValue(undefined);
  render(<AssetForm asset={record} configurationOptions={options} open isCopy={isCopy} onClose={vi.fn()} onSubmit={onSubmit} />);
  return onSubmit;
}

describe("Asset Tag in Add/Edit Asset", () => {
  it.each([null, asset])("starts a new or copied asset without a physical tag", async (source) => {
    renderAsset(source, source !== null);
    expect(await screen.findByRole("textbox", { name: "Asset Tag" })).toHaveValue("");
  });

  it("loads the saved physical tag independently and omits an untouched value", async () => {
    const user = userEvent.setup();
    const onSubmit = renderAsset(asset);
    expect(await screen.findByRole("textbox", { name: "Asset Tag" })).toHaveValue("TAG-1");
    expect(screen.getByRole("textbox", { name: "Serial Number" })).toHaveValue("SERIAL-1");
    await user.click(screen.getByRole("button", { name: "Save asset" }));
    await waitFor(() => expect(onSubmit).toHaveBeenCalledOnce());
    expect(onSubmit.mock.calls[0][0]).not.toHaveProperty("tag");
  });

  it.each([["", null], ["  TAG-2  ", "TAG-2"]] as const)("saves a deliberate tag edit %j", async (input, sent) => {
    const user = userEvent.setup();
    const onSubmit = renderAsset(asset);
    const tag = await screen.findByRole("textbox", { name: "Asset Tag" });
    await user.clear(tag);
    if (input) await user.type(tag, input);
    await user.click(screen.getByRole("button", { name: "Save asset" }));
    await waitFor(() => expect(onSubmit).toHaveBeenCalledOnce());
    expect(onSubmit.mock.calls[0][0]).toMatchObject({ tag: sent, serialNumber: "SERIAL-1" });
  });
});
