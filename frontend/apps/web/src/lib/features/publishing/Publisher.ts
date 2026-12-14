import type { components } from "@eneo/eneo-js";

export type PublishableResource = { id: string; name: string; published?: boolean };

export type PublishableResourceEndpoints = {
  getWidgetStatus?: (resource: {
    id: string;
  }) => Promise<
    Pick<
      components["schemas"]["AssistantWidgetStatus"],
      "serves_active_widget" | "widget_exposure"
    > & { exposed_on_publication?: boolean }
  >;
  publish: (resource: { id: string }) => Promise<PublishableResource>;
  unpublish: (resource: { id: string }) => Promise<PublishableResource>;
};
