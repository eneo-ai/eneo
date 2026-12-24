<script lang="ts">
  import { formatDateTime } from "$lib/core/formatting/dateTime";
  import * as Table from "$lib/components/resource-table/index.js";
  import HistoryActions from "./HistoryActions.svelte";

  import type { Conversation } from "@eneo/eneo-js";
  import { getChatService } from "../../ChatService.svelte";
  import { toStore } from "svelte/store";
  import { m } from "$lib/paraglide/messages";

  type Props = {
    onConversationLoaded?: ((session: Conversation) => void) | undefined;
  };

  let { onConversationLoaded }: Props = $props();

  const chat = getChatService();
  const table = Table.createWithStore(
    toStore(() => chat.loadedConversations),
    undefined,
    { getRowId: ({ id }) => id }
  );

  const viewModel = table.createViewModel([
    table.columnPrimary({
      header: m.name(),
      value: (item) => item.name ?? "",
      cell: (item) => {
        return Table.renderComponent(Table.ButtonCell, {
          label: item.value.name || m.chat_history_untitled(),
          onclick() {
            chat.whenLeavable(async () => {
              const loaded = await chat.loadConversation(item.value);
              if (loaded && onConversationLoaded) {
                onConversationLoaded(loaded);
              }
            });
          }
        });
      },
      sortable: false
    }),
    table.column({
      header: m.created(),
      accessor: "created_at",
      cell: (item) => {
        return Table.renderComponent(Table.FormattedCell, {
          value: formatDateTime(item.value),
          monospaced: true
        });
      }
    }),
    table.columnActions({
      cell: (item) => {
        return Table.renderComponent(HistoryActions, { conversation: item.value });
      }
    })
  ]);
</script>

<div data-focus-region>
  <h2 tabindex="-1" data-content-heading class="sr-only">{m.history()}</h2>
  <Table.Root
    {viewModel}
    resourceName={m.resource_sessions()}
    emptyMessage={m.no_previous_sessions_found()}
  ></Table.Root>
</div>
