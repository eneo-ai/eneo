import { untrack } from "svelte";
import type { Period } from "$lib/core/helpers/period";

const REMEMBERED_ANSWERS = 12;

const keyOf = (choice?: Period) => choice && Object.values(choice).join("/");

/**
 * One kind of figures for the period that is chosen, and for what is chosen along with it, such
 * as a page of a list. There are never any for another choice: they are cleared when it changes,
 * and an answer for it is left out, however late it comes.
 *
 * __NOTE__: Can only be created during component initialisation.
 */
export class PeriodFigures<Figures, Choice extends Period = Period> {
  /** Not set until the figures for the choice have been loaded. */
  value = $state.raw<Figures>();
  loading = $state(true);
  /** They could not be loaded. Stays while they are loaded again. */
  failed = $state(false);
  #load: (choice: Choice) => Promise<Figures>;
  #choice?: Choice;

  /** Nothing is loaded while there is no period. */
  constructor(getChoice: () => Choice | undefined, load: (choice: Choice) => Promise<Figures>) {
    this.#load = load;
    $effect(() => {
      const choice = getChoice();
      // The same one again, as when something else in the address changes.
      if (keyOf(choice) === keyOf(this.#choice)) return;
      this.#choice = choice;
      untrack(() => {
        this.value = undefined;
        this.failed = false;
        void this.show();
      });
    });
  }

  async show() {
    const choice = this.#choice;
    if (!choice) return;
    this.loading = true;
    try {
      const value = await this.#load(choice);
      if (this.#choice !== choice) return;
      this.value = value;
      this.failed = false;
    } catch (error) {
      console.error(error);
      if (this.#choice !== choice) return;
      this.failed = true;
    }
    this.loading = false;
  }
}

/**
 * Remembers the latest answers, so that a period that is chosen again has its figures at once.
 * They are as old as the answer that is kept, so the page has to say when they are from.
 */
export function remembered<Figures>(load: (period: Period) => Promise<Figures>) {
  let asked = 0;
  let answers: { question: number; period: Period; data: Figures; updated: number }[] = [];
  return async (period: Period) => {
    const known = () => answers.find((answer) => keyOf(answer.period) === keyOf(period));
    let answer = known();
    if (!answer) {
      // It is asked for again until an answer has come. One never replaces a newer one.
      const question = ++asked;
      const loaded = { question, period, data: await load(period), updated: Date.now() };
      const kept = known();
      answer = kept && kept.question > question ? kept : loaded;
    }
    const others = answers.filter((other) => keyOf(other.period) !== keyOf(period));
    answers = [answer, ...others].slice(0, REMEMBERED_ANSWERS);
    return answer;
  };
}

/** Asks again for those of the figures that could not be loaded, unless they are on their way. */
export function retryFailed(
  figures: Pick<PeriodFigures<unknown>, "failed" | "loading" | "show">[]
) {
  for (const one of figures) if (one.failed && !one.loading) void one.show();
}
