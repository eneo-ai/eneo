import type { CalendarDate } from "@internationalized/date";
import { untrack } from "svelte";

/** From the first to the last of its days, both included. */
export type Period = { start: CalendarDate; end: CalendarDate };

const REMEMBERED_PERIODS = 12;

/**
 * One kind of figures for the period that is chosen. They follow the period, and an answer for
 * another one is left out, however late it comes.
 *
 * __NOTE__: Can only be created during component initialisation.
 */
export class PeriodFigures<T> {
  /** While the figures for a new period are loaded, those for the period before it. */
  value = $state.raw<T>();
  loading = $state(true);
  /** They could not be loaded. Stays while they are loaded again. */
  failed = $state(false);
  #load: (period: Period) => Promise<T>;
  #period?: Period;
  // eslint-disable-next-line svelte/prefer-svelte-reactivity -- a cache, never rendered
  #answers = new Map<string, Promise<T>>();

  /** Nothing is loaded while there is no period. */
  constructor(getPeriod: () => Period | undefined, load: (period: Period) => Promise<T>) {
    this.#load = load;
    $effect(() => {
      this.#period = getPeriod();
      untrack(() => void this.show());
    });
  }

  /** Resolves when the figures for the period are there, or could not be loaded. */
  async show() {
    const period = this.#period;
    if (!period) return;
    const key = `${period.start}/${period.end}`;
    this.loading = true;
    try {
      const value = await this.#answer(key, period);
      if (this.#period !== period) return;
      this.value = value;
      this.failed = false;
    } catch (error) {
      console.error(error);
      this.#answers.delete(key);
      if (this.#period !== period) return;
      this.value = undefined;
      this.failed = true;
    }
    this.loading = false;
  }

  /** Remembers the answers for the latest periods, for when one of them is chosen again. */
  #answer(key: string, period: Period) {
    const answer = this.#answers.get(key) ?? this.#load(period);
    this.#answers.delete(key);
    this.#answers.set(key, answer);
    const [oldest] = this.#answers.keys();
    if (this.#answers.size > REMEMBERED_PERIODS) this.#answers.delete(oldest);
    return answer;
  }
}
