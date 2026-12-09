export type PublishableResource = { id: string; name: string; published?: boolean };

export type PublishableResourceEndpoints = {
  getWidgetStatus?: (resource: {
    id: string;
  }) => Promise<{ serves_active_widget: boolean; exposed_on_publication?: boolean }>;
  publish: (resource: { id: string }) => Promise<PublishableResource>;
  unpublish: (resource: { id: string }) => Promise<PublishableResource>;
};
