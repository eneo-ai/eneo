import { createFileRoute } from "@tanstack/react-router";
import { OperationalMessagesPage } from "@/features/admin/operational-messages/operational-messages-page";
import { operationalMessagesQueryOptions } from "@/features/operational-messages/operational-messages";
import { browserApi } from "@/lib/api/browser";
import { readFresh } from "@/lib/api/query";
import { routeTitle } from "@/lib/route-head";

export const Route = createFileRoute("/_app/admin/operational-messages")({
  loader: ({ context: { queryClient } }) =>
    readFresh(queryClient, operationalMessagesQueryOptions(browserApi)),
  head: routeTitle("operational_messages"),
  component: OperationalMessagesPage
});
