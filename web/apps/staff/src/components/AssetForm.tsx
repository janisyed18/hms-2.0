import { FormEvent, useEffect, useRef, useState } from "react";

import { AssetEndEditor } from "./AssetEndEditor";
import { FormGrid, FormSection } from "./forms/FormLayout";
import { FormShell } from "./forms/FormShell";
import { useDirtyTracker } from "./forms/useDirtyTracker";
import { Field } from "./interaction/FormPrimitives";
import { friendlyApiError } from "./interaction/friendlyApiError";
import { focusFirstInvalid, isBlank, useFormErrors, type FieldErrors } from "./interaction/useFormErrors";
import { customerLabel, productLabel } from "../utils/identity";
import { createHmsClient } from "../api/hmsClient";
import { useRemoteOptions } from "../hooks/useRemoteOptions";
import type {
  AssetConfigurationOptions,
  AssetEndValues,
  AssetFormValues,
  AssetRecord,
  CustomerLocation
} from "../domain/types";
import { useFocusAfterRender } from "./forms/useFocusAfterRender";
import { Combobox } from "./interaction/Combobox";
import { Select } from "./interaction/Select";

interface AssetFormProps {
  asset: AssetRecord | null;
  configurationOptions: AssetConfigurationOptions;
  open: boolean;
  isCopy?: boolean;
  onClose: () => void;
  onSubmit: (values: AssetFormValues) => Promise<void>;
}

/** Form order of the required fields, for focusing the first one that needs attention. */
const REQUIRED_ORDER = ["customerId", "locationId", "assetNumber", "productId", "hoseNominalBoreId", "tag"];

const FIELD_LABELS: Record<string, string> = {
  customerId: "Customer",
  locationId: "Location",
  assetNumber: "Asset Number",
  productId: "Product",
  hoseNominalBoreId: "Nominal Bore",
  tag: "Asset Tag"
};

/** Backend request fields to this form's fields, so a server rejection lands on the right input. */
const FIELD_MAP: Record<string, string> = {
  customer_id: "customerId",
  location_id: "locationId",
  asset_name: "assetName",
  customer_serial_no: "serialNumber",
  product_id: "productId",
  tag: "tag"
};

const blankEnd: AssetEndValues = {
  fitting: "",
  size: "",
  nominalBore: null,
  material: null,
  coupling: null,
  couplingAddOn: null,
  attachMethod: null
};

export function AssetForm({
  asset,
  configurationOptions,
  open,
  isCopy = false,
  onClose,
  onSubmit
}: AssetFormProps) {
  const [assetName, setAssetName] = useState("");
  const [assetNumber, setAssetNumber] = useState("");
  const [generateAssetNumber, setGenerateAssetNumber] = useState(true);
  const [serialNumber, setSerialNumber] = useState("");
  const [tag, setTag] = useState("");
  const [notes, setNotes] = useState("");
  const [purchaseOrderNumber, setPurchaseOrderNumber] = useState("");
  const [customerId, setCustomerId] = useState("");
  const [locationId, setLocationId] = useState("");
  const [productId, setProductId] = useState("");
  const [installationDate, setInstallationDate] = useState("");
  const [graveDate, setGraveDate] = useState("");
  const [nextInspectionDate, setNextInspectionDate] = useState("");
  const [lengthM, setLengthM] = useState("");
  const [materialId, setMaterialId] = useState("");
  const [aEnd, setAEnd] = useState<AssetEndValues>(blankEnd);
  const [bEnd, setBEnd] = useState<AssetEndValues>(blankEnd);
  const [hoseNominalBoreId, setHoseNominalBoreId] = useState("");
  const legacyBore = aEnd.nominalBore ?? bEnd.nominalBore;
  const storedBore = asset?.hoseNominalBore;
  const storedBoreMissing = storedBore && !configurationOptions.nominalBores.some((bore) => bore.id === storedBore.id);
  const [isSubmitting, setSubmitting] = useState(false);
  const [submitError, setSubmitError] = useState<string | null>(null);
  const { errors, setErrors, clearError, clearAll } = useFormErrors();
  const formRef = useRef<HTMLFormElement>(null);
  const submitLock = useRef(false);
  const focusAfterRender = useFocusAfterRender();
  const { dirty, markClean, touch } = useDirtyTracker(JSON.stringify([tag,
    customerId, locationId, assetName, assetNumber, generateAssetNumber, serialNumber, notes, purchaseOrderNumber, installationDate, graveDate,
    nextInspectionDate, lengthM, productId, materialId, hoseNominalBoreId, aEnd, bEnd
  ]));
  useEffect(() => { dirtyRef.current = dirty; });

  // The form re-seeds when it opens or is pointed at a different record, never because the same record
  // arrived again from a list refresh. A refreshed copy of the record only replaces a form nobody has
  // edited. Each seeding starts a new session so a slow save for the previous record is ignored.
  const sourceKey = open ? `${asset?.id ?? "new"}:${isCopy ? "copy" : "edit"}` : null;
  const sourceSignature = JSON.stringify(asset ?? null);
  const dirtyRef = useRef(false);
  const installationTouched = useRef(false);
  const seededKey = useRef<string | null>(null);
  const session = useRef(0);

  useEffect(() => {
    if (sourceKey === null) {
      seededKey.current = null;
      return;
    }
    if (seededKey.current === sourceKey && dirtyRef.current) return;
    seededKey.current = sourceKey;
    session.current += 1;
    submitLock.current = false;
    setSubmitting(false);
    setSubmitError(null);
    clearAll();
    setAssetName(asset?.assetName ?? asset?.assetNumber ?? "");
    setAssetNumber(isCopy ? "" : asset?.assetNumber ?? "");
    setGenerateAssetNumber(isCopy || !asset);
    setSerialNumber(asset?.customerSerialNo ?? "");
    setTag(isCopy ? "" : asset?.tag ?? "");
    setNotes(asset?.notes ?? asset?.description ?? "");
    setPurchaseOrderNumber(asset?.purchaseOrderNumber ?? "");
    setCustomerId(asset?.customer.id ?? "");
    setLocationId(asset?.location?.id ?? "");
    setProductId(asset?.product.id ?? "");
    setInstallationDate(asset?.installationDate ?? "");
    setGraveDate(asset?.graveDate ?? "");
    setNextInspectionDate(asset?.nextRetestDueAt ?? "");
    setLengthM(asset?.lengthM ?? "");
    setMaterialId(asset?.aEnd.material?.id ?? asset?.bEnd.material?.id ?? "");
    setHoseNominalBoreId(asset?.hoseNominalBore?.id ?? "");
    setAEnd(asset?.aEnd ?? blankEnd);
    setBEnd(asset?.bEnd ?? blankEnd);
    installationTouched.current = false;
    markClean();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [sourceKey, sourceSignature]);

  useEffect(() => {
    // An existing asset keeps the due date it has, which may have been moved since it was installed.
    // It is derived again only once the person edits the installation date.
    if (asset && !installationTouched.current) return;
    if (!installationDate) {
      setNextInspectionDate("");
      return;
    }
    const [year, month, day] = installationDate.split("-").map(Number);
    const nextYear = year + 1;
    const nextDay = month === 2 && day === 29 ? 28 : day;
    setNextInspectionDate(`${nextYear.toString().padStart(4, "0")}-${month.toString().padStart(2, "0")}-${nextDay.toString().padStart(2, "0")}`);
  }, [asset, installationDate]);

  // Customers and products are searched on the server as the person types, so neither list is cut off
  // at a first page. Nothing is chosen for them: a relationship only exists once somebody picks it.
  const customerSearch = useRemoteOptions(
    (text) => createHmsClient().listCustomers({ search: text, sort: "name", limit: 25 }).then((result) => result.items),
    open
  );
  const productSearch = useRemoteOptions(
    (text) => createHmsClient().listProducts({ search: text, sort: "name", limit: 25 }).then((result) => result.items),
    open
  );

  // Locations belong to the chosen customer and are read from that customer, never guessed.
  const [customerLocations, setCustomerLocations] = useState<CustomerLocation[]>([]);
  const [locationsLoading, setLocationsLoading] = useState(false);
  useEffect(() => {
    if (!open || !customerId) {
      setCustomerLocations([]);
      return;
    }
    let active = true;
    setLocationsLoading(true);
    createHmsClient().getCustomer(customerId)
      .then((customer) => { if (active) setCustomerLocations((customer.locations ?? []).filter((location): location is CustomerLocation => Boolean(location))); })
      .catch(() => { if (active) setCustomerLocations([]); })
      .finally(() => { if (active) setLocationsLoading(false); });
    return () => { active = false; };
  }, [customerId, open]);

  // Defaults can arrive after a first validation (option lists load late): an error about a
  // field that now has a value would be stale.
  useEffect(() => {
    if (customerId) clearError("customerId");
    if (locationId) clearError("locationId");
    if (productId) clearError("productId");
  }, [customerId, locationId, productId, clearError]);

  if (!open) {
    return null;
  }

  function validate(): FieldErrors {
    const found: FieldErrors = {};
    if (!customerId) found.customerId = "Select a customer.";
    if (!locationId) found.locationId = "Select a location.";
    if (!generateAssetNumber && isBlank(assetNumber)) found.assetNumber = "Enter an asset number.";
    if (!productId) found.productId = "Select a product.";
    if (isCopy && storedBoreMissing && hoseNominalBoreId === storedBore.id) {
      found.hoseNominalBoreId = "Choose an active bore or clear the selection.";
    }
    return found;
  }

  async function handleSubmit(event: FormEvent) {
    event.preventDefault();
    if (submitLock.current) return;
    setSubmitError(null);
    const found = validate();
    setErrors(found);
    if (Object.keys(found).length > 0) {
      focusFirstInvalid(formRef.current, REQUIRED_ORDER, found);
      return;
    }
    const startedIn = session.current;
    submitLock.current = true;
    setSubmitting(true);
    try {
      const normalizedTag = tag.trim() || null;
      const originalTag = isCopy ? null : asset?.tag?.trim() || null;
      await onSubmit({
        customerId,
        locationId: locationId || null,
        productId,
        assetNumber: assetNumber.trim(),
        generateAssetNumber,
        assetName: assetName.trim(),
        serialNumber: serialNumber.trim(),
        ...(normalizedTag !== originalTag ? { tag: normalizedTag } : {}),
        notes: notes.trim(),
        purchaseOrderNumber: purchaseOrderNumber.trim(),
        installationDate: installationDate || null,
        graveDate: graveDate || null,
        nextInspectionDate: nextInspectionDate || null,
        lengthM: lengthM || null,
        ...((isCopy ? Boolean(hoseNominalBoreId) : hoseNominalBoreId !== (storedBore?.id ?? ""))
          ? { hoseNominalBoreId: hoseNominalBoreId || null }
          : {}),
        aEnd,
        bEnd
      });
      // A save that finishes after the form moved to another record says nothing about that record.
      if (startedIn === session.current) markClean();
    } catch (reason) {
      if (startedIn !== session.current) return;
      // The drawer stays open with everything the user entered; say what went wrong.
      const friendly = friendlyApiError(reason, { fallback: "The asset could not be saved. Try again.", fieldMap: FIELD_MAP });
      setErrors(friendly.fieldErrors);
      setSubmitError(friendly.message);
      focusAfterRender(() => {
        if (!focusFirstInvalid(formRef.current, REQUIRED_ORDER, friendly.fieldErrors)) {
          formRef.current?.querySelector<HTMLElement>(".action-notice")?.focus();
        }
      });
    } finally {
      if (startedIn === session.current) {
        submitLock.current = false;
        setSubmitting(false);
      }
    }
  }

  return (
    <div className="drawer-backdrop">
      <FormShell
        dirty={dirty}
        errorSummaryTitle="Asset could not be saved"
        errors={errors}
        fieldLabels={FIELD_LABELS}
        fieldOrder={REQUIRED_ORDER}
        formClassName="customer-drawer asset-profile-form"
        formRef={formRef}
        headerClassName="drawer-header"
        isSubmitting={isSubmitting}
        onClose={onClose}
        onEdit={touch}
        onSubmit={handleSubmit}
        pendingLabel="Saving…"
        submitError={submitError}
        submitLabel="Save asset"
        title={isCopy ? "Copy asset" : asset ? "Edit asset" : "Add asset"}
      >
        <FormSection title="Ownership">
          <FormGrid>
            <Field error={errors.customerId} label="Customer" name="customerId" required>
              {(props) => (
                <Combobox
                  {...props}
                  aria-label="Customer"
                  emptyText="No customers match"
                  loading={customerSearch.loading}
                  onChange={(next) => {
                    // A location belongs to one customer, so changing the customer clears it and never picks another.
                    if (next !== customerId) setLocationId("");
                    setCustomerId(next);
                    clearError("customerId");
                    touch();
                  }}
                  onSearch={customerSearch.search}
                  options={customerSearch.items.map((customer) => ({ value: customer.id, label: customer.name, description: customer.code ?? undefined, searchText: customerLabel(customer) }))}
                  placeholder="Select a customer"
                  selectedOption={asset && asset.customer.id === customerId ? { value: asset.customer.id, label: asset.customer.name, description: asset.customer.code ?? undefined } : null}
                  value={customerId}
                />
              )}
            </Field>
            <Field error={errors.locationId} label="Location" name="locationId" required>
              {(props) => (
                <Select
                  {...props}
                  aria-label="Location"
                  disabled={!customerId}
                  onChange={(next) => { setLocationId(next); clearError("locationId"); touch(); }}
                  options={customerLocations.map((location) => ({ value: location.id, label: location.name }))}
                  placeholder={!customerId ? "Select a customer first" : locationsLoading ? "Loading locations…" : "Select a location"}
                  value={locationId}
                />
              )}
            </Field>
          </FormGrid>
        </FormSection>
        <FormSection title="Identity">
          <FormGrid>
            <fieldset className="asset-number-mode form-field--wide">
              <legend>Asset Number</legend>
              <div className="asset-number-mode__row">
                {asset ? null : (
                  <div className="asset-number-mode__choices">
                    <label><input checked={generateAssetNumber} name="asset-number-mode" type="radio" onChange={() => setGenerateAssetNumber(true)} /> Automatic</label>
                    <label><input checked={!generateAssetNumber} name="asset-number-mode" type="radio" onChange={() => setGenerateAssetNumber(false)} /> Manual</label>
                  </div>
                )}
                {generateAssetNumber && !asset ? <small className="asset-number-mode__hint">Generated when saved</small> : <input aria-label="Asset Number" value={assetNumber} onChange={(event) => { setAssetNumber(event.target.value); clearError("assetNumber"); }} />}
              </div>
              {errors.assetNumber ? <small className="field-error">{errors.assetNumber}</small> : null}
            </fieldset>
            <Field label="Asset Name" name="assetName">
              {(props) => <input {...props} aria-label="Asset Name" value={assetName} onChange={(event) => { setAssetName(event.target.value); }} />}
            </Field>
            <Field label="Serial Number" name="serialNumber">
              {(props) => <input {...props} aria-label="Serial Number" value={serialNumber} onChange={(event) => { setSerialNumber(event.target.value); clearError("serialNumber"); }} />}
            </Field>
            <Field error={errors.tag} label="Asset Tag" name="tag">
              {(props) => <input {...props} aria-label="Asset Tag" maxLength={120} placeholder="Not set" value={tag} onChange={(event) => { setTag(event.target.value); clearError("tag"); }} />}
            </Field>
            <Field label="Purchase Order Number" name="purchaseOrderNumber">
              {(props) => <input {...props} aria-label="Purchase Order Number" value={purchaseOrderNumber} onChange={(event) => setPurchaseOrderNumber(event.target.value)} />}
            </Field>
            <Field className="form-field--wide" label="Notes" name="notes">
              {(props) => <textarea {...props} aria-label="Notes" rows={3} value={notes} onChange={(event) => setNotes(event.target.value)} />}
            </Field>
          </FormGrid>
        </FormSection>
        <FormSection title="Dates">
          <FormGrid>
            <Field label="Installation Date" name="installationDate">
              {(props) => <input {...props} aria-label="Installation Date" type="date" value={installationDate} onChange={(event) => { installationTouched.current = true; setInstallationDate(event.target.value); }} />}
            </Field>
            <Field label="Grave Date" name="graveDate">
              {(props) => <input {...props} aria-label="Grave Date" type="date" value={graveDate} onChange={(event) => setGraveDate(event.target.value)} />}
            </Field>
            <Field label="Next Inspection Date" name="nextInspectionDate">
              {(props) => <input {...props} aria-label="Next Inspection Date" readOnly type="date" value={nextInspectionDate} />}
            </Field>
          </FormGrid>
        </FormSection>
        <FormSection title="Product and configuration">
          <FormGrid>
            <Field error={errors.productId} label="Product" name="productId" required>
              {(props) => (
                <Combobox
                  {...props}
                  aria-label="Product"
                  emptyText="No products match"
                  loading={productSearch.loading}
                  onChange={(next) => { setProductId(next); clearError("productId"); touch(); }}
                  onSearch={productSearch.search}
                  options={productSearch.items.map((product) => ({ value: product.id, label: product.name, description: product.code, searchText: productLabel(product) }))}
                  placeholder="Select a product"
                  selectedOption={asset && asset.product.id === productId ? { value: asset.product.id, label: asset.product.name, description: asset.product.code } : null}
                  value={productId}
                />
              )}
            </Field>
            <Field label="Length (m)" name="lengthM">
              {(props) => <input {...props} aria-label="Length (m)" min="0" step="0.001" type="number" value={lengthM} onChange={(event) => setLengthM(event.target.value)} />}
            </Field>
            <Field error={errors.hoseNominalBoreId} label="Nominal Bore" name="hoseNominalBoreId">
              {(props) => (
                <select {...props} aria-label="Nominal Bore" value={hoseNominalBoreId} onChange={(event) => { setHoseNominalBoreId(event.target.value); clearError("hoseNominalBoreId"); touch(); }}>
                  <option value="">{legacyBore ? `${legacyBore.name} (from fitting)` : "Not specified"}</option>
                  {storedBoreMissing && <option value={storedBore.id} disabled>{storedBore.name} (inactive)</option>}
                  {configurationOptions.nominalBores.map((bore) => <option key={bore.id} value={bore.id}>{bore.name}</option>)}
                </select>
              )}
            </Field>
          </FormGrid>
        </FormSection>
        <FormSection title="Ends">
          <div className="asset-ends">
            <AssetEndEditor
              attachMethods={configurationOptions.attachMethods}
              couplingAddOns={configurationOptions.couplingAddOns}
              couplings={configurationOptions.couplings}
              materials={configurationOptions.materials}
              nominalBores={configurationOptions.nominalBores}
              label="A"
              values={aEnd}
              onChange={setAEnd}
            />
            <AssetEndEditor
              attachMethods={configurationOptions.attachMethods}
              couplingAddOns={configurationOptions.couplingAddOns}
              couplings={configurationOptions.couplings}
              materials={configurationOptions.materials}
              nominalBores={configurationOptions.nominalBores}
              label="B"
              values={bEnd}
              onChange={setBEnd}
            />
          </div>
        </FormSection>
      </FormShell>
    </div>
  );
}
