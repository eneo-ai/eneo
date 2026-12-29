<script lang="ts">
  import { Button } from "$lib/components/ui/button/index.js";
  import { Page } from "$lib/components/layout";
  import { selectPageTab } from "$lib/components/layout/Page/ctx";
  import { getSpacesManager } from "$lib/features/spaces/SpacesManager";
  import LoadError from "$lib/components/LoadError.svelte";
  import AppResultsTable from "./results/AppResultsTable.svelte";
  import AppRunView from "./run/AppRunView.svelte";
  import AppSwitcher from "$lib/features/apps/components/AppSwitcher.svelte";
  import RecordingMark from "$lib/features/apps/components/RecordingMark.svelte";
  import { createAppRunList } from "$lib/features/apps/createAppRunList.svelte";
  import { writable } from "svelte/store";
  import { IconLoadingSpinner } from "@eneo/icons/loading-spinner";
  import { m } from "$lib/paraglide/messages";
  import { localizeHref } from "$lib/paraglide/runtime";

  const { data } = $props();

  const {
    state: { currentSpace }
  } = getSpacesManager();

  const tabs = writable("");
  const results = createAppRunList(() => data.app);
  let isRecording = $state(false);
</script>

<svelte:head>
  <title
    >Eneo.ai – {data.currentSpace.personal ? m.personal() : data.currentSpace.name} – {data.app
      .name}</title
  >
</svelte:head>

<Page.Root tabController={tabs}>
  <Page.Header>
    <Page.Title truncate={true} parent={{ href: `/spaces/${$currentSpace.routeId}/apps` }}>
      <AppSwitcher currentApp={data.app}></AppSwitcher>
    </Page.Title>
    <Page.Tabbar>
      <Page.TabTrigger tab="run">
        {m.run()}
        {#if isRecording}<RecordingMark />{/if}
      </Page.TabTrigger>
      <Page.TabTrigger tab="results">{m.results()}</Page.TabTrigger>
    </Page.Tabbar>

    <Page.Flex>
      {#if data.app.permissions?.includes("edit")}
        <Button
          variant="ghost"
          href={localizeHref(`/spaces/${$currentSpace.routeId}/apps/${data.app.id}/edit`)}
          >{m.edit()}</Button
        >
      {/if}
      <Button onclick={() => selectPageTab(tabs, "run")}>{m.new_run()}</Button>
    </Page.Flex>
  </Page.Header>

  <Page.Main>
    <Page.Tab id="run">
      {#key data.app.id}
        <AppRunView
          runActive={$tabs === "run"}
          onRecordingStateChange={(active) => (isRecording = active)}
        />
      {/key}
    </Page.Tab>
    <Page.Tab id="results">
      <div data-focus-region>
        <!-- Not in the table, which goes with the last result when the others could not be read. -->
        <h2 tabindex="-1" data-content-heading class="sr-only">{m.results()}</h2>
        {#if results.failed}
          <div class="p-4">
            <LoadError
              message={m.app_results_load_failed()}
              loading={results.reading}
              onretry={results.retry}
            />
          </div>
        {/if}
        {#if results.runs && (results.runs.length > 0 || !results.failed)}
          <AppResultsTable results={results.runs} app={data.app} onResultDeleted={results.remove}
          ></AppResultsTable>
        {:else if !results.failed}
          <div class="absolute inset-0 flex items-center justify-center">
            <IconLoadingSpinner class="animate-spin"></IconLoadingSpinner>
          </div>
        {/if}
      </div>
    </Page.Tab>
  </Page.Main>
</Page.Root>
