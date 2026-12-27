import { getAppContext } from "$lib/core/AppContext";
import { lastDays, type Period } from "$lib/core/helpers/period";

// A date that is typed changes with every digit, so wait until it stands still.
const SETTLE_DELAY = 300; // ms

/**
 * The period that is chosen in a date picker. It begins as the last 30 days.
 *
 * __NOTE__: Can only be created during component initialisation.
 */
export class ChosenPeriod {
  /** Where the days are counted: the installation's time zone, as in the figures. */
  readonly timeZone = getAppContext().settings.default_timezone;
  /** What the date picker holds: also a date that is being typed, or only one of the two. */
  range = $state.raw<{ [Day in keyof Period]: Period[Day] | undefined }>(this.lastDays(30));
  /** What to show figures for. Another object only when the days are others. */
  value = $state.raw<Period>(this.lastDays(30));

  constructor(onchange?: () => void) {
    $effect(() => {
      const { start, end } = this.range;
      if (!start || !end || end.compare(start) < 0) return;
      const timer = setTimeout(() => {
        if (!start.compare(this.value.start) && !end.compare(this.value.end)) return;
        this.value = { start, end };
        onchange?.();
      }, SETTLE_DELAY);
      return () => clearTimeout(timer);
    });
  }

  lastDays(count: number): Period {
    return lastDays(count, this.timeZone);
  }

  /** For a choice that is made at once, such as one of the ready-made periods. */
  choose(period: Period) {
    this.range = period;
    this.value = period;
  }
}
