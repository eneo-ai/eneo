/** @typedef {import('../client/client').EneoError} EneoError */
/** @typedef {import('../types/resources').Widget} Widget */
/** @typedef {import('../types/resources').WidgetPolicy} WidgetPolicy */
/** @typedef {import('../types/resources').WidgetUsage} WidgetUsage */
/** @typedef {import('../types/resources').WidgetPreviewToken} WidgetPreviewToken */
/** @typedef {import('../types/resources').WidgetTemplate} WidgetTemplate */
/** @typedef {import('../types/resources').WidgetOverview} WidgetOverview */

/**
 * Admin side of embeddable widgets: the objects editors configure in a space
 * and the tenant policy admins set. The visitor-facing surface lives in
 * `createWidgetClient` (widget.js).
 *
 * @param {import('../client/client').Client} client Provide a client with which to call the endpoints
 */
export function initWidgets(client) {
  return {
    /**
     * List the widgets configured in a space.
     * @param {{spaceId: string}} params
     * @returns {Promise<Widget[]>}
     * @throws {EneoError}
     */
    list: async ({ spaceId }) => {
      const res = await client.fetch("/api/v1/spaces/{space_id}/widgets/", {
        method: "get",
        params: { path: { space_id: spaceId } }
      });
      return res.items;
    },

    /**
     * Create a draft widget for an assistant in the space.
     * @param {{spaceId: string} & import('../types/fetch').JSONRequestBody<"post", "/api/v1/spaces/{space_id}/widgets/">} params
     * @returns {Promise<Widget>}
     * @throws {EneoError}
     */
    create: async ({ spaceId, ...body }) => {
      const res = await client.fetch("/api/v1/spaces/{space_id}/widgets/", {
        method: "post",
        params: { path: { space_id: spaceId } },
        requestBody: { "application/json": body }
      });
      return res;
    },

    /**
     * @param {{id: string}} widget
     * @returns {Promise<Widget>}
     * @throws {EneoError}
     */
    get: async ({ id }) => {
      const res = await client.fetch("/api/v1/widgets/{id}/", {
        method: "get",
        params: { path: { id } }
      });
      return res;
    },

    /**
     * Partial update; visitor-facing changes bump the token generation.
     * @param {Object} params
     * @param {{id: string}} params.widget
     * @param {import('../types/fetch').JSONRequestBody<"patch", "/api/v1/widgets/{id}/">} params.update
     * @returns {Promise<Widget>}
     * @throws {EneoError}
     */
    update: async ({ widget, update }) => {
      const res = await client.fetch("/api/v1/widgets/{id}/", {
        method: "patch",
        params: { path: { id: widget.id } },
        requestBody: { "application/json": update }
      });
      return res;
    },

    /**
     * Publish the reviewed revision. Organisation policy can reserve publication for admins.
     * @param {{id: string, revision: number, access_fingerprint: string}} widget
     * @returns {Promise<Widget>}
     * @throws {EneoError}
     */
    activate: async ({ id, revision, access_fingerprint }) => {
      const res = await client.fetch("/api/v1/widgets/{id}/activate/", {
        method: "post",
        requestBody: { "application/json": { revision, access_fingerprint } },
        params: { path: { id } }
      });
      return res;
    },

    /**
     * Pause immediately or, as an admin, lock an existing pause.
     * Only admins can lift an admin pause.
     * @param {{id: string}} widget
     * @returns {Promise<Widget>}
     * @throws {EneoError}
     */
    pause: async ({ id }) => {
      const res = await client.fetch("/api/v1/widgets/{id}/pause/", {
        method: "post",
        params: { path: { id } }
      });
      return res;
    },

    /**
     * @param {{id: string}} widget
     * @returns {Promise<Widget>}
     * @throws {EneoError}
     */
    archive: async ({ id }) => {
      const res = await client.fetch("/api/v1/widgets/{id}/archive/", {
        method: "post",
        params: { path: { id } }
      });
      return res;
    },

    /**
     * Daily usage series and today's budget consumption.
     * @param {{id: string; days?: number}} params
     * @returns {Promise<WidgetUsage>}
     * @throws {EneoError}
     */
    usage: async ({ id, days }) => {
      const res = await client.fetch("/api/v1/widgets/{id}/usage/", {
        method: "get",
        params: { path: { id }, query: days !== undefined ? { days } : undefined }
      });
      return res;
    },

    /**
     * Preview token for a draft or active widget. Both kinds of pause block preview.
     * @param {{id: string}} widget
     * @returns {Promise<WidgetPreviewToken>}
     * @throws {EneoError}
     */
    previewToken: async ({ id }) => {
      const res = await client.fetch("/api/v1/widgets/{id}/preview-token/", {
        method: "post",
        params: { path: { id } }
      });
      return res;
    },

    /**
     * Make the widget follow a template: its texts, appearance and language are
     * copied now and the template's locked groups stay in step afterwards.
     * @param {{widget: {id: string}; templateId: string; revision: number}} params
     * @returns {Promise<Widget>}
     * @throws {EneoError}
     */
    linkTemplate: async ({ widget, templateId, revision }) => {
      const res = await client.fetch("/api/v1/widgets/{id}/link-template/", {
        method: "post",
        params: { path: { id: widget.id } },
        requestBody: { "application/json": { template_id: templateId, revision } }
      });
      return res;
    },

    /**
     * Stop following the template; the widget keeps its current values.
     * @param {{widget: {id: string}; revision: number}} params
     * @returns {Promise<Widget>}
     * @throws {EneoError}
     */
    detachTemplate: async ({ widget, revision }) => {
      const res = await client.fetch("/api/v1/widgets/{id}/detach-template/", {
        method: "post",
        params: { path: { id: widget.id } },
        requestBody: { "application/json": { revision } }
      });
      return res;
    },

    /**
     * Every widget in the organisation with its recent usage (admins only).
     * @returns {Promise<WidgetOverview>}
     * @throws {EneoError}
     */
    overview: async () => {
      const res = await client.fetch("/api/v1/admin/widgets/", { method: "get" });
      return res;
    },

    templates: {
      /**
       * Templates of the organisation, default first (widgets permission).
       * @returns {Promise<WidgetTemplate[]>}
       * @throws {EneoError}
       */
      list: async () => {
        const res = await client.fetch("/api/v1/widget-templates/", { method: "get" });
        return res.items;
      },

      /**
       * @param {import('../types/fetch').JSONRequestBody<"post", "/api/v1/admin/widget-templates/">} template
       * @returns {Promise<WidgetTemplate>}
       * @throws {EneoError}
       */
      create: async (template) => {
        const res = await client.fetch("/api/v1/admin/widget-templates/", {
          method: "post",
          requestBody: { "application/json": template }
        });
        return res;
      },

      /**
       * @param {{id: string}} template
       * @returns {Promise<WidgetTemplate>}
       * @throws {EneoError}
       */
      get: async ({ id }) => {
        const res = await client.fetch("/api/v1/admin/widget-templates/{id}/", {
          method: "get",
          params: { path: { id } }
        });
        return res;
      },

      /**
       * @param {Object} params
       * @param {{id: string}} params.template
       * @param {import('../types/fetch').JSONRequestBody<"patch", "/api/v1/admin/widget-templates/{id}/">} params.update
       * @returns {Promise<WidgetTemplate>}
       * @throws {EneoError}
       */
      update: async ({ template, update }) => {
        const res = await client.fetch("/api/v1/admin/widget-templates/{id}/", {
          method: "patch",
          params: { path: { id: template.id } },
          requestBody: { "application/json": update }
        });
        return res;
      },

      /**
       * Publish the draft: it becomes the release widgets link to, and the
       * locked parts are written onto every widget that follows the template.
       * @param {Pick<WidgetTemplate, "id" | "publication_fingerprint">} template
       * @returns {Promise<WidgetTemplate>}
       * @throws {EneoError}
       */
      publish: async ({ id, publication_fingerprint }) => {
        const res = await client.fetch("/api/v1/admin/widget-templates/{id}/publish/", {
          method: "post",
          params: { path: { id } },
          requestBody: { "application/json": { publication_fingerprint } }
        });
        return res;
      },

      /**
       * @param {{id: string}} template
       * @returns status 204 on success; should throw on error
       * @throws {EneoError}
       */
      delete: async ({ id }) => {
        const res = await client.fetch("/api/v1/admin/widget-templates/{id}/", {
          method: "delete",
          params: { path: { id } }
        });
        return res;
      }
    },

    policy: {
      /**
       * Organisation policy, readable by widget editors and administrators.
       * @returns {Promise<WidgetPolicy>}
       * @throws {EneoError}
       */
      get: async () => {
        const res = await client.fetch("/api/v1/admin/widget-policy/", { method: "get" });
        return res;
      },

      /**
       * @param {import('../types/fetch').JSONRequestBody<"patch", "/api/v1/admin/widget-policy/">} update
       * @returns {Promise<WidgetPolicy>}
       * @throws {EneoError}
       */
      update: async (update) => {
        const res = await client.fetch("/api/v1/admin/widget-policy/", {
          method: "patch",
          requestBody: { "application/json": update }
        });
        return res;
      }
    }
  };
}
