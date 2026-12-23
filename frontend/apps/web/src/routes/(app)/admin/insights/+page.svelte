<!--
    Copyright (c) 2024 Sundsvalls Kommun
-->

<script lang="ts">
  import { IconAssistants } from "@eneo/icons/assistants";
  import { IconSpeechBubble } from "@eneo/icons/speech-bubble";
  import { IconQuestionMark } from "@eneo/icons/question-mark";
  import { Page, Settings } from "$lib/components/layout";
  import DateRangePicker from "$lib/components/DateRangePicker.svelte";
  import { CalendarDate } from "@internationalized/date";
  import { getEneo } from "$lib/core/Eneo";
  import ArrowUp from "@lucide/svelte/icons/arrow-up";
  import ArrowDown from "@lucide/svelte/icons/arrow-down";
  import GitCompare from "@lucide/svelte/icons/git-compare";
  import RefreshCw from "@lucide/svelte/icons/refresh-cw";
  import Clock from "@lucide/svelte/icons/clock";
  import Cpu from "@lucide/svelte/icons/cpu";
  import ExternalLink from "@lucide/svelte/icons/external-link";
  import Users from "@lucide/svelte/icons/users";
  import Activity from "@lucide/svelte/icons/activity";
  import { formatNumber } from "$lib/core/formatting/formatNumber";

  import InteractiveGraph from "./InteractiveGraph.svelte";
  import { writable } from "svelte/store";
  import { m } from "$lib/paraglide/messages";
  import LoadError from "$lib/components/LoadError.svelte";
  import { PeriodFigures, type Period } from "$lib/features/insights/PeriodFigures.svelte";

  const eneo = getEneo();
  let selectedTab = writable<string>();

  const now = new Date();
  const today = new CalendarDate(now.getFullYear(), now.getMonth() + 1, now.getDate());
  const STOCKHOLM_TZ = "Europe/Stockholm";
  const toStockholmIso = (date: CalendarDate, addDays = 0) =>
    date.add({ days: addDays }).toDate(STOCKHOLM_TZ).toISOString();

  const lastDays = (days: number) => ({ start: today.subtract({ days }), end: today });
  /** As many days, right before the period. */
  const daysBefore = ({ start, end }: Period) => ({
    start: start.subtract({ days: end.compare(start) + 1 }),
    end: start.subtract({ days: 1 })
  });

  /** What the date picker holds: also a date that is being typed, or only one of the two. */
  let dateRange = $state(lastDays(30));
  /** What the figures are for. */
  let period = $state.raw<Period>(lastDays(30));
  let showComparison = $state(false);

  // A date that is typed changes with every digit, so wait until it stands still.
  const SETTLE_DELAY = 300; // ms
  $effect(() => {
    const { start, end } = dateRange;
    if (!start || !end) return;
    const timer = setTimeout(() => {
      if (start.compare(period.start) || end.compare(period.end)) period = { start, end };
    }, SETTLE_DELAY);
    return () => clearTimeout(timer);
  });

  // The API counts to the start of the end day, so the day after is asked for.
  const query = ({ start, end }: Period) => ({
    start: start.toString(),
    end: end.add({ days: 1 }).toString()
  });
  const usage = new PeriodFigures(
    () => period,
    async (period) => ({
      period,
      data: await eneo.analytics.getAggregated(query(period)),
      updated: new Date()
    })
  );
  const previousUsage = new PeriodFigures(
    () => (showComparison ? daysBefore(period) : undefined),
    (period) => eneo.analytics.getAggregated(query(period))
  );
  const activity = new PeriodFigures(
    () => period,
    (period) => eneo.analytics.getAssistantActivity(query(period))
  );
  const tokens = new PeriodFigures(
    () => period,
    (period) => {
      const { start: startDate, end: endDate } = query(period);
      return eneo.usage.tokens.getSummary({ startDate, endDate });
    }
  );

  let analyticsData = $derived(usage.value?.data);
  /** Only when both periods have been loaded. */
  let comparisonData = $derived(
    showComparison && !usage.loading && !previousUsage.loading ? previousUsage.value : undefined
  );

  // Derived: compute earliest data date - memoized to avoid iterating on every render
  let earliestDataDate = $derived.by(() => {
    if (!analyticsData) return null;

    let earliest: string | null = null;
    for (const session of analyticsData.sessions) {
      if (session.created_at) {
        const date = session.created_at.split("T")[0];
        if (!earliest || date < earliest) earliest = date;
      }
    }
    for (const question of analyticsData.questions) {
      if (question.created_at) {
        const date = question.created_at.split("T")[0];
        if (!earliest || date < earliest) earliest = date;
      }
    }
    return earliest;
  });

  const sumCounts = (rows: { count: number }[]) => {
    let total = 0;
    for (let i = 0; i < rows.length; i++) {
      total += rows[i].count;
    }
    return total;
  };

  let assistantTotal = $derived.by(() => (analyticsData ? sumCounts(analyticsData.assistants) : 0));
  let sessionTotal = $derived.by(() => (analyticsData ? sumCounts(analyticsData.sessions) : 0));
  let questionTotal = $derived.by(() => (analyticsData ? sumCounts(analyticsData.questions) : 0));

  // Comparison totals
  let comparisonAssistantTotal = $derived.by(() =>
    comparisonData ? sumCounts(comparisonData.assistants) : 0
  );
  let comparisonSessionTotal = $derived.by(() =>
    comparisonData ? sumCounts(comparisonData.sessions) : 0
  );
  let comparisonQuestionTotal = $derived.by(() =>
    comparisonData ? sumCounts(comparisonData.questions) : 0
  );

  // Calculate trend percentage - caps extreme values for cleaner display
  function calculateTrend(
    current: number,
    previous: number
  ): { value: string; direction: "up" | "down" | "neutral"; tooltip: string } | null {
    if (current === 0 && previous === 0) return null; // No change to report
    if (previous === 0)
      return {
        value: m.compare_new_activity(),
        direction: "neutral",
        tooltip: m.compare_new_activity_tooltip()
      }; // New activity, no baseline
    const pct = Math.round(((current - previous) / previous) * 100);
    if (pct === 0) return null;
    const absPct = Math.abs(pct);
    // Cap display at 999% for cleaner UI, show actual in tooltip
    const displayValue = absPct > 999 ? ">999%" : `${absPct}%`;
    const direction = pct > 0 ? "up" : "down";
    const tooltip =
      direction === "up"
        ? m.compare_increase_tooltip({ percent: absPct.toLocaleString() })
        : m.compare_decrease_tooltip({ percent: absPct.toLocaleString() });
    return {
      value: displayValue,
      direction,
      tooltip
    };
  }

  // Derived trends
  let assistantTrend = $derived.by(() =>
    comparisonData ? calculateTrend(assistantTotal, comparisonAssistantTotal) : null
  );
  let sessionTrend = $derived.by(() =>
    comparisonData ? calculateTrend(sessionTotal, comparisonSessionTotal) : null
  );
  let questionTrend = $derived.by(() =>
    comparisonData ? calculateTrend(questionTotal, comparisonQuestionTotal) : null
  );

  // Formatted date range for header
  let formattedDateRange = $derived.by(() => {
    const { start, end } = period;
    const startStr = `${start.day.toString().padStart(2, "0")}/${start.month.toString().padStart(2, "0")}`;
    const endStr = `${end.day.toString().padStart(2, "0")}/${end.month.toString().padStart(2, "0")}`;
    return `${end.compare(start)} dagar: ${startStr}–${endStr}`;
  });

  // Formatted last updated time
  let formattedLastUpdated = $derived(
    usage.value?.updated.toLocaleTimeString("sv-SE", { hour: "2-digit", minute: "2-digit" })
  );

  // Derived: check if data range is partial - uses memoized earliestDataDate
  let partialDataInfo = $derived.by(() => {
    if (!earliestDataDate || !usage.value) return null;

    const { start, end } = usage.value.period;
    const requestedStart = start.toString();
    if (earliestDataDate <= requestedStart) return null;

    // Calculate days
    const endTime = new Date(end.toString()).getTime();
    const requestedDays = Math.ceil(
      (endTime - new Date(requestedStart).getTime()) / (1000 * 60 * 60 * 24)
    );
    const actualDays =
      Math.ceil((endTime - new Date(earliestDataDate).getTime()) / (1000 * 60 * 60 * 24)) + 1;

    return {
      actualStart: earliestDataDate,
      requestedDays,
      actualDays
    };
  });

  // Timeframe for the chart (needs full ISO datetime for parseAbsolute)
  const chartTimeframe = ({ start, end }: Period) => ({
    start: toStockholmIso(start),
    end: toStockholmIso(end, 1)
  });

  // Preset options
  const presets = [
    { label: "7d", days: 7 },
    { label: "30d", days: 30 },
    { label: "90d", days: 90 }
  ];

  // Derived: compute active preset once per dateRange change instead of per-button render
  let activePresetDays = $derived.by(() => {
    if (!dateRange.start || !dateRange.end) return null;
    if (dateRange.end.compare(today) !== 0) return null;

    for (const preset of presets) {
      const expectedStart = today.subtract({ days: preset.days });
      if (dateRange.start.compare(expectedStart) === 0) {
        return preset.days;
      }
    }
    return null;
  });

  function setPreset(days: number) {
    dateRange = lastDays(days);
    period = lastDays(days);
  }

  // Derived: tokens per conversation
  let tokensPerConversation = $derived.by(() => {
    if (!tokens.value || tokens.loading || usage.loading || sessionTotal === 0) return null;
    return Math.round(tokens.value.total_token_usage / sessionTotal);
  });
</script>

<svelte:head>
  <title>Eneo.ai – {m.admin()} – {m.insights()}</title>
</svelte:head>

<Page.Root tabController={selectedTab}>
  <Page.Header>
    <Page.Title title={m.insights()}></Page.Title>
    <Page.Tabbar>
      <Page.TabTrigger tab="overview">{m.usage()}</Page.TabTrigger>
    </Page.Tabbar>
  </Page.Header>
  <Page.Main>
    <Page.Tab id="overview">
      {#if $selectedTab === "overview"}
        <Settings.Page>
          <Settings.Group title={m.statistics()}>
            <Settings.Row
              fullWidth
              title={m.assistant_usage()}
              description={m.assistant_usage_description()}
            >
              <!-- Date Range Picker Toolbar -->
              <div slot="toolbar" class="flex items-center gap-4">
                <DateRangePicker bind:value={dateRange} />
                <!-- Quick preset chips -->
                <div class="flex gap-1.5">
                  {#each presets as preset (preset.days)}
                    <button
                      class="rounded-full border px-2.5 py-1 text-xs transition-all duration-150
                             {activePresetDays === preset.days
                        ? 'bg-accent-dimmer border-accent-default text-accent-default font-medium'
                        : 'border-default text-secondary hover:bg-hover-dimmer hover:border-stronger'}"
                      onclick={() => setPreset(preset.days)}
                    >
                      {preset.label}
                    </button>
                  {/each}
                </div>
                <!-- Comparison toggle -->
                <button
                  class="flex items-center gap-1.5 rounded-full border px-3 py-1.5 text-xs transition-all duration-150
                         {showComparison
                    ? 'border-[var(--accent-default)] bg-[var(--accent-dimmer)] font-medium text-[var(--accent-stronger)]'
                    : 'border-[var(--border-default)] text-[var(--text-secondary)] hover:border-[var(--border-stronger)] hover:bg-[var(--background-hover-dimmer)]'}"
                  onclick={() => {
                    showComparison = !showComparison;
                  }}
                  aria-pressed={showComparison}
                >
                  <GitCompare class="h-3.5 w-3.5" />
                  <span>{m.compare()}</span>
                </button>
              </div>

              {#if showComparison && previousUsage.failed}
                <div class="pb-4">
                  <LoadError
                    message={m.insights_compare_failed()}
                    loading={previousUsage.loading}
                    onretry={() => previousUsage.show()}
                  />
                </div>
              {/if}
              <div class="h-[600px]">
                <div
                  class="border-default hover:border-stronger relative flex h-full w-full items-stretch overflow-clip rounded-lg border
                         shadow-sm transition-all duration-200 hover:shadow"
                >
                  {#if usage.failed}
                    <div class="w-full p-6">
                      <LoadError
                        message={m.insights_load_failed()}
                        loading={usage.loading}
                        onretry={() => usage.show()}
                      />
                    </div>
                  {:else if !usage.value}
                    <!-- Skeleton loading state -->
                    <div class="flex h-full w-full">
                      <!-- Chart skeleton -->
                      <div class="flex-1 p-6">
                        <div class="flex h-full flex-col gap-4">
                          <!-- Chart area skeleton -->
                          <div class="bg-secondary/30 flex-1 animate-pulse rounded-lg"></div>
                          <!-- X-axis labels skeleton -->
                          <div class="flex justify-between px-4">
                            {#each Array(7) as _, i (i)}
                              <div class="bg-secondary/30 h-3 w-12 animate-pulse rounded"></div>
                            {/each}
                          </div>
                        </div>
                      </div>
                      <!-- Stat cards skeleton - Nordic style -->
                      <div
                        class="-mr-px flex w-72 flex-shrink-0 flex-col overflow-hidden rounded-r-xl border-l border-[var(--border-default)] bg-[var(--background-primary)]"
                      >
                        <!-- Header skeleton -->
                        <div
                          class="flex items-center justify-between border-b border-[var(--border-dimmer)] bg-[var(--background-secondary)] px-5 py-3"
                        >
                          <div class="flex flex-col gap-1">
                            <div
                              class="h-3 w-28 animate-pulse rounded bg-[var(--background-hover-dimmer)]"
                            ></div>
                            <div
                              class="h-2 w-20 animate-pulse rounded bg-[var(--background-hover-dimmer)]"
                              style="animation-delay: 50ms"
                            ></div>
                          </div>
                        </div>
                        <!-- Scrollable skeleton cards -->
                        <div class="flex-1 overflow-y-auto">
                          {#each Array(6) as _, i (i)}
                            <div
                              class="flex flex-col bg-[var(--background-primary)] px-5 py-4 {i > 0
                                ? 'border-t border-[var(--border-dimmer)]'
                                : ''}"
                            >
                              <div class="mb-2 flex items-center gap-2.5">
                                <div
                                  class="h-4 w-4 animate-pulse rounded-full bg-[var(--background-hover-dimmer)]"
                                  style="animation-delay: {i * 50}ms"
                                ></div>
                                <div
                                  class="h-3 w-28 animate-pulse rounded bg-[var(--background-hover-dimmer)]"
                                  style="animation-delay: {i * 50 + 25}ms"
                                ></div>
                              </div>
                              <div
                                class="h-9 w-16 animate-pulse self-end rounded bg-[var(--background-secondary)]"
                                style="animation-delay: {i * 50 + 50}ms"
                              ></div>
                            </div>
                          {/each}
                        </div>
                      </div>
                    </div>
                  {:else}
                    <InteractiveGraph
                      data={usage.value.data}
                      timeframe={chartTimeframe(usage.value.period)}
                      {partialDataInfo}
                    ></InteractiveGraph>
                    {#if usage.loading}
                      <div
                        class="pointer-events-none absolute inset-0 flex items-center justify-center bg-[var(--background-primary)]/50"
                      >
                        <div
                          class="flex items-center gap-2 rounded-full border border-[var(--border-default)] bg-[var(--background-primary)] px-3 py-1.5 text-xs text-[var(--text-secondary)] shadow-sm"
                        >
                          <RefreshCw class="h-3 w-3 animate-spin" />
                          <span>{m.refresh()}...</span>
                        </div>
                      </div>
                    {/if}

                    <!-- Stat Cards Panel - Nordic Precision v4 (Uniform Cards with Scroll) -->
                    <div
                      class="stat-panel -mr-px flex w-72 flex-shrink-0 flex-col rounded-r-xl border-l border-[var(--border-default)] bg-[var(--background-primary)]"
                    >
                      <!-- Stats Header - Fixed -->
                      <div
                        class="stat-card-header flex items-center justify-between border-b border-[var(--border-dimmer)] bg-[var(--background-secondary)] px-5 py-3"
                        style="--delay: 0ms"
                      >
                        <div class="flex flex-col gap-0.5">
                          <span
                            class="text-[12px] leading-none font-semibold tracking-tight text-[var(--text-primary)]"
                            >{formattedDateRange}</span
                          >
                          {#if formattedLastUpdated}
                            <span
                              class="flex items-center gap-1.5 text-[10px] text-[var(--text-muted)] opacity-70"
                            >
                              <Clock class="h-2.5 w-2.5" />
                              <span>{m.updated_at({ time: formattedLastUpdated })}</span>
                            </span>
                          {/if}
                        </div>
                        {#if showComparison}
                          <div
                            class="flex items-center gap-1.5 rounded-md bg-[var(--accent-dimmer)] px-2 py-1 ring-1 ring-[var(--accent-default)]/30"
                          >
                            <div
                              class="h-1.5 w-1.5 animate-pulse rounded-full bg-[var(--accent-default)]"
                            ></div>
                            <span
                              class="text-[9px] font-bold tracking-wider text-[var(--accent-stronger)] uppercase"
                              >{m.compare()}</span
                            >
                          </div>
                        {/if}
                      </div>

                      <!-- Scrollable Cards Container -->
                      <div class="flex-1 overflow-x-hidden overflow-y-auto">
                        <!-- Conversations Started -->
                        <div
                          class="stat-card group relative flex flex-col border-l-2 border-l-transparent bg-[var(--background-primary)] px-5 py-4 transition-all duration-300 ease-out hover:border-l-[var(--accent-default)] hover:bg-[var(--background-hover-dimmer)]
                                 {showComparison && sessionTrend ? 'cursor-help' : ''}"
                          style="--delay: 50ms"
                        >
                          <div class="relative mb-2 flex items-center gap-2.5">
                            <IconSpeechBubble
                              class="h-4 w-4 shrink-0 text-[var(--text-muted)] opacity-50 transition-all duration-200 group-hover:text-[var(--accent-default)] group-hover:opacity-100"
                            />
                            <span
                              class="flex-1 text-[11px] font-semibold tracking-[0.06em] text-[var(--text-secondary)] uppercase transition-colors duration-200 group-hover:text-[var(--text-primary)]"
                              >{m.conversations_started()}</span
                            >
                            {#if showComparison && sessionTrend}
                              <!-- Tooltip positioned below badge to avoid clipping -->
                              <div
                                class="stat-tooltip pointer-events-none invisible absolute top-full right-0 z-[100] mt-1 rounded-md border border-[var(--border-default)] bg-[var(--background-primary)] px-2.5 py-1.5 text-[11px] leading-snug whitespace-normal text-[var(--text-primary)] opacity-0 shadow-lg transition-opacity delay-75 duration-100 group-hover:visible group-hover:opacity-100"
                                style="width: max-content; max-width: 180px;"
                              >
                                {sessionTrend.tooltip}
                              </div>
                              <div
                                class="trend-badge flex items-center gap-0.5 rounded-full px-2 py-0.5 text-[10px] font-medium tabular-nums
                                       {sessionTrend.direction === 'up'
                                  ? 'bg-[var(--accent-dimmer)] text-[var(--accent-stronger)] ring-1 ring-[var(--accent-default)]/30'
                                  : sessionTrend.direction === 'down'
                                    ? 'bg-[var(--negative-dimmer)] text-[var(--negative-stronger)] ring-1 ring-[var(--negative-default)]/30'
                                    : 'bg-[var(--background-secondary)] text-[var(--text-secondary)] ring-1 ring-[var(--border-default)]'}"
                                aria-label={sessionTrend.tooltip}
                              >
                                {#if sessionTrend.direction === "up"}
                                  <ArrowUp class="h-2.5 w-2.5" />
                                {:else if sessionTrend.direction === "down"}
                                  <ArrowDown class="h-2.5 w-2.5" />
                                {/if}
                                <span>{sessionTrend.value}</span>
                              </div>
                            {/if}
                          </div>
                          <span
                            class="stat-number text-right text-3xl font-semibold tracking-tight text-[var(--text-primary)] tabular-nums transition-colors duration-300 group-hover:text-[var(--accent-stronger)]"
                            style="--delay: 50ms"
                          >
                            {formatNumber(sessionTotal, "compact")}
                          </span>
                        </div>

                        <!-- Questions Asked -->
                        <div
                          class="stat-card group relative flex flex-col border-t border-l-2 border-[var(--border-dimmer)] border-l-transparent bg-[var(--background-primary)] px-5 py-4 transition-all duration-300 ease-out hover:border-l-[var(--accent-default)] hover:bg-[var(--background-hover-dimmer)]
                                 {showComparison && questionTrend ? 'cursor-help' : ''}"
                          style="--delay: 100ms"
                        >
                          <div class="relative mb-2 flex items-center gap-2.5">
                            <IconQuestionMark
                              class="h-4 w-4 shrink-0 text-[var(--text-muted)] opacity-50 transition-all duration-200 group-hover:text-[var(--accent-default)] group-hover:opacity-100"
                            />
                            <span
                              class="flex-1 text-[11px] font-semibold tracking-[0.06em] text-[var(--text-secondary)] uppercase transition-colors duration-200 group-hover:text-[var(--text-primary)]"
                              >{m.questions_asked()}</span
                            >
                            {#if showComparison && questionTrend}
                              <!-- Tooltip positioned below badge to avoid clipping -->
                              <div
                                class="stat-tooltip pointer-events-none invisible absolute top-full right-0 z-[100] mt-1 rounded-md border border-[var(--border-default)] bg-[var(--background-primary)] px-2.5 py-1.5 text-[11px] leading-snug whitespace-normal text-[var(--text-primary)] opacity-0 shadow-lg transition-opacity delay-75 duration-100 group-hover:visible group-hover:opacity-100"
                                style="width: max-content; max-width: 180px;"
                              >
                                {questionTrend.tooltip}
                              </div>
                              <div
                                class="trend-badge flex items-center gap-0.5 rounded-full px-2 py-0.5 text-[10px] font-medium tabular-nums
                                       {questionTrend.direction === 'up'
                                  ? 'bg-[var(--accent-dimmer)] text-[var(--accent-stronger)] ring-1 ring-[var(--accent-default)]/30'
                                  : questionTrend.direction === 'down'
                                    ? 'bg-[var(--negative-dimmer)] text-[var(--negative-stronger)] ring-1 ring-[var(--negative-default)]/30'
                                    : 'bg-[var(--background-secondary)] text-[var(--text-secondary)] ring-1 ring-[var(--border-default)]'}"
                                aria-label={questionTrend.tooltip}
                              >
                                {#if questionTrend.direction === "up"}
                                  <ArrowUp class="h-2.5 w-2.5" />
                                {:else if questionTrend.direction === "down"}
                                  <ArrowDown class="h-2.5 w-2.5" />
                                {/if}
                                <span>{questionTrend.value}</span>
                              </div>
                            {/if}
                          </div>
                          <span
                            class="stat-number text-right text-3xl font-semibold tracking-tight text-[var(--text-primary)] tabular-nums transition-colors duration-300 group-hover:text-[var(--accent-stronger)]"
                            style="--delay: 100ms"
                          >
                            {formatNumber(questionTotal, "compact")}
                          </span>
                        </div>

                        <!-- Assistants Created -->
                        <div
                          class="stat-card group relative flex flex-col border-t border-l-2 border-[var(--border-dimmer)] border-l-transparent bg-[var(--background-primary)] px-5 py-4 transition-all duration-300 ease-out hover:border-l-[var(--accent-default)] hover:bg-[var(--background-hover-dimmer)]
                                 {showComparison && assistantTrend ? 'cursor-help' : ''}"
                          style="--delay: 150ms"
                        >
                          <div class="relative mb-2 flex items-center gap-2.5">
                            <IconAssistants
                              class="h-4 w-4 shrink-0 text-[var(--text-muted)] opacity-50 transition-all duration-200 group-hover:text-[var(--accent-default)] group-hover:opacity-100"
                            />
                            <span
                              class="flex-1 text-[11px] font-semibold tracking-[0.06em] text-[var(--text-secondary)] uppercase transition-colors duration-200 group-hover:text-[var(--text-primary)]"
                              >{m.assistants_created()}</span
                            >
                            {#if showComparison && assistantTrend}
                              <!-- Tooltip positioned below badge -->
                              <div
                                class="stat-tooltip pointer-events-none invisible absolute top-full right-0 z-[100] mt-1 rounded-md border border-[var(--border-default)] bg-[var(--background-primary)] px-2.5 py-1.5 text-[11px] leading-snug whitespace-normal text-[var(--text-primary)] opacity-0 shadow-lg transition-opacity delay-75 duration-100 group-hover:visible group-hover:opacity-100"
                                style="width: max-content; max-width: 180px;"
                              >
                                {assistantTrend.tooltip}
                              </div>
                              <div
                                class="trend-badge flex items-center gap-0.5 rounded-full px-2 py-0.5 text-[10px] font-medium tabular-nums
                                       {assistantTrend.direction === 'up'
                                  ? 'bg-[var(--accent-dimmer)] text-[var(--accent-stronger)] ring-1 ring-[var(--accent-default)]/30'
                                  : assistantTrend.direction === 'down'
                                    ? 'bg-[var(--negative-dimmer)] text-[var(--negative-stronger)] ring-1 ring-[var(--negative-default)]/30'
                                    : 'bg-[var(--background-secondary)] text-[var(--text-secondary)] ring-1 ring-[var(--border-default)]'}"
                                aria-label={assistantTrend.tooltip}
                              >
                                {#if assistantTrend.direction === "up"}
                                  <ArrowUp class="h-2.5 w-2.5" />
                                {:else if assistantTrend.direction === "down"}
                                  <ArrowDown class="h-2.5 w-2.5" />
                                {/if}
                                <span>{assistantTrend.value}</span>
                              </div>
                            {/if}
                          </div>
                          <span
                            class="stat-number text-right text-3xl font-semibold tracking-tight text-[var(--text-primary)] tabular-nums transition-colors duration-300 group-hover:text-[var(--accent-stronger)]"
                            style="--delay: 150ms"
                          >
                            {formatNumber(assistantTotal, "compact")}
                          </span>
                        </div>

                        <!-- Active Users -->
                        <div
                          class="stat-card group relative flex flex-col border-t border-l-2 border-[var(--border-dimmer)] border-l-transparent bg-[var(--background-primary)] px-5 py-4 transition-all duration-300 ease-out hover:border-l-[var(--accent-default)] hover:bg-[var(--background-hover-dimmer)]"
                          style="--delay: 200ms"
                          title={m.active_users_tooltip()}
                        >
                          <div class="relative mb-2 flex items-center gap-2.5">
                            <Users
                              class="h-4 w-4 shrink-0 text-[var(--text-muted)] opacity-50 transition-all duration-200 group-hover:text-[var(--accent-default)] group-hover:opacity-100"
                            />
                            <span
                              class="flex-1 text-[11px] font-semibold tracking-[0.06em] text-[var(--text-secondary)] uppercase transition-colors duration-200 group-hover:text-[var(--text-primary)]"
                              >{m.active_users()}</span
                            >
                          </div>
                          {#if activity.value}
                            <div class="flex items-center justify-end gap-2">
                              <span
                                class="stat-number text-right text-3xl font-semibold tracking-tight text-[var(--text-primary)] tabular-nums transition-colors duration-300 group-hover:text-[var(--accent-stronger)] {activity.loading
                                  ? 'opacity-60'
                                  : ''}"
                                style="--delay: 200ms"
                              >
                                {formatNumber(activity.value.active_user_count, "compact")}
                              </span>
                              {#if activity.loading}
                                <RefreshCw class="h-3 w-3 animate-spin text-[var(--text-muted)]" />
                              {/if}
                            </div>
                          {:else if activity.loading}
                            <div
                              class="h-9 w-16 animate-pulse self-end rounded bg-[var(--background-secondary)]"
                            ></div>
                          {:else}
                            <span
                              class="stat-number text-right text-3xl font-semibold tracking-tight text-[var(--text-muted)] tabular-nums"
                              >—</span
                            >
                          {/if}
                        </div>

                        <!-- Active Assistants -->
                        <div
                          class="stat-card group relative flex flex-col border-t border-l-2 border-[var(--border-dimmer)] border-l-transparent bg-[var(--background-primary)] px-5 py-4 transition-all duration-300 ease-out hover:border-l-[var(--accent-default)] hover:bg-[var(--background-hover-dimmer)]"
                          style="--delay: 250ms"
                          title={m.active_assistants_tooltip()}
                        >
                          <div class="relative mb-2 flex items-center gap-2.5">
                            <Activity
                              class="h-4 w-4 shrink-0 text-[var(--text-muted)] opacity-50 transition-all duration-200 group-hover:text-[var(--accent-default)] group-hover:opacity-100"
                            />
                            <span
                              class="flex-1 text-[11px] font-semibold tracking-[0.06em] text-[var(--text-secondary)] uppercase transition-colors duration-200 group-hover:text-[var(--text-primary)]"
                              >{m.active_assistants()}</span
                            >
                          </div>
                          {#if activity.value}
                            <div class="flex items-baseline justify-end gap-1.5">
                              <span
                                class="stat-number text-3xl font-semibold tracking-tight text-[var(--text-primary)] tabular-nums transition-colors duration-300 group-hover:text-[var(--accent-stronger)] {activity.loading
                                  ? 'opacity-60'
                                  : ''}"
                                style="--delay: 250ms"
                              >
                                {formatNumber(activity.value.active_assistant_count, "compact")}
                              </span>
                              {#if activity.value.total_trackable_assistants > 0}
                                <span class="text-lg font-normal text-[var(--text-muted)]"
                                  >/ {formatNumber(
                                    activity.value.total_trackable_assistants,
                                    "compact"
                                  )}</span
                                >
                              {:else}
                                <span class="text-lg font-normal text-[var(--text-muted)]">/ 0</span
                                >
                              {/if}
                              {#if activity.loading}
                                <RefreshCw class="h-3 w-3 animate-spin text-[var(--text-muted)]" />
                              {/if}
                            </div>
                          {:else if activity.loading}
                            <div
                              class="h-9 w-20 animate-pulse self-end rounded bg-[var(--background-secondary)]"
                            ></div>
                          {:else}
                            <span
                              class="stat-number text-right text-3xl font-semibold tracking-tight text-[var(--text-muted)] tabular-nums"
                              >—</span
                            >
                          {/if}
                        </div>

                        <!-- Tokens - Clickable card linking to full usage -->
                        <!-- eslint-disable svelte/no-navigation-without-resolve -- static query string route -->
                        <a
                          href="/admin/usage?tab=tokens"
                          class="stat-card group relative flex cursor-pointer flex-col border-t border-l-2 border-[var(--border-dimmer)] border-l-transparent bg-[var(--background-primary)] px-5 py-4 no-underline transition-all duration-300 ease-out hover:border-l-[var(--accent-default)] hover:bg-[var(--background-hover-dimmer)]"
                          style="--delay: 300ms"
                        >
                          <div class="relative mb-2 flex items-center gap-2.5">
                            <Cpu
                              class="h-4 w-4 shrink-0 text-[var(--text-muted)] opacity-50 transition-all duration-200 group-hover:text-[var(--accent-default)] group-hover:opacity-100"
                            />
                            <span
                              class="flex-1 text-[11px] font-semibold tracking-[0.06em] text-[var(--text-secondary)] uppercase transition-colors duration-200 group-hover:text-[var(--text-primary)]"
                              >{m.tokens()}</span
                            >
                            <ExternalLink
                              class="h-3.5 w-3.5 text-[var(--text-muted)] opacity-0 transition-opacity duration-200 group-hover:opacity-60"
                            />
                          </div>
                          {#if tokens.failed && !tokens.loading}
                            <button
                              class="text-right text-sm text-[var(--text-muted)] transition-colors hover:text-[var(--accent-default)]"
                              onclick={(e) => {
                                e.preventDefault();
                                void tokens.show();
                              }}
                            >
                              {m.retry()}
                            </button>
                          {:else if tokens.value}
                            <!-- Token breakdown tooltip - positioned above since this is last card -->
                            <div
                              class="stat-tooltip pointer-events-none invisible absolute right-0 bottom-full z-50 mb-2 rounded-md border border-[var(--border-default)] bg-[var(--background-primary)] px-3 py-2.5 opacity-0 shadow-lg transition-opacity delay-75 duration-150 group-hover:visible group-hover:opacity-100"
                            >
                              <div class="flex min-w-[130px] flex-col gap-1.5 text-[11px]">
                                <div class="flex items-center justify-between gap-4">
                                  <span class="text-[var(--text-muted)]">{m.insights_input()}</span>
                                  <span
                                    class="font-medium text-[var(--text-secondary)] tabular-nums"
                                  >
                                    {formatNumber(tokens.value.total_input_token_usage, "compact")}
                                  </span>
                                </div>
                                <div class="flex items-center justify-between gap-4">
                                  <span class="text-[var(--text-muted)]">{m.insights_output()}</span
                                  >
                                  <span
                                    class="font-medium text-[var(--text-secondary)] tabular-nums"
                                  >
                                    {formatNumber(tokens.value.total_output_token_usage, "compact")}
                                  </span>
                                </div>
                                {#if tokensPerConversation}
                                  <div
                                    class="mt-0.5 flex items-center justify-between gap-4 border-t border-[var(--border-dimmer)] pt-1.5"
                                  >
                                    <span class="text-[var(--text-muted)]"
                                      >{m.insights_per_conv()}</span
                                    >
                                    <span class="text-[var(--text-muted)] tabular-nums">
                                      ~{formatNumber(tokensPerConversation, "compact")}
                                    </span>
                                  </div>
                                {/if}
                              </div>
                            </div>
                            <div class="flex items-center justify-end gap-2">
                              <span
                                class="stat-number text-right text-3xl font-semibold tracking-tight text-[var(--text-primary)] tabular-nums transition-colors duration-300 group-hover:text-[var(--accent-stronger)] {tokens.loading
                                  ? 'opacity-60'
                                  : ''}"
                                style="--delay: 300ms"
                              >
                                {formatNumber(tokens.value.total_token_usage, "compact")}
                              </span>
                              {#if tokens.loading}
                                <RefreshCw class="h-3 w-3 animate-spin text-[var(--text-muted)]" />
                              {/if}
                            </div>
                          {:else if tokens.loading}
                            <div
                              class="h-9 w-16 animate-pulse self-end rounded bg-[var(--background-secondary)]"
                            ></div>
                          {:else}
                            <span
                              class="stat-number text-right text-3xl font-semibold tracking-tight text-[var(--text-muted)] tabular-nums"
                              >—</span
                            >
                          {/if}
                        </a>
                        <!-- eslint-enable svelte/no-navigation-without-resolve -->
                      </div>
                    </div>
                  {/if}
                </div>
              </div>
            </Settings.Row>
          </Settings.Group>
        </Settings.Page>
      {/if}
    </Page.Tab>
  </Page.Main>
</Page.Root>

<style lang="postcss">
  /* Nordic Precision Design System - Refined animations */

  /* Subtle fade-in with minimal movement */
  @keyframes nordic-fade-in {
    from {
      opacity: 0;
      transform: translateY(4px);
    }
    to {
      opacity: 1;
      transform: translateY(0);
    }
  }

  /* Number reveal - clean, no blur */
  @keyframes nordic-number-reveal {
    0% {
      opacity: 0;
      transform: translateY(4px);
    }
    100% {
      opacity: 1;
      transform: translateY(0);
    }
  }

  /* Badge appear - subtle slide from right */
  @keyframes nordic-badge-appear {
    0% {
      opacity: 0;
      transform: translateX(6px);
    }
    100% {
      opacity: 1;
      transform: translateX(0);
    }
  }

  .stat-card-header {
    animation: nordic-fade-in 0.4s cubic-bezier(0.25, 0.46, 0.45, 0.94) both;
    animation-delay: var(--delay);
  }

  .stat-card {
    animation: nordic-fade-in 0.5s cubic-bezier(0.25, 0.46, 0.45, 0.94) both;
    animation-delay: var(--delay);
  }

  .stat-number {
    will-change: opacity, transform;
    animation: nordic-number-reveal 0.5s cubic-bezier(0.16, 1, 0.3, 1) both;
    animation-delay: calc(var(--delay) + 100ms);
  }

  .trend-badge {
    animation: nordic-badge-appear 0.3s cubic-bezier(0.25, 0.46, 0.45, 0.94) both;
    animation-delay: calc(var(--delay, 0ms) + 200ms);
  }
</style>
