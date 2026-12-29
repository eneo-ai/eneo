<script lang="ts">
  import { Button } from "$lib/components/ui/button/index.js";
  import { fade, fly } from "svelte/transition";
  import { quadInOut } from "svelte/easing";
  import { m } from "$lib/paraglide/messages";
  import { localizeHref } from "$lib/paraglide/runtime";
  import { IconLoadingSpinner } from "@eneo/icons/loading-spinner";
  import LoadError from "$lib/components/LoadError.svelte";
  import { createAppRunList } from "$lib/features/apps/createAppRunList.svelte";
  import RecordingMark from "$lib/features/apps/components/RecordingMark.svelte";
  import DashboardAppRunView from "./DashboardAppRunView.svelte";
  import DashboardAppResultsTable from "./DashboardAppResultsTable.svelte";

  const { data } = $props();

  const results = createAppRunList(() => data.app);
  let activeTab = $state<"run" | "results">("run");
  let isRecording = $state(false);
</script>

<svelte:head>
  <title>Eneo.ai – {m.dashboard()} – {data.app.name}</title>
</svelte:head>

<div class="outer bg-primary flex w-full flex-col">
  <div
    class="bg-primary sticky top-0 z-10 flex items-center justify-between px-3.5 py-3 backdrop-blur-md"
    in:fade={{ duration: 50 }}
  >
    <!-- eslint-disable svelte/no-navigation-without-resolve -- localizeHref handles routing -->
    <a
      href={localizeHref("/dashboard")}
      class="flex max-w-[calc(100%_-_7rem)] flex-grow items-center rounded-lg"
    >
      <!-- eslint-enable svelte/no-navigation-without-resolve -->
      <span
        class="border-default hover:bg-hover-dimmer flex h-8 w-8 items-center justify-center rounded-lg border"
        >←</span
      >
      <h1
        in:fly|global={{
          x: -5,
          duration: 300,
          easing: quadInOut,
          opacity: 0.3
        }}
        class="truncate px-3 py-1 text-xl font-extrabold"
      >
        {data.app.name}
      </h1>
    </a>
    <Button
      onclick={() => {
        activeTab = "run";
      }}
      class="px-5">{m.new_run()}</Button
    >
  </div>

  <div class="border-default flex border-b px-3.5">
    <button
      class="border-b-2 px-4 py-2 text-sm font-medium transition-colors"
      class:border-[var(--color-ui-blue-600)]={activeTab === "run"}
      class:text-primary={activeTab === "run"}
      class:border-transparent={activeTab !== "run"}
      class:text-secondary={activeTab !== "run"}
      onclick={() => (activeTab = "run")}
    >
      {m.run()}
      {#if isRecording}<RecordingMark />{/if}
    </button>
    <button
      class="border-b-2 px-4 py-2 text-sm font-medium transition-colors"
      class:border-[var(--color-ui-blue-600)]={activeTab === "results"}
      class:text-primary={activeTab === "results"}
      class:border-transparent={activeTab !== "results"}
      class:text-secondary={activeTab !== "results"}
      onclick={() => (activeTab = "results")}
    >
      {m.results()}
    </button>
  </div>

  <div class="flex-grow overflow-y-auto">
    <div class="h-full" hidden={activeTab !== "run"}>
      {#key data.app.id}
        <DashboardAppRunView
          runActive={activeTab === "run"}
          onRecordingStateChange={(active) => (isRecording = active)}
        />
      {/key}
    </div>
    {#if activeTab === "results"}
      <div class="p-4" role="region" aria-label={m.results()} tabindex="-1">
        {#if results.failed}
          <LoadError
            message={m.app_results_load_failed()}
            loading={results.reading}
            onretry={results.retry}
          />
        {/if}
        {#if results.runs && (results.runs.length > 0 || !results.failed)}
          <DashboardAppResultsTable results={results.runs} app={data.app} />
        {:else if !results.failed}
          <div class="flex justify-center py-8">
            <IconLoadingSpinner class="animate-spin" />
          </div>
        {/if}
      </div>
    {/if}
  </div>
</div>

<style>
  @media (display-mode: standalone) {
    .outer {
      background-color: var(--background-primary);
      overflow-y: auto;
      margin: 0 0.5rem;
      border-radius: 1rem;
      box-shadow: 0 4px 10px 0px rgba(0, 0, 0, 0.1);
      max-height: 100%;
    }
  }

  @container (min-width: 1000px) {
    .outer {
      margin: 1.5rem;
      border-radius: 1rem;
      box-shadow: 0 4px 10px 0px rgba(0, 0, 0, 0.1);
      max-width: 1400px;
      overflow: hidden;
    }
  }
</style>
