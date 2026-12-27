import { createFileRoute } from "@tanstack/react-router";
import { UsagePage } from "@/features/admin/usage/usage-page";
import {
  defaultUsageRange,
  storageSpacesQueryOptions,
  tokenUsageQueryOptions
} from "@/features/admin/usage/usage";
import { readStatisticsToday } from "@/features/insights/statistics-day";
import { storageQueryOptions } from "@/features/storage/storage";
import { browserApi } from "@/lib/api/browser";
import { warmQuery } from "@/lib/api/query";
import { routeTitle } from "@/lib/route-head";

export const Route = createFileRoute("/_app/admin/usage/")({
  loader: ({ context: { queryClient } }) => {
    // Settings that cannot be read are the app layout's to report.
    void readStatisticsToday(queryClient).then(
      (today) =>
        warmQuery(queryClient, tokenUsageQueryOptions(browserApi, defaultUsageRange(today))),
      () => {}
    );
    warmQuery(queryClient, storageQueryOptions(browserApi));
    warmQuery(queryClient, storageSpacesQueryOptions(browserApi));
  },
  head: routeTitle("usage"),
  component: UsagePage
});
