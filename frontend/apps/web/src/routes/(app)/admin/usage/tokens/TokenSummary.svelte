<!--
    Copyright (c) 2024 Sundsvalls Kommun
-->

<script lang="ts">
  import { Settings } from "$lib/components/layout";
  import type {
    CompletionModel,
    EmbeddingModel,
    TokenUsageSummary,
    TranscriptionModel
  } from "@eneo/eneo-js";
  import TokenOverviewBar from "./TokenOverviewBar.svelte";
  import TokenOverviewTable from "./TokenOverviewTable.svelte";
  import UserTokenSummary from "../users/UserTokenSummary.svelte";
  import { periodQuery } from "$lib/core/helpers/period";
  import { getEneo } from "$lib/core/Eneo";
  import DateRangePicker from "$lib/components/DateRangePicker.svelte";
  import LoadError from "$lib/components/LoadError.svelte";
  import { ChosenPeriod } from "$lib/features/insights/ChosenPeriod.svelte";
  import { PeriodFigures } from "$lib/features/insights/PeriodFigures.svelte";
  import { m } from "$lib/paraglide/messages";
  import { untrack } from "svelte";
  import { buildCostRateMap } from "$lib/features/ai-models/costRates";

  type ModelsList = {
    completionModels: CompletionModel[];
    embeddingModels: EmbeddingModel[];
    transcriptionModels: TranscriptionModel[];
  };

  type Props = {
    /** For the last 30 days. */
    tokenStats: TokenUsageSummary;
    models: ModelsList;
  };

  const { tokenStats, models }: Props = $props();

  // Cost map is stable for the page lifetime — models change rarely. Building
  // once here avoids re-walking the list on every row render. We untrack the
  // read so $state doesn't warn that the initial value is captured (it is —
  // intentionally; reactivity for live model edits is out of scope here).
  const costRates = untrack(() => buildCostRateMap(models));

  const eneo = getEneo();

  const chosen = new ChosenPeriod();
  /** The page came with the figures for this one. */
  const first = chosen.value;
  const usage = new PeriodFigures(
    () => (chosen.value === first ? undefined : chosen.value),
    (period) => eneo.usage.tokens.getSummary(periodQuery(period))
  );
  const detailedStats = $derived(chosen.value === first ? tokenStats : usage.value);
</script>

<Settings.Page>
  <Settings.Group title={m.overview()}>
    <TokenOverviewBar {tokenStats}></TokenOverviewBar>
  </Settings.Group>
  <Settings.Group title={m.details()}>
    <Settings.Row title={m.usage_by_model()} description={m.see_token_usage_by_model()} fullWidth>
      <div slot="toolbar">
        <DateRangePicker bind:value={chosen.range} timeZone={chosen.timeZone}></DateRangePicker>
      </div>
      {#if usage.failed}
        <LoadError
          message={m.insights_load_failed()}
          loading={usage.loading}
          onretry={() => usage.show()}
        />
      {:else if !detailedStats}
        <div class="text-muted-foreground flex justify-center p-8">{m.loading()}</div>
      {/if}
      <!-- Only hidden while a period is loaded, so that it is searched and sorted as before. -->
      <div class="contents" hidden={!detailedStats}>
        <TokenOverviewTable tokenStats={detailedStats} {costRates}></TokenOverviewTable>
      </div>
    </Settings.Row>
  </Settings.Group>
  <UserTokenSummary {costRates} />
</Settings.Page>
