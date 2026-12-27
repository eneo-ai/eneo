/*
    Copyright (c) 2024 Sundsvalls Kommun
*/

import { parseDate } from "@internationalized/date";
import type { Assistant } from "@eneo/eneo-js";
import { lastDays } from "$lib/core/helpers/period";

export const load = async (event) => {
  const { eneo, settings } = await event.parent();

  event.depends("insights:assistant");

  const id = event.params.assistantId;
  const searchParams = event.url.searchParams;
  const defaults = lastDays(30, settings.default_timezone);

  const fromQuery = searchParams.get("from");
  const toQuery = searchParams.get("to");
  const followupsQuery = searchParams.get("followups");

  const includeFollowups = followupsQuery === null ? true : followupsQuery === "true";

  const start = (() => {
    if (!fromQuery) return defaults.start;
    try {
      return parseDate(fromQuery);
    } catch {
      return defaults.start;
    }
  })();

  const end = (() => {
    if (!toQuery) return defaults.end;
    try {
      return parseDate(toQuery);
    } catch {
      return defaults.end;
    }
  })();

  const assistant: Assistant = await eneo.assistants.get({ id });

  return {
    assistant,
    timeframe: {
      start,
      end
    },
    includeFollowups
  };
};
