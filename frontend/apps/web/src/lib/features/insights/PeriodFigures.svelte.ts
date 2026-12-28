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

  /** Resolves when the figures for the choice are there, or could not be loaded. */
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
 * They are as old as the first answer for it, so this is for a page that says when they are from.
 */
export function remembered<Figures>(load: (period: Period) => Promise<Figures>) {
  let answers: { key?: string; figures: Figures }[] = [];
  return async (period: Period) => {
    const key = keyOf(period);
    const known = () => answers.find((answer) => answer.key === key);
    const loaded = known() ?? { key, figures: await load(period) };
    // It is asked for again until an answer has come. The first one that does is kept.
    const answer = known() ?? loaded;
    answers = [answer, ...answers.filter((other) => other !== answer)].slice(0, REMEMBERED_ANSWERS);
    return answer.figures;
  };
}

/** Asks again for those of the figures that could not be loaded, unless they are on their way. */
export async function retryFailed(
  figures: Pick<PeriodFigures<unknown>, "failed" | "loading" | "show">[]
) {
  const again = figures.filter(({ failed, loading }) => failed && !loading);
  await Promise.all(again.map((one) => one.show()));
}
