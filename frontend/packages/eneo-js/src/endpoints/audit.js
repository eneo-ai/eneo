/** @typedef {import('../client/client').EneoError} EneoError */

/**
 * @param {import('../client/client').Client} client Provide a client with which to call the endpoints
 */
export function initAudit(client) {
  return {
    /**
     * Create audit access session with justification.
     * Sets HTTP-only cookie with session ID. Session expires after 1 hour.
     * Required before viewing audit logs.
     * @param {{category: string, description: string}} justification - Access justification (description: 10-500 chars)
     * @returns {Promise<any>}
     * @throws {EneoError}
     * */
    createAccessSession: async (justification) => {
      const res = await client.fetch("/api/v1/audit/access-session", {
        method: "post",
        requestBody: {
          "application/json": {
            category: justification.category,
            description: justification.description
          }
        }
      });
      return res;
    },

    /**
     * List audit logs with optional filtering and pagination.
     * Requires active audit access session (created via createAccessSession).
     * @param {{actor_id?: string, action?: import('../types/schema').components["schemas"]["ActionType"], actions?: string[], from_date?: string, to_date?: string, search?: string, page?: number, page_size?: number}} [options]
     * @returns {Promise<import('../types/schema').components["schemas"]["AuditLogListResponse"]>}
     * @throws {EneoError}
     * */
    list: async (options) => {
      // Convert actions array to comma-separated string for query param
      /** @type {any} */
      const queryParams = { ...options };
      if (queryParams.actions && Array.isArray(queryParams.actions)) {
        queryParams.actions = queryParams.actions.join(",");
      }

      const res = await client.fetch("/api/v1/audit/logs", {
        method: "get",
        params: {
          query: queryParams
        }
      });
      return res;
    },

    /**
     * Get audit logs for a specific user (GDPR export).
     * @param {{user_id: string, from_date?: string, to_date?: string, page?: number, page_size?: number}} options
     * @returns {Promise<import('../types/schema').components["schemas"]["AuditLogListResponse"]>}
     * @throws {EneoError}
     * */
    userLogs: async (options) => {
      const { user_id, ...query } = options;
      const res = await client.fetch("/api/v1/audit/logs/user/{user_id}", {
        method: "get",
        params: {
          path: { user_id },
          query
        }
      });
      return res;
    },

    /**
     * Export audit logs to CSV format.
     * @param {{user_id?: string, actor_id?: string, action?: import('../types/schema').components["schemas"]["ActionType"], from_date?: string, to_date?: string}} [options]
     * @returns {Promise<any>} CSV content
     * @throws {EneoError}
     * */
    export: async (options) => {
      const res = await client.fetch("/api/v1/audit/logs/export", {
        method: "get",
        params: {
          query: options
        }
      });
      return res;
    },

    /**
     * Start a background export of audit logs. Requires an active audit access
     * session (created via createAccessSession).
     * @param {import('../types/schema').components["schemas"]["ExportJobRequest"]} request
     * @returns {Promise<import('../types/schema').components["schemas"]["ExportJobResponse"]>}
     * @throws {EneoError}
     * */
    requestExport: async (request) => {
      const res = await client.fetch("/api/v1/audit/logs/export/async", {
        method: "post",
        requestBody: { "application/json": request }
      });
      return res;
    },

    /**
     * Get the progress of a background export. Once it has completed, the answer
     * carries a short-lived `signed_download_url` for the file. Requires an active
     * audit access session.
     * @param {{job_id: string}} options
     * @returns {Promise<import('../types/schema').components["schemas"]["ExportJobStatusResponse"]>}
     * @throws {EneoError}
     * */
    exportStatus: async ({ job_id }) => {
      const res = await client.fetch("/api/v1/audit/logs/export/{job_id}/status", {
        method: "get",
        params: { path: { job_id } }
      });
      return res;
    },

    /**
     * Cancel a background export that has not finished. Requires an active audit
     * access session.
     * @param {{job_id: string}} options
     * @returns {Promise<any>}
     * @throws {EneoError}
     * */
    cancelExport: async ({ job_id }) => {
      const res = await client.fetch("/api/v1/audit/logs/export/{job_id}/cancel", {
        method: "post",
        params: { path: { job_id } }
      });
      return res;
    },

    /**
     * Get retention policy for the current tenant.
     * @returns {Promise<{retention_days: number}>}
     * @throws {EneoError}
     * */
    getRetentionPolicy: async () => {
      const res = await client.fetch("/api/v1/audit/retention-policy", {
        method: "get"
      });
      return res;
    },

    /**
     * Update audit log retention policy for the current tenant. Requires admin privileges.
     * Note: Conversation retention is configured at Assistant/App/Space level, not here.
     * @param {{retention_days: number}} policy - Audit log retention in days (1-2555)
     * @returns {Promise<{retention_days: number}>}
     * @throws {EneoError}
     * */
    updateRetentionPolicy: async (policy) => {
      const res = await client.fetch("/api/v1/audit/retention-policy", {
        method: "put",
        requestBody: {
          "application/json": {
            retention_days: policy.retention_days
            // Conversation retention fields removed - only settable at Assistant/App/Space level
          }
        }
      });
      return res;
    },

    /**
     * Get audit category configuration for the current tenant. Requires admin privileges.
     * Returns all 7 audit categories with their enabled status, action counts, and example actions.
     * Display text is translated client-side by category key (no Swedish metadata in the payload).
     * @returns {Promise<import('../types/schema').components["schemas"]["AuditConfigResponse"]>}
     * @throws {EneoError}
     * */
    getConfig: async () => {
      const res = await client.fetch("/api/v1/audit/config", {
        method: "get"
      });
      return res;
    },

    /**
     * Update audit category configuration for the current tenant. Requires admin privileges.
     * Changes take effect immediately for new audit events. Historical logs are unaffected.
     * @param {{updates: Array<{category: string, enabled: boolean}>}} config - Category updates
     * @returns {Promise<import('../types/schema').components["schemas"]["AuditConfigResponse"]>}
     * @throws {EneoError}
     * */
    updateConfig: async (config) => {
      const res = await client.fetch("/api/v1/audit/config", {
        method: "patch",
        requestBody: {
          "application/json": config
        }
      });
      return res;
    },

    /**
     * Get per-action audit configuration for all action types. Requires admin privileges.
     * Returns actions grouped by category. Display text is translated client-side by
     * action key (no Swedish metadata in the payload).
     * @returns {Promise<import('../types/schema').components["schemas"]["ActionConfigResponse"]>}
     * @throws {EneoError}
     * */
    getActionConfig: async () => {
      const res = await client.fetch("/api/v1/audit/config/actions", {
        method: "get"
      });
      return res;
    },

    /**
     * Update action-level audit configuration. Requires admin privileges.
     * Changes are stored in the action_overrides JSONB column.
     * @param {{updates: Array<{action: string, enabled: boolean}>}} config - Action updates
     * @returns {Promise<import('../types/schema').components["schemas"]["ActionConfigResponse"]>}
     * @throws {EneoError}
     * */
    updateActionConfig: async (config) => {
      const res = await client.fetch("/api/v1/audit/config/actions", {
        method: "patch",
        requestBody: {
          "application/json": config
        }
      });
      return res;
    }
  };
}
