<!--
    Copyright (c) 2024 Sundsvalls Kommun
-->

<script lang="ts">
  import { Settings } from "$lib/components/layout";
  import type { UserSortBy, UserTokenUsage } from "@eneo/eneo-js";
  import type { CostRateMap } from "$lib/features/ai-models/costRates";
  import UserOverviewBar from "./UserOverviewBar.svelte";
  import UserTokenTable from "./UserTokenTable.svelte";
  import { getEneo } from "$lib/core/Eneo";
  import { periodQuery } from "$lib/core/helpers/period";
  import DateRangePicker from "$lib/components/DateRangePicker.svelte";
  import LoadError from "$lib/components/LoadError.svelte";
  import { ChosenPeriod } from "$lib/features/insights/ChosenPeriod.svelte";
  import { PeriodFigures } from "$lib/features/insights/PeriodFigures.svelte";
  import { goto } from "$app/navigation";
  import { page } from "$app/stores";
  import { m } from "$lib/paraglide/messages";
  import { resolve } from "$app/paths";
  import { Button } from "$lib/components/ui/button";
  import { Input as SearchInput } from "$lib/components/ui/input";
  import { usageThresholds } from "./usage-level";
  import { readUserUsageQuery, userUsageUrl } from "./usage-query";

  type Props = { costRates: CostRateMap };
  const { costRates }: Props = $props();

  const paginationState = $derived(readUserUsageQuery($page.url));
  let searchDraft = $derived(paginationState.search);

  const eneo = getEneo();

  // Another period may not have as many pages.
  const chosen = new ChosenPeriod(() => {
    if (paginationState.page > 1) navigate({ page: 1 }, { replaceState: true });
  });
  const thresholds = $derived(usageThresholds(chosen.value));

  const usage = new PeriodFigures(
    () => ({ ...chosen.value, ...paginationState }),
    ({ start, end, search, ...list }) =>
      eneo.usage.tokens.getUsersSummary({
        ...periodQuery({ start, end }),
        ...list,
        search: search || undefined
      })
  );
  const userStats = $derived(usage.value);

  function onUserClick(user: UserTokenUsage) {
    const query = $page.url.search;
    goto(resolve(`/admin/usage/users/${user.user_id}${query}`));
  }

  function navigate(change: Parameters<typeof userUsageUrl>[1], options?: { replaceState: true }) {
    // eslint-disable-next-line svelte/no-navigation-without-resolve -- same-route URL retaining current filters
    goto(userUsageUrl($page.url, change), { ...options, noScroll: true, keepFocus: true });
  }

  function onPageChange(page: number) {
    navigate({ page });
  }
  function onSortChange(sortBy: UserSortBy, sortOrder: "asc" | "desc") {
    navigate({ sortBy, sortOrder });
  }
</script>

<Settings.Group title={m.usage_by_user()}>
  <Settings.Row title={m.usage_by_user_description()} description="" fullWidth>
    <div slot="toolbar" class="mb-4">
      <DateRangePicker bind:value={chosen.range} timeZone={chosen.timeZone}></DateRangePicker>
    </div>

    <form
      class="mb-4 flex flex-wrap items-center gap-2"
      role="search"
      aria-label={m.usage_by_user()}
      onsubmit={(event) => {
        event.preventDefault();
        navigate({ search: searchDraft });
      }}
    >
      <SearchInput
        type="search"
        class="min-w-48 flex-1"
        bind:value={searchDraft}
        maxlength={200}
        placeholder={m.usage_user_search()}
        aria-label={m.usage_user_search()}
      />
      <Button type="submit">{m.search()}</Button>
      <Button
        variant="outline"
        onclick={() => {
          searchDraft = "";
          navigate({ search: "" });
        }}>{m.admin_users_clear_filters()}</Button
      >
    </form>

    {#if usage.failed}
      <LoadError
        message={m.insights_load_failed()}
        loading={usage.loading}
        onretry={() => usage.show()}
      />
    {:else if !userStats}
      <div class="flex justify-center p-8">
        <div class="text-muted-foreground">{m.loading_user_token_usage()}</div>
      </div>
    {:else if userStats.users.length > 0}
      <UserOverviewBar
        {userStats}
        highThreshold={thresholds.high}
        mediumThreshold={thresholds.medium}
      ></UserOverviewBar>
      <p class="text-muted-foreground mt-4 text-sm" role="status">
        {m.pagination_showing_range({
          start: (paginationState.page - 1) * paginationState.perPage + 1,
          end: Math.min(paginationState.page * paginationState.perPage, userStats.total_users),
          total: userStats.total_users
        })}
      </p>
      <div class="mt-3">
        <UserTokenTable
          users={userStats.users}
          totalUsers={userStats.total_users}
          page={paginationState.page}
          perPage={paginationState.perPage}
          sortBy={paginationState.sortBy}
          sortOrder={paginationState.sortOrder}
          highThreshold={thresholds.high}
          mediumThreshold={thresholds.medium}
          {costRates}
          {onUserClick}
          {onPageChange}
          {onSortChange}
        />
      </div>
    {:else}
      <div class="flex justify-center p-8">
        <div class="text-muted-foreground">{m.no_user_token_usage_data()}</div>
      </div>
    {/if}
  </Settings.Row>
</Settings.Group>
