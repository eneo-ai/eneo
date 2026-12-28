<script lang="ts">
  import { goto, replaceState } from "$app/navigation";
  import { page } from "$app/stores";
  import { SvelteDate, SvelteSet, SvelteURLSearchParams } from "svelte/reactivity";
  import { Page } from "$lib/components/layout";
  import DateRangePicker from "$lib/components/DateRangePicker.svelte";
  import { Button } from "$lib/components/ui/button/index.js";
  import * as DropdownMenu from "$lib/components/ui/dropdown-menu/index.js";
  import * as Popover from "$lib/components/ui/popover/index.js";
  import { Input as TextInput } from "$lib/components/ui/input/index.js";
  import { Progress } from "$lib/components/ui/progress/index.js";
  import * as m from "$lib/paraglide/messages";
  import type { components, UserSparse } from "@eneo/eneo-js";
  import type { CalendarDate } from "@internationalized/date";
  import { parseDate, today, getLocalTimeZone } from "@internationalized/date";
  import { IconChevronDown } from "@eneo/icons/chevron-down";
  import { IconCalendar } from "@eneo/icons/calendar";
  import { IconXMark } from "@eneo/icons/x-mark";
  import { IconDownload } from "@eneo/icons/download";
  import { IconInfo } from "@eneo/icons/info";
  import { IconCopy } from "@eneo/icons/copy";
  import { IconCheck } from "@eneo/icons/check";
  import CircleCheck from "@lucide/svelte/icons/circle-check";
  import CircleX from "@lucide/svelte/icons/circle-x";
  import Calendar from "@lucide/svelte/icons/calendar";
  import Shield from "@lucide/svelte/icons/shield";
  import FileText from "@lucide/svelte/icons/file-text";
  import Settings from "@lucide/svelte/icons/settings";
  import Trash2 from "@lucide/svelte/icons/trash-2";
  import { fade, slide, scale } from "svelte/transition";
  import { onDestroy, tick, untrack } from "svelte";
  import { getEneo } from "$lib/core/Eneo";
  import { getErrorMessage, toastError } from "$lib/core/errors";
  import { createCopyState } from "$lib/core/helpers/clipboard.svelte";
  import { getLocale } from "$lib/paraglide/runtime";
  import AuditConfigTab from "./AuditConfigTab.svelte";
  import AccessJustificationForm from "./AccessJustificationForm.svelte";
  import { getActionLabel, getActionOptions } from "./audit-action-labels";
  import { serverFilters } from "./audit-period";
  import { escapeHtml } from "$lib/core/formatting/escapeHtml";

  type AuditLogResponse = components["schemas"]["AuditLogResponse"];
  type ActionType = components["schemas"]["ActionType"];

  let { data } = $props();
  const uid = $props.id();

  const eneo = getEneo();

  // Local state for audit logs (shadows data from load function to allow client-side updates)
  let logs = $state<AuditLogResponse[]>(untrack(() => data.logs || []));
  let totalCount = $state(untrack(() => data.total_count || 0));
  let currentPage = $state(untrack(() => data.page || 1));
  let pageSize = $state(untrack(() => data.page_size || 100));
  let totalPages = $state(untrack(() => data.total_pages || 0));
  let hasSessionState = $state(untrack(() => data.hasSession));
  let loadError = $state(untrack(() => data.error));
  let isFiltering = $state(false);
  // The filters behind the list being shown. The chips, paging and the export
  // go by these; the toolbar's own choices count once they are applied.
  let listFilters = $state.raw(untrack(() => data.filters));

  // Track if we're using client-side filtering (to avoid $effect overwriting state)
  let useClientSideData = $state(false);

  // What the latest request for the list asks for, while it is on its way
  let latestRequest = 0;
  let askedFilters = untrack(() => data.filters);
  let askedPage = 1;
  const askedQuery = () => ({ page: askedPage, page_size: pageSize, ...askedFilters });

  // Only sync from load function data when NOT using client-side filtering
  // This prevents the effect from overwriting state during manual filtering
  $effect(() => {
    if (!useClientSideData) {
      logs = data.logs || [];
      totalCount = data.total_count || 0;
      currentPage = data.page || 1;
      pageSize = data.page_size || 100;
      totalPages = data.total_pages || 0;
      hasSessionState = data.hasSession;
      loadError = data.error;
      listFilters = data.filters;
    }
  });

  // Session state (determined by successful data load)
  let hasSession = $derived(hasSessionState);
  let accessEnded = $state(false); // while the log was open
  let accessStatus = $state("");
  let reasonsGiven = 0; // here, for one access after another
  let logArea = $state<HTMLElement | null>(null);

  // Tab state
  let activeTab = $state<"logs" | "config">("logs");

  // Check URL for tab parameter
  $effect(() => {
    const tab = $page.url.searchParams.get("tab");
    if (tab === "config") {
      activeTab = "config";
    } else {
      activeTab = "logs";
    }
  });

  // Update URL when tab changes
  function switchTab(tab: "logs" | "config") {
    activeTab = tab;
    // replaceState leaves $page.url as it was; the address has the filters in use
    const params = new SvelteURLSearchParams(window.location.search);
    if (tab === "config") {
      params.set("tab", "config");
    } else {
      params.delete("tab");
    }
    const url = params.toString() ? `/admin/audit-logs?${params.toString()}` : "/admin/audit-logs";
    // eslint-disable-next-line svelte/no-navigation-without-resolve -- dynamic query string built from URLSearchParams
    goto(url, { noScroll: true, keepFocus: true });
  }

  // Handle access justification submission
  async function handleJustificationSubmit(justification: {
    category: string;
    description: string;
  }) {
    try {
      // Create audit access session (sets HTTP-only cookie with session ID)
      await eneo.audit.createAccessSession({
        category: justification.category,
        description: justification.description
      });
      if (hasLeft) return;

      // Reload page - session cookie is now set, grants access to audit logs.
      // The filters stay when the session ended while the log was open.
      // eslint-disable-next-line svelte/no-navigation-without-resolve -- the page's own query string
      await goto(`/admin/audit-logs${window.location.search}`, { invalidateAll: true });
      if (hasLeft) return;
      reasonsGiven += 1;
      useClientSideData = false;
      accessEnded = false;
      accessStatus = "";
      // An export that has no id yet goes on by itself when it gets one.
      if (exportJobId) {
        if (exportStatus === "cancelling") void sendCancellation();
        else if (isExporting) void pollExport();
      }

      // Whoever gave the reason lost their place with the form, and continues in the log.
      await tick();
      if (document.activeElement === document.body) logArea?.focus();
    } catch (error) {
      console.error("Failed to create audit access session:", error);
      // Error will be shown by the form component
      throw error;
    }
  }

  // Expandable row state
  const expandedRows = new SvelteSet<string>();
  const clipboard = createCopyState();
  let copiedRowId = $state<string | null>(null);

  // Filter states
  let dateRange = $state<{ start: CalendarDate | undefined; end: CalendarDate | undefined }>({
    start: undefined,
    end: undefined
  });
  let selectedActions = $state<ActionType[]>([]); // Multi-select support
  let showActionDropdown = $state(false); // For multi-select dropdown
  let actionSearchQuery = $state("");
  let selectedUser = $state<UserSparse | null>(null);
  let userSearchResults = $state<UserSparse[]>([]);
  let isSearchingUsers = $state(false);
  let showUserDropdown = $state(false);
  let userSearchCompleted = $state(false); // Track if search has completed (for empty state)

  // Unified scoped search state
  let searchScope = $state<"entity" | "user">("entity");
  let searchQuery = $state("");
  const longestSearch = 100; // The server refuses a longer one.
  let showScopeDropdown = $state(false);
  let userSearchTimer: ReturnType<typeof setTimeout>;
  let latestUserSearch = 0;
  const chosenEmails: Record<string, string> = {}; // of every user chosen here, by id
  let isExporting = $state(false);
  // An export holds what the list shows, so there has to be one.
  const canExport = $derived(!isExporting && !isFiltering && loadError === null);
  let exportProgress = $state(0);
  let exportJobId = $state<string | null>(null);
  let exportFilename = "";
  let exportStatus = $state<string | null>(null);
  let exportError = $state<string | null>(null);
  /** Cancel was pressed. The file is not wanted, whether the export could be stopped or not. */
  let isExportUnwanted = false;
  let exportProcessedRecords = $state(0);
  let exportTotalRecords = $state(0);
  let pollTimer: ReturnType<typeof setTimeout>;
  // Only the latest step of an export may land. An answer to an earlier one, from
  // before the export was cancelled, paused or left, neither shows, asks nor downloads.
  let exportStep = 0;
  /** Gives the id of the latest export, which can be cancelled before it has one. */
  let exportRequest: Promise<{ job_id: string }>;
  const exportLabel = $derived(
    exportStatus === "cancelling"
      ? m.audit_export_cancelling()
      : exportStatus === "pending"
        ? m.audit_export_preparing()
        : exportStatus === "unknown"
          ? m.audit_export_status_error()
          : m.audit_exporting()
  );

  // The buttons, the progress and the result of an export take each other's place.
  // Whoever has the keyboard there goes along to the next of them.
  let exportArea = $state<HTMLElement | null>(null);
  let formatMenu = $state<HTMLElement | null>(null);
  $effect.pre(() => {
    void [isExporting, exportError];
    const focused = document.activeElement;
    if (!exportArea?.contains(focused) && !formatMenu?.contains(focused)) return;
    void tick().then(() => {
      if (document.activeElement === document.body) exportArea?.focus();
    });
  });
  let _isInitializingFromUrl = false; // Flag to prevent auto-apply during URL initialization

  // The saved period, or null while it is unknown: a guess must not be shown or
  // edited, since saving a shorter period than the real one deletes log entries.
  let retentionDays = $derived<number | null>(data.retentionPolicy?.retention_days ?? null);
  let isEditingRetention = $state(false);
  let retentionInputValue = $state("");
  let retentionInputNum = $derived(parseInt(retentionInputValue) || 0);
  let isSavingRetention = $state(false);
  let retentionError = $state<string | null>(null);

  // Track active quick filter preset (7, 30, 90 days, or null)
  let activePreset = $state<7 | 30 | 90 | null>(null);

  const actionOptions = $derived(getActionOptions());

  const filteredActionOptions = $derived(
    actionSearchQuery.length > 0
      ? actionOptions.filter(
          (o) =>
            o.value !== "all" && o.label.toLowerCase().includes(actionSearchQuery.toLowerCase())
        )
      : actionOptions.filter((o) => o.value !== "all")
  );

  $effect(() => {
    if (!showActionDropdown) {
      actionSearchQuery = "";
    }
  });

  // Initialize filters from URL on mount (skip when doing client-side filtering)
  $effect(() => {
    // Skip URL sync when using client-side filtering to prevent overwriting local state
    if (useClientSideData) return;

    const url = $page.url;
    const fromDate = url.searchParams.get("from_date");
    const toDate = url.searchParams.get("to_date");
    const actorId = url.searchParams.get("actor_id");
    const search = url.searchParams.get("search");

    // Set flag to prevent auto-apply effect from triggering during URL initialization
    _isInitializingFromUrl = true;

    // Set entity search from URL
    if (search) {
      searchScope = "entity";
      searchQuery = search;
    }

    // Set date range from URL
    if (fromDate && toDate) {
      try {
        // Subtract 1 day from end date when reading from URL
        // (We add 1 day in applyFilters to make it inclusive)
        const endDateFromUrl = parseDate(toDate).subtract({ days: 1 });
        dateRange = {
          start: parseDate(fromDate),
          end: endDateFromUrl
        };

        // Detect if the date range matches a preset
        activePreset = detectPresetFromDateRange(parseDate(fromDate), endDateFromUrl);
      } catch (e) {
        dateRange = { start: undefined, end: undefined };
        activePreset = null;
      }
    } else {
      dateRange = { start: undefined, end: undefined };
      activePreset = null;
    }

    // As the page read them, also from an older address
    selectedActions = data.filters.actions ?? [];

    if (untrack(() => selectedUser?.id) !== (actorId || undefined)) {
      untrack(clearUserFilter); // and the text that named another
      // The address only has the user's id. The entries in the list have the e-mail address.
      if (actorId) selectedUser = { id: actorId, email: actorEmail(data.logs) ?? actorId };
    }

    // Reset flag after the effect cycle completes
    queueMicrotask(() => {
      _isInitializingFromUrl = false;
    });
  });

  // Date preset functions (toggle behavior - click again to deselect)
  function setDatePreset(days: 7 | 30 | 90) {
    // Toggle off if clicking the same preset
    if (activePreset === days) {
      dateRange = { start: undefined, end: undefined };
      activePreset = null;
      return;
    }

    const tz = getLocalTimeZone();
    const endDate = today(tz); // Set to current day (applyFilters will add 1 day to make it inclusive)
    const startDate = today(tz).subtract({ days: days - 1 }); // Subtract days-1 to get actual range
    dateRange = { start: startDate, end: endDate };
    activePreset = days; // Track which preset is active
  }

  // Helper function to detect which preset matches a date range
  function detectPresetFromDateRange(
    start: CalendarDate | undefined,
    end: CalendarDate | undefined
  ): 7 | 30 | 90 | null {
    if (!start || !end) return null;

    const tz = getLocalTimeZone();
    const currentEnd = today(tz);

    // Check if end date matches today
    if (!end.compare(currentEnd)) {
      // Calculate days difference
      const daysDiff = currentEnd.toDate(tz).getTime() - start.toDate(tz).getTime();
      const days = Math.round(daysDiff / (1000 * 60 * 60 * 24)) + 1; // +1 to include both start and end

      // Check if it matches one of our presets
      if (days === 7) return 7;
      if (days === 30) return 30;
      if (days === 90) return 90;
    }

    return null;
  }

  function formatTimestamp(timestamp: string): string {
    const date = new Date(timestamp);
    const now = new Date();
    const diff = now.getTime() - date.getTime();
    const seconds = Math.floor(diff / 1000);
    const minutes = Math.floor(seconds / 60);
    const hours = Math.floor(minutes / 60);
    const days = Math.floor(hours / 24);

    if (days > 7) {
      return date.toLocaleDateString(getLocale());
    } else if (days > 0) {
      return m.audit_days_ago({ count: days });
    } else if (hours > 0) {
      return m.audit_hours_ago({ count: hours });
    } else if (minutes > 0) {
      return m.audit_minutes_ago({ count: minutes });
    } else {
      return m.audit_just_now();
    }
  }

  function formatFullTimestamp(timestamp: string): string {
    return new Date(timestamp).toLocaleString(getLocale());
  }

  // Rendered with {@html}: metadata holds user-provided values, so escape before adding markup.
  function formatJsonWithSyntaxHighlighting(obj: Record<string, unknown>): string {
    const json = escapeHtml(JSON.stringify(obj, null, 2));
    return json
      .replace(/"([^"]+)":/g, '<span class="text-blue-600 dark:text-blue-400">"$1"</span>:') // Keys
      .replace(/: "([^"]*)"/g, ': <span class="text-green-600 dark:text-green-400">"$1"</span>') // String values
      .replace(/: (\d+)/g, ': <span class="text-orange-600 dark:text-orange-400">$1</span>') // Numbers
      .replace(
        /: (true|false|null)/g,
        ': <span class="text-purple-600 dark:text-purple-400">$1</span>'
      ); // Booleans/null
  }

  function getActionBadgeClass(action: string): string {
    // Admin/security actions (critical - needs attention) - RED
    const adminActions = [
      "user_created",
      "user_updated",
      "user_deleted",
      "role_modified",
      "permission_changed",
      "tenant_settings_updated"
    ];

    // System actions - GRAY
    const systemActions = ["website_crawled", "website_crawl_probed"];

    if (adminActions.includes(action)) {
      return "bg-red-50 dark:bg-red-950 text-red-900 dark:text-red-300 border border-red-300 dark:border-red-700 font-medium";
    } else if (systemActions.includes(action)) {
      return "bg-gray-50 dark:bg-gray-900 text-gray-900 dark:text-gray-300 border border-gray-300 dark:border-gray-700 font-medium";
    } else {
      // All user content actions - BLUE (neutral, informational)
      return "bg-blue-50 dark:bg-blue-950 text-blue-900 dark:text-blue-300 border border-blue-300 dark:border-blue-700 font-medium";
    }
  }

  function toggleRowExpansion(logId: string) {
    if (expandedRows.has(logId)) {
      expandedRows.delete(logId);
    } else {
      expandedRows.add(logId);
    }
  }

  async function copyJsonToClipboard(json: Record<string, unknown>, logId: string) {
    if (await clipboard.copy(JSON.stringify(json, null, 2))) copiedRowId = logId;
  }

  /** The choices in the toolbar, as the page and its address name them. */
  function chosenFilters(): typeof listFilters {
    const { start, end } = dateRange ?? {};
    // Counted as the server does: an emoji is one character, not two.
    const isSearch = searchScope === "entity" && Array.from(searchQuery).length >= 3;
    return {
      from_date: start && end ? start.toString() : undefined,
      // Add 1 day to end date to make it inclusive (include full selected day)
      to_date: start && end ? end.add({ days: 1 }).toString() : undefined,
      actions: selectedActions.length > 0 ? selectedActions : undefined,
      actor_id: selectedUser?.id,
      search: isSearch ? searchQuery : undefined
    };
  }

  function applyFilters() {
    return showLogs(chosenFilters(), 1);
  }

  // A cross takes the filter it names off the list. Choices not yet applied stay
  // in the toolbar, and so does a filter on its way that has replaced the named one.
  const filtersInUse = () => (isFiltering ? askedFilters : listFilters);
  function removeFilter(...names: ("from_date" | "to_date" | "actor_id" | "search")[]) {
    const filters = { ...filtersInUse() };
    if (names.some((name) => filters[name] !== listFilters[name])) return;
    for (const name of names) filters[name] = undefined;
    return showLogs(filters, 1);
  }
  function removeAction(action: ActionType) {
    const filters = filtersInUse();
    if (!filters.actions?.includes(action)) return;
    const actions = filters.actions.filter((a) => a !== action);
    return showLogs({ ...filters, actions: actions.length ? actions : undefined }, 1);
  }

  // The access session lasts an hour. Once it has ended, ask for a new reason.
  function hasAccessEnded(error: unknown): boolean {
    if ((error as { status?: number })?.status !== 401) return false;
    useClientSideData = true; // keeps the answer the page loaded with from opening the log again
    hasSessionState = false;
    accessEnded = true;
    // The page loads again once there is a new reason, with the list asked for last.
    // One still on its way must not end the new access with a refusal it got under
    // the old one.
    if (isFiltering) putInAddress();
    latestRequest += 1;
    isFiltering = false;
    // The export goes on without questions until there is a new reason. A
    // cancellation that has been sent still gets its answer.
    if (exportJobId && exportStatus !== "cancelling") stopPolling();
    return true;
  }

  // Whoever worked in the log lost their place when it went, and continues at the
  // heading of the form that took its place. Anyone elsewhere is told and stays there.
  function handOverTo(heading: HTMLElement) {
    if (document.activeElement === document.body) heading.focus();
    else accessStatus = m.audit_access_ended_title();
  }

  // Without a navigation, which would load the page again. Filters that the
  // server refuses stay out of the address, or a reload would show the error.
  function putInAddress() {
    const params = new SvelteURLSearchParams();
    for (const [name, value] of Object.entries(askedQuery())) {
      if (value) params.set(name, String(value));
    }
    if (activeTab === "config") params.set("tab", "config");
    // eslint-disable-next-line svelte/no-navigation-without-resolve -- dynamic query string built from URLSearchParams
    replaceState(`/admin/audit-logs?${params}`, {});
  }

  async function showLogs(filters: typeof listFilters, pageNumber: number) {
    // Mark that we're using client-side filtering (prevents $effect from overwriting state)
    useClientSideData = true;

    const request = ++latestRequest;
    askedFilters = filters;
    askedPage = pageNumber;

    // Fetch data directly without triggering load function
    try {
      isFiltering = true;
      const response = await eneo.audit.list(serverFilters(askedQuery()));
      if (request !== latestRequest) return;
      putInAddress();
      logs = response.logs || [];
      totalCount = response.total_count || 0;
      currentPage = response.page || 1;
      totalPages = response.total_pages || 0;
      loadError = null;
      listFilters = filters;
    } catch (error: unknown) {
      if (request !== latestRequest) return;
      if (!hasAccessEnded(error)) toastError(error);
    } finally {
      if (request === latestRequest) isFiltering = false;
    }
  }

  function clearFilters() {
    dateRange = { start: undefined, end: undefined };
    selectedActions = [];
    selectedUser = null;
    searchScope = "entity";
    editSearch("");
    showScopeDropdown = false;
    activePreset = null; // Clear active preset

    // Refetch data with cleared filters (this also updates the URL)
    applyFilters();
  }

  /** The text of the search was typed in or cleared. */
  function editSearch(text: string) {
    searchQuery = text;
    // The text no longer names the user who was chosen by it. A user the page
    // was opened with is not in the field, and is kept while it searches entries.
    if (searchScope === "user") selectedUser = null;
    suggestUsers(text);
  }

  /** Suggest users for the text, or none when it is short or searches entries. */
  function suggestUsers(text: string) {
    // Ends the search for an earlier text, so its answer cannot bring back
    // suggestions once the text was changed, cleared or replaced by a choice.
    clearTimeout(userSearchTimer);
    const search = ++latestUserSearch;
    isSearchingUsers = false;
    userSearchCompleted = false;

    // Until the answer comes, those already found that the text still fits
    const searches = searchScope === "user" && text.length >= 3;
    const wanted = text.trim().toLowerCase();
    userSearchResults = searches
      ? userSearchResults.filter((user) => user.email.toLowerCase().includes(wanted))
      : [];
    showUserDropdown = userSearchResults.length > 0;
    if (!searches) return;

    userSearchTimer = setTimeout(async () => {
      isSearchingUsers = true;
      let found: UserSparse[] = [];
      try {
        const response = await eneo.users.list({
          includeDetails: true,
          search_email: text,
          page: 1,
          page_size: 10
        });
        found = response?.items || [];
      } catch (err) {
        console.error("User search failed:", err);
      }
      if (search !== latestUserSearch) return;
      userSearchResults = found;
      showUserDropdown = true; // whom it found, or that it found nobody
      isSearchingUsers = false;
      userSearchCompleted = true; // for the empty state, also after an error
    }, 300);
  }

  function selectUser(user: UserSparse) {
    selectedUser = user;
    chosenEmails[user.id] = user.email;
    searchQuery = user.email;
    suggestUsers("");
  }

  function clearUserFilter() {
    selectedUser = null;
    if (searchScope === "user") editSearch("");
  }

  function toggleAction(actionValue: ActionType) {
    if (selectedActions.includes(actionValue)) {
      selectedActions = selectedActions.filter((a) => a !== actionValue);
    } else {
      selectedActions = [...selectedActions, actionValue];
    }
  }

  // Handle scope change - preserve query and re-trigger search in new scope
  function handleScopeChange(newScope: "entity" | "user") {
    showScopeDropdown = false;
    if (newScope === searchScope) return;

    searchScope = newScope;
    selectedUser = null; // the text now searches entries, or names nobody yet
    searchQuery = searchQuery.slice(0, longestSearch); // an address that was chosen can be longer
    suggestUsers(searchQuery);
  }

  // These lists lie over the filters, so they go when the reader turns to
  // something else, with the mouse or the keyboard.
  function handleInteractionOutside(event: Event) {
    const target = event.target as HTMLElement;
    if (showScopeDropdown && !target.closest(".scope-dropdown-container")) {
      showScopeDropdown = false;
    }
    if (showUserDropdown && !target.closest(".user-dropdown-container")) {
      showUserDropdown = false;
    }
  }

  // The pager turns the pages of the list that is shown, so it waits for one on its way.
  function nextPage() {
    if (isFiltering) return;
    showLogs(listFilters, currentPage + 1);
  }

  function prevPage() {
    if (isFiltering) return;
    showLogs(listFilters, Math.max(1, currentPage - 1));
  }

  async function exportLogs(format: "csv" | "json") {
    const extension = format === "json" ? "jsonl" : "csv";
    const period = listFilters.from_date
      ? `${listFilters.from_date}_to_${lastDay(listFilters.to_date)}`
      : today(getLocalTimeZone()).toString();

    resetExportState();
    isExporting = true;
    exportStatus = "pending";
    exportFilename = `audit_logs_${period}.${extension}`;
    const step = ++exportStep;
    const reason = reasonsGiven;
    // The browser calls the backend itself, as it does for the log list, so
    // the audit access session cookie goes along.
    exportRequest = eneo.audit.requestExport({
      ...serverFilters(listFilters),
      format: extension
    });
    try {
      exportJobId = (await exportRequest).job_id;
      if (step !== exportStep) return; // it is being cancelled, or the page was left
      if (!accessEnded) void pollExport(); // or once there is a new reason
    } catch (err) {
      if (hasLeft) return;
      stopPolling(); // and there is nothing to cancel
      isExporting = false;
      exportStatus = "failed";
      // A refusal from before a new reason was given does not end the access it opened.
      if (reason === reasonsGiven && hasAccessEnded(err)) return;
      exportError = getErrorMessage(err, m.audit_export_failed());
    }
  }

  /** Ask how the export is going, again and again until it is over. */
  async function pollExport() {
    if (!exportJobId) return;
    const step = stopPolling();
    const askAgain = () => {
      pollTimer = setTimeout(pollExport, 2000);
    };
    try {
      const status = await eneo.audit.exportStatus({ job_id: exportJobId });
      if (step !== exportStep) return;
      exportStatus = status.status;
      exportProgress = status.progress;
      exportProcessedRecords = status.processed_records;
      exportTotalRecords = status.total_records;

      if (status.status === "completed" && isExportUnwanted) {
        endCancelled(m.audit_export_cancel_too_late());
      } else if (status.status === "completed") {
        if (!status.signed_download_url) {
          throw new Error("Export finished without a download link");
        }

        // Create a hidden link and click it to download. The link is the
        // backend's short-lived signed address for this one file.
        const a = document.createElement("a");
        a.href = new URL(status.signed_download_url, eneo.client.baseUrl).toString();
        a.download = exportFilename;
        document.body.appendChild(a);
        a.click();
        document.body.removeChild(a);

        isExporting = false;
        resetExportState();
      } else if (status.status === "failed") {
        exportError = status.error_message || m.audit_export_failed();
        isExporting = false;
      } else if (status.status === "cancelled") {
        exportError = m.audit_export_cancelled();
        isExporting = false;
      } else {
        askAgain(); // pending or processing
      }
    } catch (err) {
      if (step !== exportStep || hasAccessEnded(err)) return;
      const isRefused = [403, 404].includes((err as { status?: number })?.status ?? 0);
      if (!isRefused && exportStatus !== "completed") {
        // Whatever kept the answer away, the export goes on at the server.
        exportStatus = "unknown";
        askAgain();
        return;
      }
      isExporting = false;
      exportStatus = "failed";
      exportError = m.audit_export_status_error();
    }
  }

  /** Neither the next question nor the answer to an earlier one counts any more. */
  function stopPolling(): number {
    clearTimeout(pollTimer);
    return ++exportStep;
  }

  function cancelExport() {
    if (exportStatus === "cancelling") return;
    isExportUnwanted = true;
    exportStatus = "cancelling";
    void sendCancellation();
  }

  async function sendCancellation() {
    const step = stopPolling();
    let wasOver = false;
    try {
      const { job_id } = await exportRequest;
      if (accessEnded) return; // sent once there is a new reason
      await eneo.audit.cancelExport({ job_id });
    } catch (err) {
      if (step !== exportStep) return;
      if (hasAccessEnded(err)) return; // sent again once there is a new reason
      // An export that is over cannot be cancelled.
      if (![400, 404].includes((err as { status?: number })?.status ?? 0)) {
        toastError(err);
        exportStatus = "processing"; // it still runs, and can be cancelled again
        void pollExport();
        return;
      }
      wasOver = true;
    }
    if (step !== exportStep) return;
    endCancelled(wasOver ? m.audit_export_cancel_too_late() : m.audit_export_cancel_accepted());
  }

  function endCancelled(message: string) {
    exportStatus = "cancelled";
    exportError = message;
    isExporting = false;
  }

  function resetExportState() {
    exportProgress = 0;
    exportJobId = null;
    exportStatus = null;
    exportError = null;
    isExportUnwanted = false;
    exportProcessedRecords = 0;
    exportTotalRecords = 0;
  }

  // Answers still on their way when the page is left must not change the address
  // of the page that follows, open the log again or download a file there.
  let hasLeft = false;
  onDestroy(() => {
    hasLeft = true;
    latestRequest += 1;
    clearTimeout(userSearchTimer);
    latestUserSearch += 1;
    stopPolling();
  });

  // Count active filters
  let activeFilterCount = $derived(
    (listFilters.from_date || listFilters.to_date ? 1 : 0) +
      (listFilters.actions?.length ?? 0) + // Count each action as a filter
      (listFilters.actor_id ? 1 : 0) +
      (listFilters.search ? 1 : 0)
  );

  const dateFilterLabel = $derived(
    `${listFilters.from_date ?? ""} – ${lastDay(listFilters.to_date)}`
  );
  // Every log in a list for one user names that user. The toolbar may already hold another.
  const userFilterLabel = $derived.by(() => {
    const id = listFilters.actor_id ?? "";
    return actorEmail(logs) ?? chosenEmails[id] ?? id;
  });

  function actorEmail(entries: typeof logs): string | undefined {
    return (entries[0]?.metadata.actor as { email?: string } | undefined)?.email;
  }

  /** The last day in the list: `to_date` is the day after it. */
  function lastDay(toDate: string | undefined): string {
    if (!toDate) return "";
    try {
      return parseDate(toDate).subtract({ days: 1 }).toString();
    } catch {
      return toDate;
    }
  }

  // Retention policy functions
  async function saveRetentionPolicy() {
    try {
      isSavingRetention = true;
      retentionError = null;

      const retentionDaysNum = parseInt(retentionInputValue) || 0;
      if (retentionDaysNum < 1 || retentionDaysNum > 2555) {
        retentionError = m.audit_retention_range();
        return;
      }

      const updated = await eneo.audit.updateRetentionPolicy({
        retention_days: retentionDaysNum
      });

      retentionDays = updated.retention_days;
      isEditingRetention = false;
    } catch (err) {
      retentionError = getErrorMessage(err);
    } finally {
      isSavingRetention = false;
    }
  }

  function editRetention() {
    retentionInputValue = String(retentionDays);
    isEditingRetention = true;
  }

  function cancelRetentionEdit() {
    isEditingRetention = false;
    retentionError = null;
  }

  // Calculate cutoff date for retention
  function getRetentionCutoffDate(days: number): string {
    const cutoff = new SvelteDate();
    cutoff.setDate(cutoff.getDate() - days);
    return cutoff.toLocaleDateString("sv-SE");
  }
</script>

<svelte:head>
  <title>Eneo.ai – {m.admin()} – {m.audit_logs()}</title>
</svelte:head>

<svelte:window onclick={handleInteractionOutside} onfocusin={handleInteractionOutside} />

<p class="sr-only" role="status">
  {accessStatus || (exportStatus === "cancelling" ? m.audit_export_cancelling() : "")}
</p>

<Page.Root>
  <Page.Header>
    <div class="flex items-center gap-4">
      <Page.Title title={m.audit_logs()}></Page.Title>
    </div>
    {#if activeTab === "logs" && hasSession}
      <div
        bind:this={exportArea}
        role="group"
        aria-label={m.audit_export_area()}
        tabindex="-1"
        class="focus-visible:ring-accent-default rounded-lg outline-none focus-visible:ring-2 focus-visible:ring-offset-4"
      >
        {#if isExporting}
          <!-- Export Progress UI -->
          <div class="flex items-center gap-3">
            <div class="flex min-w-[200px] flex-col gap-1">
              <div class="flex items-center justify-between text-xs">
                <span class="text-muted">{exportLabel}</span>
                <span class="text-default font-medium">{exportProgress}%</span>
              </div>
              <Progress
                value={exportProgress}
                class="h-2"
                indicatorClass={exportProgress === 100 ? "bg-positive-default" : undefined}
                aria-label={exportLabel}
              />
              {#if exportTotalRecords > 0}
                <span class="text-muted text-xs">
                  {exportProcessedRecords.toLocaleString()} / {exportTotalRecords.toLocaleString()}
                  {m.audit_records()}
                </span>
              {/if}
            </div>
            <Button
              variant="ghost"
              onclick={cancelExport}
              class="text-red-600 hover:bg-red-50 hover:text-red-700 dark:text-red-400 dark:hover:bg-red-950 dark:hover:text-red-300"
            >
              <IconXMark class="h-4 w-4" />
              {m.audit_cancel()}
            </Button>
          </div>
        {:else if exportError}
          <!-- Export Error UI -->
          <div class="flex items-center gap-3">
            <div
              role="alert"
              class={[
                "flex items-center gap-2 rounded-md border px-3 py-2 text-sm",
                exportStatus === "cancelled"
                  ? "border-default bg-subtle text-default"
                  : "border-red-200 bg-red-50 text-red-700 dark:border-red-800 dark:bg-red-950 dark:text-red-300"
              ]}
            >
              <IconInfo class="h-4 w-4" />
              <span>{exportError}</span>
            </div>
            <Button variant="ghost" onclick={resetExportState} aria-label={m.dismiss()}>
              <IconXMark class="h-4 w-4" />
            </Button>
          </div>
        {:else}
          <!-- Normal Export Buttons -->
          <div class="flex gap-[1px]">
            <Button onclick={() => exportLogs("csv")} disabled={!canExport} class="!rounded-r-none">
              <IconDownload class="h-4 w-4" />
              {m.audit_export_with_count({ count: totalCount })}
            </Button>
            <DropdownMenu.Root>
              <DropdownMenu.Trigger disabled={!canExport}>
                {#snippet child({ props })}
                  <Button
                    {...props}
                    size="icon"
                    class="!rounded-l-none"
                    aria-label={m.audit_export_format_options()}
                  >
                    <IconChevronDown></IconChevronDown>
                  </Button>
                {/snippet}
              </DropdownMenu.Trigger>
              <DropdownMenu.Content align="end" bind:ref={formatMenu}>
                <DropdownMenu.Item onSelect={() => exportLogs("csv")}>
                  <IconDownload size="sm"></IconDownload>
                  {m.audit_download_csv()}
                </DropdownMenu.Item>
                <DropdownMenu.Item onSelect={() => exportLogs("json")}>
                  <IconDownload size="sm"></IconDownload>
                  {m.audit_download_json()}
                </DropdownMenu.Item>
              </DropdownMenu.Content>
            </DropdownMenu.Root>
          </div>
        {/if}
      </div>
    {/if}
  </Page.Header>

  <Page.Main>
    {#if !(activeTab === "logs" && !hasSession)}
      <!-- Description with better spacing and visual treatment -->
      <div class="mb-6 px-4 pt-4 sm:px-6 lg:px-8">
        <p class="text-muted text-sm leading-relaxed">
          {m.audit_logs_description()}
        </p>
      </div>

      <!-- Tabs with improved styling -->
      <div class="mb-6 px-4 sm:px-6 lg:px-8">
        <div class="bg-subtle border-default inline-flex gap-1 rounded-lg border p-1.5 shadow-sm">
          <button
            onclick={() => switchTab("logs")}
            class={`flex items-center justify-center gap-2 rounded-md px-6 py-2.5 text-sm font-semibold transition-all duration-150 ${
              activeTab === "logs"
                ? "bg-accent-default text-on-fill ring-accent-default/20 shadow-accent-default/25 shadow-md ring-1"
                : "text-muted hover:text-default hover:bg-hover-default hover:scale-[1.02] active:scale-[0.98]"
            }`}
          >
            <FileText class="h-4 w-4" />
            {m.audit_tab_logs()}
          </button>
          <button
            onclick={() => switchTab("config")}
            class={`flex items-center justify-center gap-2 rounded-md px-6 py-2.5 text-sm font-semibold transition-all duration-150 ${
              activeTab === "config"
                ? "bg-accent-default text-on-fill ring-accent-default/20 shadow-accent-default/25 shadow-md ring-1"
                : "text-muted hover:text-default hover:bg-hover-default hover:scale-[1.02] active:scale-[0.98]"
            }`}
          >
            <Settings class="h-4 w-4" />
            {m.audit_tab_config()}
          </button>
        </div>
      </div>
    {/if}

    {#if activeTab === "logs"}
      <!-- Logs Tab Content -->
      {#if !hasSession}
        <!-- Access Justification Form -->
        <AccessJustificationForm
          onSubmit={handleJustificationSubmit}
          replacesLog={accessEnded ? handOverTo : undefined}
        />
      {:else}
        <div
          bind:this={logArea}
          role="region"
          aria-label={m.audit_logs()}
          tabindex="-1"
          class="focus-visible:ring-accent-default rounded-lg px-4 pb-8 outline-none focus-visible:ring-2 focus-visible:ring-inset sm:px-6 lg:px-8"
        >
          <!-- Retention Policy Section -->
          <div
            class="border-default bg-subtle mb-8 rounded-xl border p-5 transition-shadow duration-200 hover:shadow-md"
          >
            <div class="mb-3 flex items-center justify-between">
              <div class="flex items-center gap-2.5">
                <div class="bg-accent/10 rounded-lg p-1.5">
                  <Shield class="text-accent h-5 w-5" />
                </div>
                <div>
                  <h3 class="text-default text-sm font-semibold">{m.audit_retention_policy()}</h3>
                  <p class="text-muted mt-0.5 text-xs">
                    {m.audit_retention_subtitle()}
                  </p>
                </div>
              </div>
              {#if retentionDays !== null && !isEditingRetention}
                <Button onclick={editRetention} variant="ghost" class="min-w-[80px]">
                  {m.audit_retention_edit()}
                </Button>
              {/if}
            </div>

            {#if retentionDays === null}
              <p class="text-default text-sm">{m.audit_retention_unavailable()}</p>
            {:else if !isEditingRetention}
              <!-- Display Mode -->
              <div class="bg-primary space-y-2 rounded-lg p-4" transition:slide={{ duration: 200 }}>
                <div class="flex items-start gap-3">
                  <div class="bg-accent/10 rounded-md p-1.5">
                    <Calendar class="text-accent h-4 w-4" />
                  </div>
                  <div class="flex-1">
                    <div class="mb-1 flex items-baseline gap-2">
                      <span class="text-default text-lg font-semibold">{retentionDays}</span>
                      <span class="text-muted text-xs">
                        {retentionDays === 1
                          ? m.audit_retention_day_unit()
                          : m.audit_retention_days_unit()}
                        {retentionDays === 365
                          ? ` (1 ${m.audit_retention_year()})`
                          : retentionDays === 730
                            ? ` (2 ${m.audit_retention_years()})`
                            : retentionDays === 90
                              ? ` (3 ${m.audit_retention_months()})`
                              : retentionDays === 2555
                                ? ` (7 ${m.audit_retention_years()})`
                                : ""}
                      </span>
                    </div>
                    <p class="text-muted text-xs leading-relaxed">
                      {m.audit_retention_cutoff({ date: getRetentionCutoffDate(retentionDays) })}
                    </p>
                  </div>
                </div>
              </div>
            {:else}
              <!-- Edit Mode -->
              <div class="space-y-3" transition:slide={{ duration: 200 }}>
                <div class="bg-primary space-y-3 rounded-lg p-4">
                  <div class="max-w-xl">
                    <label
                      for={`${uid}-retention-days`}
                      class="text-default mb-2 block text-xs font-semibold"
                      >{m.audit_retention_period_label()}</label
                    >
                    <div class="mb-4 flex flex-col items-start gap-2 sm:flex-row sm:items-center">
                      <div class="flex items-center gap-2">
                        <TextInput
                          id={`${uid}-retention-days`}
                          bind:value={retentionInputValue}
                          type="number"
                          min="1"
                          max="2555"
                          class="w-20 text-center text-sm font-medium"
                        />
                        <span class="text-muted text-xs">
                          {m.audit_retention_days_unit()}
                        </span>
                      </div>
                      <div class="text-muted text-xs">
                        {retentionInputNum === 365
                          ? `(1 ${m.audit_retention_year()})`
                          : retentionInputNum === 730
                            ? `(2 ${m.audit_retention_years()})`
                            : retentionInputNum === 90
                              ? `(3 ${m.audit_retention_months()})`
                              : retentionInputNum === 2555
                                ? `(7 ${m.audit_retention_years()})`
                                : ""}
                      </div>
                    </div>
                    <div class="mb-3 grid grid-cols-2 gap-2 sm:grid-cols-4">
                      <Button
                        onclick={() => (retentionInputValue = "90")}
                        variant={retentionInputNum === 90 ? "default" : "ghost"}
                        class="w-full text-sm font-medium"
                      >
                        {m.audit_preset_3_months()}
                      </Button>
                      <Button
                        onclick={() => (retentionInputValue = "365")}
                        variant={retentionInputNum === 365 ? "default" : "ghost"}
                        class="w-full text-sm font-medium"
                      >
                        {m.audit_preset_1_year()}
                      </Button>
                      <Button
                        onclick={() => (retentionInputValue = "730")}
                        variant={retentionInputNum === 730 ? "default" : "ghost"}
                        class="w-full text-sm font-medium"
                      >
                        {m.audit_preset_2_years()}
                      </Button>
                      <Button
                        onclick={() => (retentionInputValue = "2555")}
                        variant={retentionInputNum === 2555 ? "default" : "ghost"}
                        class="w-full text-sm font-medium"
                      >
                        {m.audit_preset_7_years()}
                      </Button>
                    </div>
                  </div>
                </div>

                {#if retentionInputNum !== retentionDays}
                  <div
                    class={`rounded-lg border-l-4 p-2.5 text-xs transition-all ${
                      retentionInputNum < retentionDays
                        ? "border border-red-200 border-l-red-500 bg-red-50 dark:border-red-800 dark:bg-red-950/50"
                        : "border border-blue-200 border-l-blue-500 bg-blue-50 dark:border-blue-800 dark:bg-blue-950/50"
                    }`}
                  >
                    {#if retentionInputNum < retentionDays}
                      <div class="flex items-start gap-2.5">
                        <div class="rounded-full bg-red-100 p-1.5 dark:bg-red-900">
                          <IconInfo class="h-4 w-4 text-red-600 dark:text-red-400" />
                        </div>
                        <div class="flex-1 space-y-1">
                          <p class="text-xs font-semibold text-red-900 dark:text-red-200">
                            {m.audit_retention_warning_title()}
                          </p>
                          <p class="text-xs leading-[1.4] text-red-800 dark:text-red-300">
                            {m.audit_retention_warning_desc({
                              date: getRetentionCutoffDate(retentionInputNum)
                            })}
                          </p>
                        </div>
                      </div>
                    {:else}
                      <div class="flex items-start gap-2.5">
                        <div class="rounded-full bg-blue-100 p-1.5 dark:bg-blue-900">
                          <IconInfo class="h-4 w-4 text-blue-600 dark:text-blue-400" />
                        </div>
                        <div class="flex-1 space-y-1">
                          <p class="text-xs font-semibold text-blue-900 dark:text-blue-200">
                            {m.audit_retention_info_title()}
                          </p>
                          <p class="text-xs leading-[1.4] text-blue-800 dark:text-blue-300">
                            {m.audit_retention_info_desc()}
                          </p>
                        </div>
                      </div>
                    {/if}
                  </div>
                {/if}

                {#if retentionError}
                  <div class="text-xs text-red-600 dark:text-red-400">
                    {retentionError}
                  </div>
                {/if}

                <div class="border-default mt-3 border-t pt-3">
                  <p class="text-muted mb-2 text-xs">
                    {m.audit_retention_range()}
                  </p>
                  <div class="flex items-center justify-end gap-2">
                    <Button
                      onclick={cancelRetentionEdit}
                      variant="ghost"
                      disabled={isSavingRetention}
                      class="min-w-[80px] text-sm font-medium"
                    >
                      {m.audit_retention_cancel()}
                    </Button>
                    <Button
                      onclick={saveRetentionPolicy}
                      disabled={isSavingRetention || retentionInputNum === retentionDays}
                      class="min-w-[120px] text-sm font-medium"
                    >
                      {#if isSavingRetention}
                        <div class="flex items-center gap-2">
                          <div
                            class="h-3 w-3 animate-spin rounded-full border-2 border-current border-t-transparent"
                          ></div>
                          {m.audit_retention_saving()}
                        </div>
                      {:else}
                        {m.audit_retention_save()}
                      {/if}
                    </Button>
                  </div>
                </div>
              </div>
            {/if}
          </div>

          <!-- Error State -->
          {#if loadError}
            <div
              class="mb-6 flex items-center gap-3 rounded-lg border border-red-200 bg-red-50 p-4 dark:border-red-800 dark:bg-red-900/20"
            >
              <IconInfo class="h-5 w-5 text-red-600 dark:text-red-400" />
              <p class="text-sm text-red-800 dark:text-red-200">{m.audit_error_loading()}</p>
              <Button onclick={() => window.location.reload()} variant="outline" class="ml-auto">
                {m.audit_retry()}
              </Button>
            </div>
          {/if}

          <!-- Filter Toolbar -->
          <div class="border-default bg-subtle mb-4 rounded-lg border p-4">
            <div class="flex flex-wrap items-center gap-3">
              <!-- Scoped Search (first, fills available space) -->
              <div
                class="scope-dropdown-container user-dropdown-container relative min-w-[280px] flex-1"
              >
                <!-- Scope trigger (inside input, left side) -->
                <div class="absolute top-1/2 left-2 z-10 flex -translate-y-1/2 items-center">
                  <button
                    onclick={() => (showScopeDropdown = !showScopeDropdown)}
                    aria-haspopup="listbox"
                    aria-expanded={showScopeDropdown}
                    aria-label={m.audit_search_scope_aria({
                      scope:
                        searchScope === "entity"
                          ? m.audit_search_scope_entity()
                          : m.audit_search_scope_user()
                    })}
                    class="text-muted bg-subtle/80 border-default/40 hover:bg-hover-default hover:text-default hover:border-default/60 focus-visible:ring-accent-default flex h-7 items-center
                    gap-1.5 rounded-md border px-2.5
                    text-xs font-semibold transition-all
                    duration-150 focus:outline-none focus-visible:ring-2 focus-visible:ring-offset-1"
                  >
                    {searchScope === "entity"
                      ? m.audit_search_scope_entity()
                      : m.audit_search_scope_user()}
                    <IconChevronDown
                      class={`h-3 w-3 transition-transform duration-150 ${showScopeDropdown ? "rotate-180" : ""}`}
                    />
                  </button>

                  <!-- Scope Dropdown menu -->
                  {#if showScopeDropdown}
                    <div
                      role="listbox"
                      aria-label={m.audit_select_search_scope()}
                      class="bg-primary border-default absolute top-full left-0 z-30 mt-1.5 min-w-[140px] overflow-hidden rounded-lg border py-1 shadow-lg"
                      transition:slide={{ duration: 150 }}
                    >
                      <button
                        role="option"
                        aria-selected={searchScope === "entity"}
                        onclick={() => handleScopeChange("entity")}
                        class="flex w-full items-center justify-between gap-2 px-3 py-2 text-left text-sm transition-colors
                        {searchScope === 'entity'
                          ? 'text-accent-default bg-accent-default/5 font-medium'
                          : 'text-default hover:bg-subtle'}"
                      >
                        {m.audit_search_scope_entity()}
                        {#if searchScope === "entity"}
                          <IconCheck class="text-accent-default h-4 w-4" />
                        {/if}
                      </button>
                      <button
                        role="option"
                        aria-selected={searchScope === "user"}
                        onclick={() => handleScopeChange("user")}
                        class="flex w-full items-center justify-between gap-2 px-3 py-2 text-left text-sm transition-colors
                        {searchScope === 'user'
                          ? 'text-accent-default bg-accent-default/5 font-medium'
                          : 'text-default hover:bg-subtle'}"
                      >
                        {m.audit_search_scope_user()}
                        {#if searchScope === "user"}
                          <IconCheck class="text-accent-default h-4 w-4" />
                        {/if}
                      </button>
                    </div>
                  {/if}

                  <!-- Visual divider -->
                  <div class="bg-default/40 ml-2 h-6 w-px"></div>
                </div>

                <!-- Search input -->
                <input
                  type="text"
                  bind:value={searchQuery}
                  oninput={(e) => editSearch(e.currentTarget.value)}
                  onfocus={() =>
                    searchScope === "user" &&
                    searchQuery.length >= 3 &&
                    (userSearchResults.length > 0 || userSearchCompleted) &&
                    (showUserDropdown = true)}
                  placeholder={searchScope === "entity"
                    ? m.audit_search_placeholder_entity()
                    : m.audit_search_placeholder_user()}
                  aria-label={searchScope === "entity"
                    ? m.audit_search_placeholder_entity()
                    : m.audit_search_placeholder_user()}
                  maxlength={longestSearch}
                  autocomplete="off"
                  class="border-default bg-primary text-default placeholder:text-muted focus:ring-accent-default/30 focus:border-accent-default h-11 w-full rounded-lg border pr-10
                  pl-32 text-sm transition-all duration-150 focus:ring-2 focus:outline-none"
                />

                <!-- Clear button (right side) -->
                {#if searchQuery.length > 0}
                  <button
                    onclick={() => editSearch("")}
                    class="text-muted hover:text-default hover:bg-hover-default focus-visible:ring-accent-default absolute top-1/2 right-2 -translate-y-1/2
                    rounded-md p-1.5 transition-all
                    duration-150 focus:outline-none focus-visible:ring-2"
                    aria-label={m.audit_search_clear()}
                  >
                    <IconXMark class="h-4 w-4" />
                  </button>
                {/if}

                <!-- Loading spinner for user search -->
                {#if isSearchingUsers && searchScope === "user"}
                  <div class="absolute top-1/2 right-8 -translate-y-1/2">
                    <div
                      class="border-accent-default h-4 w-4 animate-spin rounded-full border-2 border-t-transparent"
                    ></div>
                  </div>
                {/if}

                <!-- User dropdown results (only when scope = 'user') -->
                {#if searchScope === "user" && showUserDropdown && userSearchResults.length > 0}
                  <div
                    role="listbox"
                    aria-label={m.audit_user_search_results()}
                    class="border-default bg-primary absolute top-full right-0 left-0 z-20 mt-2 max-h-64 overflow-y-auto rounded-lg border shadow-xl"
                    transition:slide={{ duration: 150 }}
                  >
                    {#each userSearchResults as user, index (user.id || index)}
                      <button
                        role="option"
                        aria-selected={false}
                        onclick={() => selectUser(user)}
                        class="hover:bg-accent-default/5 focus:bg-accent-default/5 w-full px-4 py-3 text-left
                        transition-colors focus:outline-none
                        {index > 0 ? 'border-default/50 border-t' : ''}"
                      >
                        <div class="flex items-center gap-3">
                          <div
                            class="bg-accent-default/10 text-accent-default flex h-8 w-8 items-center justify-center rounded-full text-xs font-semibold"
                          >
                            {user.email.charAt(0).toUpperCase()}
                          </div>
                          <span class="text-default text-sm font-medium">{user.email}</span>
                        </div>
                      </button>
                    {/each}
                  </div>
                {/if}

                <!-- Empty state for user search (only shows after search completes with 0 results) -->
                {#if searchScope === "user" && showUserDropdown && searchQuery.length >= 3 && userSearchCompleted && userSearchResults.length === 0}
                  <div
                    class="border-default bg-primary absolute top-full right-0 left-0 z-20 mt-2 rounded-lg border p-4 shadow-lg"
                    transition:fade={{ duration: 150 }}
                  >
                    <div class="flex flex-col items-center gap-2 py-2 text-center">
                      <div class="bg-muted/20 rounded-full p-2">
                        <IconXMark class="text-muted h-5 w-5" />
                      </div>
                      <p class="text-muted text-sm">{m.audit_no_users_found()}</p>
                      <p class="text-muted/70 text-xs">{m.audit_try_different_search()}</p>
                    </div>
                  </div>
                {/if}
              </div>

              <!-- Filters Row (second) -->
              <div class="flex flex-wrap items-center gap-2 sm:gap-3 lg:gap-4">
                <DateRangePicker bind:value={dateRange} />

                <!-- Quick filter buttons (connected button group) -->
                <div
                  class="border-default/60 bg-subtle/50 flex h-10 flex-shrink-0 items-center overflow-hidden rounded-lg border"
                  role="group"
                  aria-label={m.audit_quick_date_presets()}
                >
                  <button
                    onclick={() => setDatePreset(7)}
                    aria-pressed={activePreset === 7}
                    class={`focus-visible:ring-accent-default px-4 py-2 text-xs font-semibold transition-all duration-150 focus:outline-none focus-visible:ring-2 focus-visible:ring-inset ${
                      activePreset === 7
                        ? "bg-accent-default text-white shadow-sm"
                        : "text-muted hover:bg-hover-default hover:text-default active:scale-95"
                    }`}
                  >
                    {m.audit_date_7d()}
                  </button>
                  <button
                    onclick={() => setDatePreset(30)}
                    aria-pressed={activePreset === 30}
                    class={`border-default/40 focus-visible:ring-accent-default border-x px-4 py-2 text-xs font-semibold transition-all duration-150 focus:outline-none focus-visible:ring-2 focus-visible:ring-inset ${
                      activePreset === 30
                        ? "bg-accent-default border-x-transparent text-white shadow-sm"
                        : "text-muted hover:bg-hover-default hover:text-default active:scale-95"
                    }`}
                  >
                    {m.audit_date_30d()}
                  </button>
                  <button
                    onclick={() => setDatePreset(90)}
                    aria-pressed={activePreset === 90}
                    class={`focus-visible:ring-accent-default px-4 py-2 text-xs font-semibold transition-all duration-150 focus:outline-none focus-visible:ring-2 focus-visible:ring-inset ${
                      activePreset === 90
                        ? "bg-accent-default text-white shadow-sm"
                        : "text-muted hover:bg-hover-default hover:text-default active:scale-95"
                    }`}
                  >
                    {m.audit_date_90d()}
                  </button>
                </div>

                <!-- Action Multi-Select -->
                <div class="relative min-w-[200px] sm:min-w-[220px]">
                  <Popover.Root bind:open={showActionDropdown}>
                    <Popover.Trigger>
                      {#snippet child({ props })}
                        <Button
                          {...props}
                          variant="outline"
                          class="w-full justify-between"
                          aria-label={selectedActions.length === 0
                            ? m.audit_all_actions()
                            : `${selectedActions.length} ${m.audit_actions_selected()}`}
                        >
                          <span
                            class={selectedActions.length === 0 ? "text-muted" : "text-default"}
                          >
                            {#if selectedActions.length === 0}
                              {m.audit_all_actions()}
                            {:else if selectedActions.length === 1}
                              {actionOptions.find((o) => o.value === selectedActions[0])?.label}
                            {:else}
                              {selectedActions.length} {m.audit_actions_selected()}
                            {/if}
                          </span>
                          <IconChevronDown
                            class={`text-muted h-4 w-4 transition-transform duration-200 ${showActionDropdown ? "rotate-180" : ""}`}
                          />
                        </Button>
                      {/snippet}
                    </Popover.Trigger>
                    <Popover.Content align="start" class="w-auto gap-0 overflow-hidden p-0">
                      <!-- Container with search and scrollable list -->
                      <div class="min-w-[280px] sm:min-w-[300px]">
                        <!-- Search input (sticky at top) -->
                        <div class="bg-primary border-default sticky top-0 z-30 border-b p-2">
                          <input
                            type="text"
                            bind:value={actionSearchQuery}
                            placeholder={m.audit_search_actions_placeholder()}
                            class="border-default bg-subtle text-default placeholder:text-muted focus:ring-accent-default/30 focus:border-accent-default h-8 w-full rounded-md border
                            px-3 text-sm transition-all duration-150 focus:ring-2 focus:outline-none"
                            onclick={(e) => e.stopPropagation()}
                          />
                        </div>

                        <!-- Selected count header when items are selected -->
                        {#if selectedActions.length > 0}
                          <div
                            class="bg-primary border-default sticky top-10 z-20 flex items-center justify-between border-b px-3 py-2 text-xs font-medium shadow-sm"
                          >
                            <span class="text-muted"
                              >{selectedActions.length} {m.audit_actions_selected()}</span
                            >
                            <button
                              class="text-accent-default hover:bg-accent-default focus-visible:ring-accent-default rounded px-2 py-1 transition-all duration-150 hover:text-white focus:outline-none focus-visible:ring-2"
                              onclick={() => {
                                selectedActions = [];
                              }}
                              aria-label={m.audit_clear_selected_actions()}
                            >
                              {m.audit_clear_all()}
                            </button>
                          </div>
                        {/if}

                        <!-- Scrollable list -->
                        <div
                          class="relative max-h-[40vh] overflow-y-auto overscroll-contain scroll-smooth sm:max-h-[250px]"
                          role="listbox"
                          aria-multiselectable="true"
                          aria-label={m.audit_all_actions()}
                        >
                          <!-- Items list -->
                          {#if filteredActionOptions.length === 0}
                            <div class="text-muted px-3 py-4 text-center text-sm">
                              {m.audit_no_actions_found()}
                            </div>
                          {:else}
                            {#each filteredActionOptions as option (option.value)}
                              {@const isSelected = selectedActions.includes(
                                option.value as ActionType
                              )}
                              <button
                                role="option"
                                aria-selected={isSelected}
                                tabindex={showActionDropdown ? 0 : -1}
                                class={`bg-primary hover:bg-hover-default focus:bg-hover-default focus-visible:ring-accent-default/50 flex w-full items-center gap-3 px-3 py-2.5 text-left text-sm
                              transition-all duration-150 focus:outline-none focus-visible:ring-2 focus-visible:ring-inset sm:py-2
                              ${isSelected ? "bg-accent-default/5" : ""}`}
                                onclick={() => toggleAction(option.value as ActionType)}
                                onkeydown={(e) => {
                                  if (e.key === "Enter" || e.key === " ") {
                                    e.preventDefault();
                                    toggleAction(option.value as ActionType);
                                  }
                                }}
                              >
                                <span
                                  class={`flex h-5 w-5 shrink-0 items-center justify-center rounded border-2 transition-all duration-200 sm:h-4 sm:w-4 ${
                                    isSelected
                                      ? "bg-accent-default border-accent-default shadow-accent-default/25 scale-100 shadow-sm"
                                      : "border-default/60 hover:border-default scale-95 hover:scale-100"
                                  }`}
                                  aria-hidden="true"
                                >
                                  {#if isSelected}
                                    <IconCheck class="text-on-fill h-3 w-3" />
                                  {/if}
                                </span>
                                <span
                                  class={`flex-1 ${isSelected ? "text-default font-medium" : "text-default"}`}
                                >
                                  {option.label}
                                </span>
                                {#if isSelected}
                                  <span class="sr-only">{m.audit_option_selected()}</span>
                                {/if}
                              </button>
                            {/each}
                          {/if}

                          <!-- Scroll fade indicator at bottom -->
                          <div
                            class="from-primary pointer-events-none sticky bottom-0 z-10 h-4 bg-gradient-to-t to-transparent"
                            aria-hidden="true"
                          ></div>
                        </div>
                      </div>
                    </Popover.Content>
                  </Popover.Root>
                </div>

                <!-- Apply Filters Button -->
                <Button onclick={() => applyFilters()} disabled={isFiltering} class="min-w-[100px]">
                  {#if isFiltering}
                    <div class="flex items-center gap-2">
                      <div
                        class="h-4 w-4 animate-spin rounded-full border-2 border-current border-t-transparent"
                      ></div>
                      {m.audit_applying()}
                    </div>
                  {:else}
                    {m.audit_apply_filters()}
                  {/if}
                </Button>
              </div>
            </div>
          </div>

          <!-- Active Filter Chips (OUTSIDE toolbar) -->
          {#if activeFilterCount > 0}
            <div class="mb-4 flex flex-wrap items-center gap-2">
              {#if listFilters.from_date || listFilters.to_date}
                <span
                  transition:scale={{ duration: 150, start: 0.9 }}
                  class="inline-flex items-center gap-1.5 rounded-full bg-blue-50 px-3 py-1 text-xs shadow-sm dark:bg-blue-950"
                >
                  <span class="text-blue-800 dark:text-blue-300">
                    {dateFilterLabel}
                  </span>
                  <button
                    aria-label={m.audit_remove_filter({ filter: dateFilterLabel })}
                    onclick={() => {
                      const { from_date, to_date } = chosenFilters();
                      if (from_date === listFilters.from_date && to_date === listFilters.to_date) {
                        dateRange = { start: undefined, end: undefined };
                        activePreset = null;
                      }
                      removeFilter("from_date", "to_date");
                    }}
                    class="rounded-full p-0.5 transition-all duration-150 hover:scale-110 hover:bg-blue-100 dark:hover:bg-blue-900"
                  >
                    <IconXMark class="h-3 w-3 text-blue-700 dark:text-blue-300" />
                  </button>
                </span>
              {/if}

              {#each listFilters.actions ?? [] as action (action)}
                <span
                  transition:scale={{ duration: 150, start: 0.9 }}
                  class="inline-flex items-center gap-1.5 rounded-full bg-purple-50 px-3 py-1 text-xs shadow-sm dark:bg-purple-950"
                >
                  <span class="text-purple-800 dark:text-purple-300">
                    {getActionLabel(action)}
                  </span>
                  <button
                    aria-label={m.audit_remove_filter({ filter: getActionLabel(action) })}
                    onclick={() => {
                      selectedActions = selectedActions.filter((a) => a !== action);
                      removeAction(action);
                    }}
                    class="rounded-full p-0.5 transition-all duration-150 hover:scale-110 hover:bg-purple-100 dark:hover:bg-purple-900"
                  >
                    <IconXMark class="h-3 w-3 text-purple-700 dark:text-purple-300" />
                  </button>
                </span>
              {/each}

              {#if listFilters.actor_id}
                <span
                  transition:scale={{ duration: 150, start: 0.9 }}
                  class="inline-flex items-center gap-1.5 rounded-full bg-green-50 px-3 py-1 text-xs shadow-sm dark:bg-green-950"
                >
                  <span class="text-green-800 dark:text-green-300">
                    {m.audit_filtering_by_user()}: {userFilterLabel}
                  </span>
                  <button
                    aria-label={m.audit_remove_filter({ filter: userFilterLabel })}
                    onclick={() => {
                      if (selectedUser?.id === listFilters.actor_id) clearUserFilter();
                      removeFilter("actor_id");
                    }}
                    class="rounded-full p-0.5 transition-all duration-150 hover:scale-110 hover:bg-green-100 dark:hover:bg-green-900"
                  >
                    <IconXMark class="h-3 w-3 text-green-700 dark:text-green-300" />
                  </button>
                </span>
              {/if}

              {#if listFilters.search}
                <span
                  transition:scale={{ duration: 150, start: 0.9 }}
                  class="inline-flex items-center gap-1.5 rounded-full bg-amber-50 px-3 py-1 text-xs shadow-sm dark:bg-amber-950"
                >
                  <span class="text-amber-800 dark:text-amber-300">
                    {m.audit_filtering_by_entity()}: "{listFilters.search}"
                  </span>
                  <button
                    aria-label={m.audit_remove_filter({ filter: listFilters.search })}
                    onclick={() => {
                      if (searchScope === "entity" && searchQuery === listFilters.search) {
                        editSearch("");
                      }
                      removeFilter("search");
                    }}
                    class="rounded-full p-0.5 transition-all duration-150 hover:scale-110 hover:bg-amber-100 dark:hover:bg-amber-900"
                  >
                    <IconXMark class="h-3 w-3 text-amber-700 dark:text-amber-300" />
                  </button>
                </span>
              {/if}

              <!-- Clear all (ghost button with icon) - accessible hover with 4.5:1+ contrast -->
              <button
                onclick={clearFilters}
                class="text-muted ml-2 inline-flex items-center gap-1.5 rounded-md px-2.5 py-1.5 text-xs font-medium transition-all
                duration-150 hover:bg-red-600 hover:text-white
                focus:outline-none focus-visible:ring-2
                focus-visible:ring-red-500 focus-visible:ring-offset-2 active:scale-95 dark:hover:bg-red-500
                dark:hover:text-white"
              >
                <Trash2 class="h-3.5 w-3.5" />
                {m.audit_clear_all()}
              </button>
            </div>
          {/if}

          <!-- Results Summary and Top Pagination -->
          <div class="bg-subtle mb-6 rounded-lg p-4">
            <div class="flex flex-col gap-4 sm:flex-row sm:items-center sm:justify-between">
              <div class="flex items-center gap-3">
                <p class="text-default text-sm font-medium">
                  {m.audit_showing_results({ shown: logs.length, total: totalCount })}
                </p>
                {#if totalPages > 1}
                  <span class="text-muted border-default border-l pl-3 text-sm">
                    {m.audit_page_info({ current: currentPage, total: totalPages })}
                  </span>
                {/if}
              </div>

              {#if totalPages > 1}
                <div class="flex items-center gap-3">
                  <Button
                    onclick={prevPage}
                    disabled={currentPage <= 1}
                    aria-disabled={isFiltering}
                    variant="outline"
                    class="min-w-[100px] aria-disabled:opacity-50"
                  >
                    {m.audit_previous()}
                  </Button>
                  <Button
                    onclick={nextPage}
                    disabled={currentPage >= totalPages}
                    aria-disabled={isFiltering}
                    variant="outline"
                    class="min-w-[100px] aria-disabled:opacity-50"
                  >
                    {m.audit_next()}
                  </Button>
                </div>
              {/if}
            </div>
          </div>

          <!-- Audit Logs Table -->
          <div class="border-default bg-primary rounded-lg border shadow-sm">
            <div class="overflow-x-auto">
              <table class="w-full">
                <thead class="border-accent-default/20 bg-subtle sticky top-0 border-b-2">
                  <tr>
                    <th class="w-8 px-4 py-3"></th>
                    <th
                      class="text-default w-[15%] px-4 py-3 text-left text-xs font-semibold tracking-wider uppercase"
                    >
                      {m.audit_timestamp()}
                    </th>
                    <th
                      class="text-default w-[15%] px-4 py-3 text-left text-xs font-semibold tracking-wider uppercase"
                    >
                      {m.audit_action()}
                    </th>
                    <th
                      class="text-default w-[45%] px-4 py-3 text-left text-xs font-semibold tracking-wider uppercase"
                    >
                      {m.audit_description()}
                    </th>
                    <th
                      class="text-default w-[18%] px-4 py-3 text-left text-xs font-semibold tracking-wider uppercase"
                    >
                      {m.audit_actor()}
                    </th>
                    <th
                      class="text-default w-[7%] px-4 py-3 text-center text-xs font-semibold tracking-wider uppercase"
                    >
                      {m.audit_status()}
                    </th>
                  </tr>
                </thead>
                <tbody class="divide-default bg-primary divide-y">
                  {#if logs.length === 0}
                    <tr>
                      <td colspan="6" class="px-4 py-16 text-center">
                        <div class="flex flex-col items-center gap-3">
                          <IconCalendar class="text-muted h-12 w-12 opacity-50" />
                          <div>
                            <p class="text-default text-sm font-medium">
                              {m.audit_no_logs_found()}
                            </p>
                            <p class="text-muted mt-1 text-xs">
                              {activeFilterCount > 0
                                ? m.audit_try_adjusting_filters()
                                : m.audit_logs_will_appear()}
                            </p>
                          </div>
                          {#if activeFilterCount > 0}
                            <Button onclick={clearFilters} variant="outline">
                              {m.audit_clear_filters()}
                            </Button>
                          {/if}
                        </div>
                      </td>
                    </tr>
                  {:else}
                    {#each logs as log, index (log.id || index)}
                      {@const isExpanded = expandedRows.has(log.id || index.toString())}
                      <!-- Main Row -->
                      <tr
                        class="hover:bg-hover-default/70 cursor-pointer transition-colors duration-150"
                        onclick={() => toggleRowExpansion(log.id || index.toString())}
                      >
                        <td class="px-4 py-3">
                          <div
                            class="hover:bg-hover-default rounded-md p-1 transition-colors duration-150"
                          >
                            <IconChevronDown
                              class={`text-muted h-5 w-5 transition-transform duration-200 ${isExpanded ? "rotate-180" : ""}`}
                            />
                          </div>
                        </td>
                        <td class="px-4 py-3">
                          <div class="flex flex-col">
                            <span
                              class="text-default text-sm font-medium"
                              title={formatFullTimestamp(log.timestamp)}
                            >
                              {formatTimestamp(log.timestamp)}
                            </span>
                            <span class="text-muted text-xs">
                              {new Date(log.timestamp).toLocaleTimeString(getLocale())}
                            </span>
                          </div>
                        </td>
                        <td class="px-4 py-3">
                          <span
                            class={`inline-flex rounded-md px-2.5 py-1 text-xs font-medium shadow-sm ${getActionBadgeClass(log.action)}`}
                          >
                            {getActionLabel(log.action as ActionType)}
                          </span>
                        </td>
                        <td class="px-4 py-3">
                          <p class="text-default line-clamp-2 text-sm" title={log.description}>
                            {log.description}
                          </p>
                        </td>
                        <td class="px-4 py-3">
                          <div class="flex flex-col">
                            <span class="text-default truncate text-sm">
                              {(log.metadata as Record<string, Record<string, string>>)?.actor
                                ?.name || "System"}
                            </span>
                            {#if (log.metadata as Record<string, Record<string, string>>)?.actor?.email}
                              <span class="text-muted truncate text-xs">
                                {(log.metadata as Record<string, Record<string, string>>).actor
                                  .email}
                              </span>
                            {/if}
                          </div>
                        </td>
                        <td class="px-4 py-3">
                          {#if log.outcome === "success"}
                            <span
                              class="inline-flex items-center gap-1 rounded-md border border-green-200 bg-green-50 px-2 py-1 text-xs font-medium text-green-900 transition-transform duration-150 hover:scale-105 dark:border-green-800 dark:bg-green-950 dark:text-green-300"
                            >
                              <CircleCheck class="h-3.5 w-3.5" />
                              {m.audit_success()}
                            </span>
                          {:else}
                            <span
                              class="inline-flex items-center gap-1 rounded-md border border-red-200 bg-red-50 px-2 py-1 text-xs font-medium text-red-900 transition-transform duration-150 hover:scale-105 dark:border-red-800 dark:bg-red-950 dark:text-red-300"
                            >
                              <CircleX class="h-3.5 w-3.5" />
                              {m.audit_failure()}
                            </span>
                          {/if}
                        </td>
                      </tr>

                      <!-- Expanded Metadata Row -->
                      {#if isExpanded}
                        <tr transition:slide={{ duration: 200 }}>
                          <td colspan="6" class="bg-subtle px-4 py-4">
                            <div class="mx-auto max-w-5xl space-y-3">
                              <h4
                                class="text-default text-xs font-semibold tracking-wider uppercase"
                              >
                                {m.audit_full_details()}
                              </h4>
                              <div class="grid grid-cols-1 gap-4 md:grid-cols-2">
                                <div class="border-default bg-primary rounded-lg border p-3">
                                  <p class="text-muted mb-1 text-xs font-medium">
                                    {m.audit_full_timestamp()}
                                  </p>
                                  <p class="text-default text-sm">
                                    {formatFullTimestamp(log.timestamp)}
                                  </p>
                                </div>
                                <div class="border-default bg-primary rounded-lg border p-3">
                                  <p class="text-muted mb-1 text-xs font-medium">
                                    {m.audit_outcome()}
                                  </p>
                                  <p class="text-default text-sm">
                                    {log.outcome === "success"
                                      ? m.audit_success()
                                      : m.audit_failure()}
                                  </p>
                                </div>
                                <div class="border-default bg-primary rounded-lg border p-3">
                                  <p class="text-muted mb-1 text-xs font-medium">
                                    {m.audit_ip_address()}
                                  </p>
                                  <p class="text-default font-mono text-sm">
                                    {log.ip_address ?? m.audit_not_recorded()}
                                  </p>
                                </div>
                                <div class="border-default bg-primary rounded-lg border p-3">
                                  <p class="text-muted mb-1 text-xs font-medium">
                                    {m.audit_request_id()}
                                  </p>
                                  <p
                                    class="text-default font-mono text-sm break-all"
                                    title={log.request_id ?? undefined}
                                  >
                                    {log.request_id ?? m.audit_not_recorded()}
                                  </p>
                                </div>
                                <div
                                  class="border-default bg-primary rounded-lg border p-3 md:col-span-2"
                                >
                                  <p class="text-muted mb-1 text-xs font-medium">
                                    {m.audit_user_agent()}
                                  </p>
                                  <p class="text-default text-sm break-all">
                                    {log.user_agent ?? m.audit_not_recorded()}
                                  </p>
                                </div>
                              </div>
                              {#if log.metadata && Object.keys(log.metadata).length > 0}
                                <div class="border-default bg-primary rounded-lg border p-3">
                                  <div class="mb-2 flex items-center justify-between">
                                    <p class="text-muted text-xs font-medium">
                                      {m.audit_metadata_json()}
                                    </p>
                                    <button
                                      onclick={() =>
                                        copyJsonToClipboard(
                                          log.metadata,
                                          log.id || index.toString()
                                        )}
                                      class="text-muted hover:bg-hover-default hover:text-default flex items-center gap-1.5 rounded px-2 py-1 text-xs font-medium transition-all duration-150 hover:scale-105 active:scale-95"
                                      aria-label={m.audit_copy_json()}
                                    >
                                      {#if clipboard.copied && copiedRowId === (log.id || index.toString())}
                                        <IconCheck
                                          class="h-3.5 w-3.5 text-green-600 dark:text-green-400"
                                        />
                                        <span class="text-green-600 dark:text-green-400"
                                          >{m.audit_json_copied()}</span
                                        >
                                      {:else}
                                        <IconCopy class="h-3.5 w-3.5" />
                                        {m.audit_copy_json()}
                                      {/if}
                                    </button>
                                  </div>
                                  <!-- eslint-disable svelte/no-at-html-tags -->
                                  <pre
                                    class="max-h-96 overflow-auto rounded border border-gray-200 bg-gray-50 p-3 font-mono text-xs break-words whitespace-pre-wrap text-gray-800 dark:border-gray-800 dark:bg-gray-950 dark:text-gray-200">{@html formatJsonWithSyntaxHighlighting(
                                      log.metadata
                                    )}</pre>
                                  <!-- eslint-enable svelte/no-at-html-tags -->
                                </div>
                              {/if}
                            </div>
                          </td>
                        </tr>
                      {/if}
                    {/each}
                  {/if}
                </tbody>
              </table>
            </div>
          </div>

          <!-- Bottom Pagination -->
          {#if totalPages > 1}
            <div class="bg-subtle mt-8 rounded-lg p-4">
              <div class="flex items-center justify-center gap-4">
                <Button
                  onclick={prevPage}
                  disabled={currentPage <= 1}
                  aria-disabled={isFiltering}
                  variant="outline"
                  class="min-w-[120px] aria-disabled:opacity-50 transition-transform duration-150 hover:scale-[1.02] active:scale-[0.98]"
                >
                  {m.audit_previous()}
                </Button>
                <span class="bg-primary border-default rounded-md border px-4 py-2 text-sm">
                  {m.audit_page()} <span class="text-default font-semibold">{currentPage}</span>
                  {m.audit_of()} <span class="text-default font-semibold">{totalPages}</span>
                </span>
                <Button
                  onclick={nextPage}
                  disabled={currentPage >= totalPages}
                  aria-disabled={isFiltering}
                  variant="outline"
                  class="min-w-[120px] aria-disabled:opacity-50 transition-transform duration-150 hover:scale-[1.02] active:scale-[0.98]"
                >
                  {m.audit_next()}
                </Button>
              </div>
            </div>
          {/if}
        </div>
        <!-- End of logs tab container -->
      {/if}
      <!-- End of justification check -->
    {:else if activeTab === "config"}
      <!-- Configuration Tab Content -->
      <div class="px-4 pb-8 sm:px-6 lg:px-8">
        <AuditConfigTab />
      </div>
    {/if}
  </Page.Main>
</Page.Root>
