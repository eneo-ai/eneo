<script lang="ts">
  import { formatDateTime } from "$lib/core/formatting/dateTime";
  import * as Table from "$lib/components/resource-table/index.js";
  import type { App, AppRunSparse } from "@eneo/eneo-js";
  import { getResultTitle } from "$lib/features/apps/getResultTitle";
  import { m } from "$lib/paraglide/messages";
  import ResultPrimaryCell from "./ResultPrimaryCell.svelte";
  import AppResultStatus from "$lib/features/apps/components/AppResultStatus.svelte";
  import ResultAction from "./ResultAction.svelte";

  export let results: AppRunSparse[];
  export let app: App;
  export let onResultDeleted: (result: { id: string }) => void;

  // New runs come first, also while a run further down is being deleted.
  const table = Table.createWithResource(results, undefined, { getRowId: ({ id }) => id });

  const viewModel = table.createViewModel([
    table.columnPrimary({
      header: m.name(),
      value: (item) => getResultTitle(item),
      cell: (item) => {
        return Table.renderComponent(ResultPrimaryCell, {
          run: item.value,
          app
        });
      }
    }),
    table.column({
      header: m.status(),
      accessor: (item) => item,
      cell: (item) => {
        return Table.renderComponent(AppResultStatus, {
          run: item.value
        });
      }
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
        return Table.renderComponent(ResultAction, {
          result: item.value,
          onResultDeleted
        });
      }
    })
  ]);

  $: table.update(results);
</script>

<div class="overflow-x-auto" data-focus-region>
  <h2 tabindex="-1" data-content-heading class="sr-only">{m.results()}</h2>
  <Table.Root {viewModel} resourceName="result" emptyMessage={m.no_previous_results_found()}
  ></Table.Root>
</div>
