import type { components } from "@eneo/eneo-js";

// Disable SSR to ensure authentication cookies work reliably during browser refreshes
// This forces the load function to run in the browser where credentials: 'include' is effective
export const ssr = false;

type ActionType = components["schemas"]["ActionType"];

export const load = async (event) => {
  const { eneo } = await event.parent();

  const params = event.url.searchParams;
  const page = parseInt(params.get("page") || "1");
  const page_size = parseInt(params.get("page_size") || "100");
  // Older addresses name a single `action`.
  const action = params.get("action");
  const actions = (params.get("actions") || (action !== "all" ? action : null))
    ?.split(",")
    .map((name) => name.trim())
    .filter(Boolean) as ActionType[] | undefined;
  // The page exports with these as well, so the file holds what the list shows.
  const filters = {
    from_date: params.get("from_date") || undefined,
    to_date: params.get("to_date") || undefined,
    actions: actions?.length ? actions : undefined,
    actor_id: params.get("actor_id") || undefined,
    search: params.get("search") || undefined
  };

  try {
    // Fetch audit logs and retention policy in parallel
    // Session cookie (if present) is automatically sent with request
    const [response, retentionPolicy] = await Promise.all([
      eneo.audit.list({ page, page_size, ...filters }),
      eneo.audit.getRetentionPolicy()
    ]);

    return {
      filters,
      logs: response.logs || [],
      total_count: response.total_count || 0,
      page: response.page || 1,
      page_size: response.page_size || 100,
      total_pages: response.total_pages || 0,
      hasSession: true, // Successfully loaded logs = valid session
      error: null,
      retentionPolicy
    };
  } catch (error: unknown) {
    // Check if error is 401 (no session/justification required)
    // Updated from 403 to match backend error codes
    const needsJustification = (error as { status?: number })?.status === 401;

    // Only log actual errors, not expected auth challenges
    if (!needsJustification) {
      console.error("Failed to load audit logs:", error);
    }

    // Fetch retention policy separately (doesn't require session)
    let retentionPolicy = null;
    try {
      retentionPolicy = await eneo.audit.getRetentionPolicy();
    } catch (err) {
      console.error("Failed to fetch retention policy:", err);
    }

    return {
      filters,
      logs: [],
      total_count: 0,
      page: 1,
      page_size: 100,
      total_pages: 0,
      hasSession: false, // No valid session
      error: needsJustification ? null : "Failed to load audit logs. Please try again.",
      retentionPolicy
    };
  }
};
