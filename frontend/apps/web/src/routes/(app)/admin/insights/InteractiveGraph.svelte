<!--
    Copyright (c) 2024 Sundsvalls Kommun
-->

<script lang="ts">
  import { IconSpeechBubble } from "@eneo/icons/speech-bubble";
  import { IconQuestionMark } from "@eneo/icons/question-mark";
  import * as Chart from "$lib/components/chart/index.js";
  import Info from "@lucide/svelte/icons/info";
  import ChartColumn from "@lucide/svelte/icons/chart-column";
  import type { AnalyticsAggregatedData } from "@eneo/eneo-js";
  import type { Period } from "$lib/core/helpers/period";
  import { getConfig, prepareData } from "./prepareData";
  import { m } from "$lib/paraglide/messages";

  // Svelte 5 runes: use $props() instead of export let
  let {
    data,
    period,
    timeZone,
    partialDataInfo = null
  }: {
    data: AnalyticsAggregatedData;
    period: Period;
    timeZone: string;
    partialDataInfo: { actualStart: string; requestedDays: number; actualDays: number } | null;
  } = $props();

  // Detect empty state - no activity in selected period
  let hasNoActivity = $derived(data.sessions.length === 0 && data.questions.length === 0);

  // Memoize prepareData - only recomputes when data or period changes
  let datasets = $derived.by(() => prepareData(data, period, timeZone));

  // Track which dataset view is selected: "byDate" | "byWeekday" | "byHour"
  let datasetKey = $state<"byDate" | "byWeekday" | "byHour">("byDate");
  let filter = $state<"sessions" | "questions">("sessions");

  // Derive the current dataset from the key
  let dataset = $derived(datasets[datasetKey]);

  // Memoize config - only recomputes when dataset or filter changes
  let config = $derived.by(() => getConfig(dataset, filter));

  // Detect if panning is enabled (date view with >45 data points)
  let hasPanning = $derived.by(() => {
    if (datasetKey !== "byDate") return false;
    const sessionCount = data.sessions?.length || 0;
    const questionCount = data.questions?.length || 0;
    // Rough estimate - actual count is computed in getConfig
    return Math.max(sessionCount, questionCount) > 45;
  });
</script>

<div class="flex w-[calc(100%_-_256px)] flex-col">
  <!-- Toggle Toolbar -->
  <div class="border-default flex items-center justify-between gap-4 border-b px-5 py-3.5">
    <!-- Metric Toggles (Left) - With underline indicator -->
    <div class="flex items-center gap-1">
      <button
        class="group relative flex items-center gap-2 px-3 py-2 text-sm font-medium whitespace-nowrap transition-colors duration-200
               {filter === 'sessions'
          ? 'text-[var(--accent-stronger)]'
          : 'text-secondary hover:text-primary'}"
        onclick={() => {
          filter = "sessions";
        }}
      >
        <IconSpeechBubble
          class="h-4 w-4 transition-opacity duration-200
                           {filter === 'sessions'
            ? 'opacity-100'
            : 'opacity-60 group-hover:opacity-100'}"
        />
        <span>{m.new_conversations()}</span>
        <span
          class="absolute right-0 bottom-0 left-0 h-0.5 origin-left bg-[var(--accent-default)] transition-transform duration-200
                     {filter === 'sessions' ? 'scale-x-100' : 'scale-x-0'}"
        ></span>
      </button>
      <button
        class="group relative flex items-center gap-2 px-3 py-2 text-sm font-medium whitespace-nowrap transition-colors duration-200
               {filter === 'questions'
          ? 'text-[var(--accent-stronger)]'
          : 'text-secondary hover:text-primary'}"
        onclick={() => {
          filter = "questions";
        }}
      >
        <IconQuestionMark
          class="h-4 w-4 transition-opacity duration-200
                                 {filter === 'questions'
            ? 'opacity-100'
            : 'opacity-60 group-hover:opacity-100'}"
        />
        <span>{m.new_questions()}</span>
        <span
          class="absolute right-0 bottom-0 left-0 h-0.5 origin-left bg-[var(--accent-default)] transition-transform duration-200
                     {filter === 'questions' ? 'scale-x-100' : 'scale-x-0'}"
        ></span>
      </button>
    </div>

    <!-- Grouping Toggles (Right) - Segmented Control with abbreviated labels -->
    <div
      class="flex items-center rounded-lg border border-[var(--border-dimmer)] bg-[var(--background-secondary)] p-1"
    >
      <button
        class="rounded-md px-3 py-1.5 text-sm font-medium whitespace-nowrap transition-all duration-200
               {datasetKey === 'byDate'
          ? 'bg-[var(--background-primary)] text-[var(--text-primary)] shadow-[0_1px_4px_rgba(0,0,0,0.1)]'
          : 'text-[var(--text-secondary)] hover:bg-[var(--background-hover-dimmer)] hover:text-[var(--text-primary)]'}"
        onclick={() => {
          datasetKey = "byDate";
        }}>{m.by_date()}</button
      >
      <button
        class="rounded-md px-3 py-1.5 text-sm font-medium whitespace-nowrap transition-all duration-200
               {datasetKey === 'byWeekday'
          ? 'bg-[var(--background-primary)] text-[var(--text-primary)] shadow-[0_1px_4px_rgba(0,0,0,0.1)]'
          : 'text-[var(--text-secondary)] hover:bg-[var(--background-hover-dimmer)] hover:text-[var(--text-primary)]'}"
        onclick={() => {
          datasetKey = "byWeekday";
        }}>{m.by_weekday()}</button
      >
      <button
        class="rounded-md px-3 py-1.5 text-sm font-medium whitespace-nowrap transition-all duration-200
               {datasetKey === 'byHour'
          ? 'bg-[var(--background-primary)] text-[var(--text-primary)] shadow-[0_1px_4px_rgba(0,0,0,0.1)]'
          : 'text-[var(--text-secondary)] hover:bg-[var(--background-hover-dimmer)] hover:text-[var(--text-primary)]'}"
        onclick={() => {
          datasetKey = "byHour";
        }}>{m.by_hour()}</button
      >
    </div>
  </div>

  <!-- Chart Area -->
  <div class="relative h-full w-full px-8 pt-6 pb-5">
    {#if hasNoActivity}
      <!-- Empty State - Ethereal design without heavy boxes -->
      <div class="flex h-full flex-col items-center justify-center gap-6 text-center">
        <!-- Floating icon - no container, just opacity -->
        <div class="relative">
          <ChartColumn class="h-14 w-14 text-[var(--text-muted)] opacity-20" strokeWidth={1.25} />
        </div>
        <div class="space-y-2">
          <h3 class="text-sm font-medium tracking-tight text-[var(--text-primary)]">
            {m.no_activity_title()}
          </h3>
          <p class="max-w-[280px] text-[13px] leading-relaxed text-[var(--text-muted)]">
            {m.no_activity_description()}
          </p>
        </div>
      </div>
    {:else}
      <!-- Chart container with optional fade edges for pan indicator -->
      <div class="relative h-full w-full">
        <Chart.Root {config}></Chart.Root>

        <!-- Left fade edge - indicates more data to the left when panning is enabled -->
        {#if hasPanning}
          <div
            class="pointer-events-none absolute top-0 bottom-0 left-0 w-16
                   bg-gradient-to-r from-[var(--background-primary)] via-[var(--background-primary)]/50 to-transparent
                   opacity-70"
            aria-hidden="true"
          ></div>
        {/if}
      </div>

      <!-- Partial data info - bottom-left corner, subtle -->
      {#if partialDataInfo}
        <div
          class="absolute bottom-6 left-10 flex items-center gap-1.5 text-[10px] text-[var(--text-muted)]"
        >
          <Info class="h-3 w-3 opacity-40" />
          <span
            >{m.insights_partial_data({
              start: partialDataInfo.actualStart,
              actual: partialDataInfo.actualDays,
              requested: partialDataInfo.requestedDays
            })}</span
          >
        </div>
      {/if}
    {/if}
  </div>
</div>
