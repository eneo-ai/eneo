import { countDays, type Period } from "$lib/core/helpers/period";

/** Above how many tokens a person's use is medium or high: 50,000 and 500,000 in 30 days. */
export function usageThresholds(period: Period) {
  const share = Math.max(1, countDays(period)) / 30;
  return { high: Math.round(500_000 * share), medium: Math.round(50_000 * share) };
}
