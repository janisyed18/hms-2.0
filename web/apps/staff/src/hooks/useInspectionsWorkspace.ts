import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import { HmsApiError, createHmsClient } from "../api/hmsClient";
import { useActionNotice } from "../components/interaction/ActionNotice";
import { friendlyApiError } from "../components/interaction/friendlyApiError";
import { useActionRunner } from "../components/interaction/useActionRunner";
import { useConfirmedAction } from "../components/interaction/useConfirmedAction";
import { assetLabel } from "../utils/identity";
import type { AdminUserRecord, AssetRecord, InspectionBookingCreateValues, InspectionBookingRecord, InspectionCreateValues, InspectionRecord, InspectionStatus, InspectionType, InspectionUpdateValues } from "../domain/types";

export type InspectionStatusFilter = "ALL" | InspectionStatus;
export type InspectionTypeFilter = "ALL" | InspectionType;

const INSPECTOR_PAGE = 100;
const INSPECTOR_PAGE_LIMIT = 50;
const INSPECTION_PAGE_SIZE = 50;
type InspectionQuery = NonNullable<Parameters<ReturnType<typeof createHmsClient>["listInspections"]>[0]>;

/** Active inspectors only, filtered by the server and read page by page so a large directory is not cut short. */
async function fetchActiveInspectors(client: ReturnType<typeof createHmsClient>): Promise<AdminUserRecord[]> {
  const found: AdminUserRecord[] = [];
  for (let page = 0; page < INSPECTOR_PAGE_LIMIT; page += 1) {
    const result = await client.listAdminUsers({ role: "INSPECTOR", accountStatus: "ACTIVE", sort: "email", limit: INSPECTOR_PAGE, offset: page * INSPECTOR_PAGE });
    found.push(...result.items);
    if (found.length >= result.total || result.items.length === 0) break;
  }
  return found;
}

export function useInspectionsWorkspace(
  canApproveBookings: boolean,
  /** The inspection the URL names; the URL is the record of which one is open. */
  routeInspectionId?: string | null,
  onInspectionRouteChange?: (inspectionId: string | null, options?: { replace?: boolean }) => void
) {
  const [inspections, setInspections] = useState<InspectionRecord[]>([]);
  const [serverTotal, setServerTotal] = useState<number | undefined>(undefined);
  // The pressure rating of the open inspection's asset, read from that one asset rather than a loaded list.
  const [ratings, setRatings] = useState<Record<string, AssetRecord["pressureRating"] | null>>({});
  const [bookings, setBookings] = useState<InspectionBookingRecord[]>([]);
  const [inspectors, setInspectors] = useState<AdminUserRecord[]>([]);
  const [bookingTotal, setBookingTotal] = useState(0);
  const [isLoading, setIsLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [bookingError, setBookingError] = useState<string | null>(null);
  const [bookingReload, setBookingReload] = useState(0);
  const [isLoadingBookings, setIsLoadingBookings] = useState(true);
  const [inspectorError, setInspectorError] = useState<string | null>(null);
  const [loadingMoreInspections, setLoadingMoreInspections] = useState(false);
  const [hasMoreInspections, setHasMoreInspections] = useState(false);
  const [query, setQuery] = useState("");
  const [statusFilter, setStatusFilter] = useState<InspectionStatusFilter>("ALL");
  const [typeFilter, setTypeFilter] = useState<InspectionTypeFilter>("ALL");
  const [resultFilter, setResultFilter] = useState("ALL");
  const [selectedId, setSelectedId] = useState<string | null>(null);
  // A directly opened record may be outside the current server-filtered page.
  const [selectedDetail, setSelectedDetail] = useState<InspectionRecord | null>(null);
  const [reviewRead, setReviewRead] = useState<{ id: string; state: "loading" | "failed"; message?: string } | null>(null);
  const reviewSequence = useRef(0);
  const [isFormOpen, setFormOpen] = useState(false);
  const [isBookingFormOpen, setBookingFormOpen] = useState(false);
  const [rescheduleBooking, setRescheduleBooking] = useState<InspectionBookingRecord | null>(null);
  const { notice, notify, clear: dismissNotice } = useActionNotice();
  const { pending: pendingAction, run } = useActionRunner(notify);

  const normalizedQuery = query.trim();
  const queryOptions = useMemo<InspectionQuery>(() => ({
    sort: "-created_at",
    ...(statusFilter === "ALL" ? {} : { status: statusFilter }),
    ...(typeFilter === "ALL" ? {} : { inspectionType: typeFilter }),
    ...(resultFilter === "ALL" ? {} : { result: resultFilter }),
    ...(normalizedQuery ? { search: normalizedQuery } : {}),
  }), [normalizedQuery, resultFilter, statusFilter, typeFilter]);
  const page = useRef({ query: queryOptions, sequence: 0, offset: 0, pending: false });
  const fetchInspectionPage = useCallback(async (options: InspectionQuery, mode: "view" | "more" | "refresh") => {
    const current = page.current;
    const sequence = ++current.sequence;
    const offset = mode === "more" ? current.offset : 0;
    current.pending = true;
    if (mode === "view") {
      current.offset = 0;
      setIsLoading(true);
      setInspections([]);
      setServerTotal(undefined);
      setHasMoreInspections(false);
      setLoadingMoreInspections(false);
    } else if (mode === "more") {
      setLoadingMoreInspections(true);
    }
    if (mode !== "refresh") setError(null);
    try {
      const response = await createHmsClient().listInspections({
        ...options, limit: INSPECTION_PAGE_SIZE, ...(offset ? { offset } : {}),
      });
      if (sequence !== current.sequence) return true;
      setInspections((previous) => mode === "more" ? [
        ...previous, ...response.items.filter((item) => !previous.some((known) => known.id === item.id))
      ] : response.items);
      setServerTotal(response.total);
      current.offset = offset + response.items.length;
      setHasMoreInspections(response.items.length > 0 && response.total > current.offset);
      return true;
    } catch (reason) {
      if (sequence !== current.sequence) return true;
      if (mode !== "refresh") {
        setError(friendlyApiError(reason, { fallback: mode === "more" ? "More inspections could not be loaded." : "Inspection records could not be loaded." }).message);
      }
      return false;
    } finally {
      if (sequence === current.sequence) {
        current.pending = false;
        setIsLoading(false);
        setLoadingMoreInspections(false);
      }
    }
  }, []);
  useEffect(() => {
    const current = page.current;
    current.query = queryOptions;
    // Keep prior answers from populating the table while the user is still typing.
    if (normalizedQuery) {
      current.offset = 0;
      current.pending = true;
      setError(null);
      setIsLoading(true);
      setInspections([]);
      setServerTotal(undefined);
      setHasMoreInspections(false);
      setLoadingMoreInspections(false);
      const timer = window.setTimeout(() => void fetchInspectionPage(queryOptions, "view"), 220);
      return () => { window.clearTimeout(timer); current.sequence++; current.pending = false; };
    }
    void fetchInspectionPage(queryOptions, "view");
    return () => { current.sequence++; current.pending = false; };
  }, [fetchInspectionPage, normalizedQuery, queryOptions]);
  function loadMoreInspections() {
    if (hasMoreInspections && !page.current.pending) void fetchInspectionPage(page.current.query, "more");
  }
  function retryInspectionList() {
    void fetchInspectionPage(page.current.query, "view");
  }
  const refreshInspections = useCallback(async () => {
    if (!(await fetchInspectionPage(page.current.query, "refresh"))) {
      throw new Error("Inspection records could not be refreshed.");
    }
  }, [fetchInspectionPage]);

  const inspectorRequest = useRef<Promise<AdminUserRecord[]> | null>(null);
  const rosterAttempt = useRef(0);
  const getInspectors = useCallback(() => {
    if (inspectorRequest.current) return inspectorRequest.current;
    const request = fetchActiveInspectors(createHmsClient());
    inspectorRequest.current = request;
    // Successful requests are reused; failed requests can be retried.
    void request.catch(() => { if (inspectorRequest.current === request) inspectorRequest.current = null; });
    return request;
  }, []);
  useEffect(() => {
    let active = true;
    setIsLoadingBookings(true);
    setBookingError(null);
    setInspectorError(null);
    void createHmsClient().listInspectionBookings()
      .then((result) => {
        if (!active) return;
        setBookings(result.items);
        setBookingTotal(result.total);
        if (!canApproveBookings || !result.items.some((booking) =>
          booking.status === "PENDING_APPROVAL" || booking.changeRequests.some((change) => change.status === "PENDING_ADMIN_APPROVAL")
        )) return;
        void getInspectors()
          .then((users) => { if (active) setInspectors(users); })
          .catch((reason: unknown) => {
            if (active) setInspectorError(friendlyApiError(reason, { fallback: "Inspectors could not be loaded." }).message);
          });
      })
      .catch((reason: unknown) => {
        if (active) setBookingError(friendlyApiError(reason, { fallback: "Inspection bookings could not be loaded." }).message);
      })
      .finally(() => { if (active) setIsLoadingBookings(false); });
    return () => { active = false; };
  }, [bookingReload, canApproveBookings, getInspectors]);
  function retryBookings() { setBookingReload((previous) => previous + 1); }

  const resultOptions = useMemo(() => Array.from(new Set([
    "FAIL", "PASS", "PENDING", "REPAIR", "REVIEW",
    ...inspections.map((inspection) => inspection.result ?? "PENDING"),
  ])).sort(), [inspections]);
  const selectedInspection = useMemo(
    () => (selectedDetail?.id === selectedId ? selectedDetail : null) ??
      inspections.find((inspection) => inspection.id === selectedId) ?? null,
    [inspections, selectedDetail, selectedId],
  );
  const activeReviewRead = reviewRead?.id === selectedId ? reviewRead : null;
  const refreshReviewDetail = useCallback(async (id: string) => {
    const sequence = ++reviewSequence.current;
    setReviewRead({ id, state: "loading" });
    try {
      const found = await createHmsClient().getInspection(id);
      if (found.id !== id) throw new Error("The inspection returned by the server does not match.");
      if (sequence !== reviewSequence.current) return;
      setSelectedDetail(found);
      setReviewRead(null);
    } catch (reason) {
      if (sequence !== reviewSequence.current) return;
      setReviewRead({
        id, state: "failed",
        message: friendlyApiError(reason, { fallback: "The submitted inspection could not be read." }).message,
      });
    }
  }, []);
  const openDetail = useCallback((inspection: InspectionRecord, alreadyFresh = false) => {
    reviewSequence.current++;
    setReviewRead(null);
    setSelectedDetail(inspection);
    setSelectedId(inspection.id);
    if (!alreadyFresh && inspection.status === "SUBMITTED") void refreshReviewDetail(inspection.id);
  }, [refreshReviewDetail]);
  const closeDetail = useCallback(() => {
    reviewSequence.current++;
    setReviewRead(null);
    setSelectedId(null);
    setSelectedDetail(null);
  }, []);
  useEffect(() => () => { reviewSequence.current++; }, []);
  function retryReviewDetail() {
    if (selectedInspection?.id) void refreshReviewDetail(selectedInspection.id);
  }
  const selectedAssetId = selectedInspection?.assetId ?? null;
  useEffect(() => {
    if (!selectedAssetId || selectedAssetId in ratings) return;
    let active = true;
    createHmsClient().getAsset(selectedAssetId)
      .then((asset) => asset.pressureRating ?? null)
      .catch(() => null)
      .then((rating) => { if (active) setRatings((current) => ({ ...current, [selectedAssetId]: rating })); });
    return () => { active = false; };
  }, [selectedAssetId, ratings]);
  const ratingReady = selectedAssetId === null || selectedAssetId in ratings;
  const ratingFor = useCallback((assetId: string) => ratings[assetId] ?? null, [ratings]);

  // Each direction reacts only to its own side changing, so the URL and the screen cannot chase each other.
  const live = useRef({ routeInspectionId, selectedId, selectedInspection, onInspectionRouteChange, notify });
  useEffect(() => {
    live.current = { routeInspectionId, selectedId, selectedInspection, onInspectionRouteChange, notify };
  });
  const previousSelected = useRef(selectedId);

  // URL to screen: a link, or Back/Forward, opens or closes the detail. The list holds one page, so an
  // inspection that is not in it is asked for by id: only if that read fails (missing, or not theirs) is
  // it "unavailable". What comes back is used only if the URL still asks for it.
  const fetching = useRef<string | null>(null);
  const previousRoute = useRef(routeInspectionId);
  useEffect(() => {
    // The list changing (an inspection was just created) is not the URL changing: only a URL that has
    // moved to "nothing open" closes the detail, or a newly selected inspection would be closed before
    // the address catches up with it, and the two would chase each other.
    if (isLoading) return;
    const routeChanged = previousRoute.current !== routeInspectionId;
    previousRoute.current = routeInspectionId;
    const open = live.current.selectedId;
    if (routeInspectionId && routeInspectionId !== open) {
      const listed = inspections.find((inspection) => inspection.id === routeInspectionId);
      if (listed) {
        openDetail(listed);
      } else if (fetching.current !== routeInspectionId) {
        reviewSequence.current++;
        fetching.current = routeInspectionId;
        createHmsClient().getInspection(routeInspectionId)
          .then((found) => {
            if (live.current.routeInspectionId !== routeInspectionId) return;
            openDetail(found, true);
          })
          .catch(() => {
            if (live.current.routeInspectionId !== routeInspectionId) return;
            live.current.notify({ kind: "error", title: "Inspection unavailable", message: "That inspection could not be found, or you do not have access to it." });
            live.current.onInspectionRouteChange?.(null, { replace: true });
          })
          .finally(() => {
            if (fetching.current === routeInspectionId) fetching.current = null;
          });
      }
    } else if (!routeInspectionId && open && routeChanged) {
      closeDetail();
    }
  }, [routeInspectionId, isLoading, inspections, closeDetail, openDetail]);

  // Screen to URL: opening or closing the detail by hand updates the address.
  useEffect(() => {
    if (previousSelected.current === selectedId) return;
    previousSelected.current = selectedId;
    if (selectedId !== live.current.routeInspectionId) live.current.onInspectionRouteChange?.(selectedId);
  }, [selectedId]);

  function openCreate() { setFormOpen(true); }
  /** The active inspectors an administrator can assign. Loaded on first need; false when they could not be. */
  async function loadInspectors(independent = false): Promise<boolean> {
    if (!canApproveBookings || inspectors.length > 0) return true;
    const attempt = ++rosterAttempt.current;
    try {
      const roster = await (independent ? fetchActiveInspectors(createHmsClient()) : getInspectors());
      if (attempt === rosterAttempt.current) {
        setInspectors(roster);
        setInspectorError(null);
      }
      return true;
    } catch (reason) {
      if (attempt === rosterAttempt.current) {
        setInspectorError(friendlyApiError(reason, { fallback: "Inspectors could not be loaded." }).message);
      }
      return false;
    }
  }
  async function openBooking(): Promise<boolean> {
    // A newer asset-deep-linked form may start while an older request is slow.
    if (!(await loadInspectors(true))) return false;
    setRescheduleBooking(null); setBookingFormOpen(true);
    return true;
  }
  function openReschedule(booking: InspectionBookingRecord) { setRescheduleBooking(booking); setBookingFormOpen(true); }
  function replaceInspection(updated: InspectionRecord) {
    openDetail(updated, true);
    const filters = page.current.query;
    const matches = (!filters.status || filters.status === updated.status) &&
      (!filters.inspectionType || filters.inspectionType === updated.inspectionType) &&
      (!filters.result || filters.result === (updated.result ?? "PENDING"));
    if (!matches && inspections.some((item) => item.id === updated.id)) {
      setInspections((current) => current.filter((inspection) => inspection.id !== updated.id));
      setServerTotal((total) => total === undefined ? total : Math.max(0, total - 1));
      page.current.offset = Math.max(0, page.current.offset - 1);
    } else {
      setInspections((current) => current.map((inspection) => inspection.id === updated.id ? updated : inspection));
    }
  }
  /** After a conflict the screen may be out of date. Reload each resource independently. */
  const refreshBookingsAndInspections = useCallback(async () => {
    const selected = live.current.selectedInspection;
    await Promise.allSettled([
      refreshInspections(),
      ...(selected?.status === "SUBMITTED" ? [refreshReviewDetail(selected.id)] : []),
      createHmsClient().listInspectionBookings().then((result) => {
        setBookings(result.items);
        setBookingTotal(result.total);
        setBookingError(null);
      }),
    ]);
  }, [refreshInspections, refreshReviewDetail]);
  async function saveInspection(values: InspectionCreateValues) {
    const saved = await createHmsClient().createInspection(values);
    openDetail(saved);
    setFormOpen(false); setQuery(""); setStatusFilter("ALL"); setTypeFilter("ALL"); setResultFilter("ALL");
    if (Object.keys(page.current.query).length === 1) {
      // The unfiltered view keeps its current pages and includes the new record immediately.
      setInspections((current) => [saved, ...current.filter((item) => item.id !== saved.id)]);
      setServerTotal((total) => total === undefined ? total : total + 1);
      page.current.offset += 1;
    }
    notify({ kind: "success", title: "Inspection created", message: `Inspection for ${assetLabel(saved.asset)} created successfully.` });
  }
  async function saveInspectionBooking(values: InspectionBookingCreateValues) {
    const saved = await createHmsClient().createInspectionBooking(values);
    setBookings((current) => [saved, ...current]);
    setBookingFormOpen(false);
    notify({ kind: "success", title: "Booking requested", message: `Booking at ${saved.location.name} requested successfully.` });
  }
  async function requestInspectionBookingReschedule(id: string, values: { availabilityQuoteId: string; reason: string | null; inspectorUserId: string | null }) {
    const client = createHmsClient();
    const change = await client.requestInspectionBookingReschedule(id, values);
    setBookings((current) => current.map((booking) => booking.id === id ? {
      ...booking,
      changeRequests: [...booking.changeRequests.filter((item) => item.id !== change.id), change]
    } : booking));
    setBookingFormOpen(false); setRescheduleBooking(null);
    notify({ kind: "success", title: "Reschedule requested", message: "The reschedule request was sent." });
  }
  const bookingFailure = (title: string) => ({ conflictNeedsRefresh: true, failureTitle: title, onError: () => void refreshBookingsAndInspections() });
  async function reloadBookingOf(changeId: string) {
    const client = createHmsClient();
    const changeBooking = bookings.find((booking) => booking.changeRequests.some((change) => change.id === changeId));
    if (!changeBooking) return;
    const saved = await client.getInspectionBooking(changeBooking.id);
    setBookings((current) => current.map((booking) => booking.id === saved.id ? saved : booking));
  }
  /**
   * The mutation is what the user asked for; reloading afterwards is secondary. A reload that fails
   * after a successful mutation is reported as a refresh problem, never as a failed action.
   */
  const REFRESH_WARNING = "but the latest view could not be refreshed. Reload to see the current state.";
  async function tryRefresh(refresh: () => Promise<void>): Promise<boolean> {
    try { await refresh(); return false; } catch { return true; }
  }
  const outcome = (title: string, done: string) => (refreshFailed: boolean) =>
    refreshFailed ? { kind: "warning" as const, title, message: `${done}, ${REFRESH_WARNING}` } : { title, message: `${done}.` };
  function confirmInspectionBookingReschedule(id: string) {
    return run(`confirm:${id}`, async () => {
      await createHmsClient().confirmInspectionBookingReschedule(id);
      return tryRefresh(() => reloadBookingOf(id));
    }, { ...bookingFailure("Reschedule could not be confirmed"), fallback: "The reschedule could not be confirmed. Try again.", success: outcome("Reschedule confirmed", "The new time is confirmed") });
  }
  function approveInspectionBookingReschedule(id: string, inspectorUserId: string) {
    return run(`approve-change:${id}`, async () => {
      await createHmsClient().approveInspectionBookingReschedule(id, inspectorUserId);
      return tryRefresh(() => reloadBookingOf(id));
    }, { ...bookingFailure("Reschedule could not be approved"), fallback: "The reschedule could not be approved. Try again.", success: outcome("Reschedule approved", "The new appointment time is confirmed") });
  }
  function approveInspectionBooking(id: string, inspectorUserId: string) {
    const booking = bookings.find((item) => item.id === id);
    return run(`approve:${id}`, async () => {
      // The approval returns the updated booking, so it is applied at once; the inspection list is secondary.
      const saved = await createHmsClient().approveInspectionBooking(id, inspectorUserId);
      setBookings((current) => current.map((item) => item.id === saved.id ? saved : item));
      return tryRefresh(refreshInspections);
    }, { ...bookingFailure("Booking could not be approved"), fallback: "The booking could not be approved. Try again.", success: outcome("Booking approved", `Booking at ${booking?.location.name ?? "the site"} approved and an inspector assigned`) });
  }
  /**
   * Changes who attends a confirmed booking; the appointment time is untouched. A busy inspector is a 409 shown as stated.
   * The server also moves the booking's draft inspections to the new inspector, so the inspection list is reloaded; if only
   * that reload fails the change still stands and is reported with a refresh warning.
   */
  function reassignInspectionBookingInspector(id: string, inspectorUserId: string) {
    const booking = bookings.find((item) => item.id === id);
    return run(`reassign:${id}`, async () => {
      const saved = await createHmsClient().reassignInspectionBookingInspector(id, inspectorUserId);
      setBookings((current) => current.map((item) => item.id === saved.id ? saved : item));
      return tryRefresh(refreshInspections);
    }, { ...bookingFailure("Inspector could not be reassigned"), fallback: "The inspector could not be reassigned. Try again.", success: outcome("Inspector reassigned", `The inspector for ${booking?.location.name ?? "the site"} was changed; the inspection time is unchanged`) });
  }
  /** Asks the server whether an inspector is free for a booking's existing time. Rejects when it cannot be verified. */
  function checkInspectorAvailability(id: string, inspectorUserId: string) {
    return createHmsClient().getInspectorAvailability(id, inspectorUserId);
  }
  /** The next page of bookings, so a confirmed booking beyond the first page can still be reached from this screen. */
  async function loadMoreBookings() {
    try {
      const next = await createHmsClient().listInspectionBookings({ offset: bookings.length });
      setBookings((current) => [...current, ...next.items.filter((item) => !current.some((existing) => existing.id === item.id))]);
      setBookingTotal(next.total);
      setBookingError(null);
    } catch (reason) {
      setBookingError(friendlyApiError(reason, { fallback: "More bookings could not be loaded." }).message);
    }
  }
  // Declining and cancelling are not availability actions: a 409 is an ordinary state conflict and is
  // shown as stated. The booking is reloaded separately, so a failed reload never changes that message.
  const bookingDecision = useConfirmedAction<{ action: "reject" | "cancel"; booking: InspectionBookingRecord }>(
    async ({ action, booking }) => {
      const client = createHmsClient();
      let saved: InspectionBookingRecord;
      try {
        saved = action === "reject" ? await client.rejectInspectionBooking(booking.id) : await client.cancelInspectionBooking(booking.id);
      } catch (reason) {
        if (reason instanceof HmsApiError && [404, 409, 412].includes(reason.status)) void refreshBookingsAndInspections();
        throw reason;
      }
      setBookings((current) => current.map((item) => item.id === saved.id ? saved : item));
      notify({ kind: "success", title: action === "reject" ? "Booking declined" : "Booking cancelled", message: `Booking at ${booking.location.name} was ${action === "reject" ? "declined" : "cancelled"}.` });
    },
    ({ action, booking }) => ({ fallback: `The booking at ${booking.location.name} could not be ${action === "reject" ? "declined" : "cancelled"}. Try again.` })
  );
  const rescheduleWithdrawal = useConfirmedAction<{ bookingId: string; changeId: string }>(
    async ({ bookingId, changeId }) => {
      const client = createHmsClient();
      try {
        await client.withdrawInspectionBookingReschedule(changeId);
      } catch (reason) {
        if (reason instanceof HmsApiError && [404, 409, 412].includes(reason.status)) void refreshBookingsAndInspections();
        throw reason;
      }
      // The request no longer blocks the booking even if the readback is temporarily unavailable.
      setBookings((current) => current.map((item) => item.id === bookingId ? {
        ...item, changeRequests: item.changeRequests.filter((change) => change.id !== changeId),
      } : item));
      const refreshFailed = await tryRefresh(async () => {
        const booking = await client.getInspectionBooking(bookingId);
        setBookings((current) => current.map((item) => item.id === bookingId ? booking : item));
      });
      const result = outcome("Reschedule request cancelled", "The existing appointment is unchanged")(refreshFailed);
      notify({ ...result, kind: refreshFailed ? "warning" : "success" });
    },
    () => ({ fallback: "The reschedule request could not be cancelled. Try again." }),
  );
  async function saveInspectionUpdate(values: InspectionUpdateValues) {
    if (!selectedInspection) return;
    const saved = await createHmsClient().updateInspection(selectedInspection.id, values);
    replaceInspection(saved);
    notify({ kind: "success", title: "Draft saved", message: `Inspection for ${assetLabel(saved.asset)} saved successfully.` });
  }
  async function startInspection() {
    if (!selectedInspection) return;
    const saved = await createHmsClient().startInspection(selectedInspection.id);
    replaceInspection(saved);
    notify({ kind: "success", title: "Inspection started", message: `Inspection for ${assetLabel(saved.asset)} is in progress.` });
  }
  async function beginInspectionRework() {
    if (!selectedInspection) return;
    const saved = await createHmsClient().beginInspectionRework(selectedInspection.id);
    replaceInspection(saved);
    notify({ kind: "success", title: "Rework started", message: `Inspection for ${assetLabel(saved.asset)} can be edited again.` });
  }
  async function rejectInspection(reason: string) {
    if (!selectedInspection || activeReviewRead) return;
    const saved = await createHmsClient().rejectInspection(selectedInspection.id, reason);
    replaceInspection(saved);
    notify({ kind: "success", title: "Changes requested", message: `Inspection for ${assetLabel(saved.asset)} was sent back to the inspector.` });
  }
  async function submitInspection(values?: InspectionUpdateValues) {
    if (!selectedInspection) return;
    const client = createHmsClient();
    if (values) await client.updateInspection(selectedInspection.id, values);
    const saved = await client.submitInspection(selectedInspection.id);
    replaceInspection(saved);
    notify({ kind: "success", title: "Inspection submitted", message: `Inspection for ${assetLabel(saved.asset)} submitted for review.` });
  }
  async function approveInspection() {
    if (!selectedInspection || activeReviewRead) return;
    const saved = await createHmsClient().approveInspection(selectedInspection.id);
    replaceInspection(saved);
    notify({ kind: "success", title: "Inspection approved", message: `Inspection for ${assetLabel(saved.asset)} approved.` });
  }
  function clearInspectionFilters() { setTypeFilter("ALL"); setResultFilter("ALL"); }
  const activeFilterCount = [typeFilter !== "ALL", resultFilter !== "ALL"].filter(Boolean).length;
  return { activeReviewRead, retryReviewDetail, checkInspectorAvailability, serverTotal, activeFilterCount, approveInspection, beginInspectionRework, rejectInspection, startInspection, approveInspectionBooking, approveInspectionBookingReschedule, loadInspectors, loadMoreBookings, bookingTotal, reassignInspectionBookingInspector, ratingFor, ratingReady, bookingDecision, bookingError, bookings, dismissNotice, notice, pendingAction, refreshBookingsAndInspections, retryBookings, retryInspectionList, clearInspectionFilters, closeDetail, confirmInspectionBookingReschedule, error, hasMoreInspections, inspectorError, inspectors, inspections, isBookingFormOpen, isFormOpen, isLoading, isLoadingBookings, loadingMoreInspections, loadMoreInspections, openBooking, openCreate, openDetail, openReschedule, query, requestInspectionBookingReschedule, rescheduleBooking, rescheduleWithdrawal, resultFilter, resultOptions, saveInspection, saveInspectionBooking, saveInspectionUpdate, selectedInspection, setBookingFormOpen, setFormOpen, setQuery, setResultFilter, setStatusFilter, setTypeFilter, statusFilter, submitInspection, typeFilter, visibleInspections: inspections };
}
