/*
    Copyright (c) 2024 Sundsvalls Kommun
*/

import { lastDays } from "$lib/core/helpers/period";

export const load = async (event) => {
  const { eneo } = await event.parent();

  const { start, end } = lastDays(30);
  const dateRange = {
    startDate: start.toString(),
    // We add one day so the end day includes the whole day. otherwise this would be interpreted as 00:00
    endDate: end.add({ days: 1 }).toString()
  };

  // We pull the model list alongside the token stats so the per-row "estimated
  // cost" column can apply the current ratecard without a second round-trip.
  // The mapping is `model_id → { input_cost_per_token, output_cost_per_token }`,
  // built once on the page since both TokenOverviewTable and UserTokenTable
  // consume it.
  const [spaces, storageStats, tokenStats, models] = await Promise.all([
    eneo.usage.storage.listSpaces().then((s) => s.sort((a, b) => b.size - a.size)),
    eneo.usage.storage.getSummary(),
    eneo.usage.tokens.getSummary(dateRange),
    eneo.models.list()
  ]);

  return { spaces, storageStats, tokenStats, models };
};
