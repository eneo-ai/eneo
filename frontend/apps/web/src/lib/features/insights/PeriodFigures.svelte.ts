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
  /** For when an earlier choice is made again. The latest comes first. */
  #answers: { key?: string; answer: Promise<Figures> }[] = [];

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
      const value = await this.#answer(choice);
      if (this.#choice !== choice) return;
      this.value = value;
      this.failed = false;
    } catch (error) {
      console.error(error);
      this.#forget(choice);
      if (this.#choice !== choice) return;
      this.failed = true;
    }
    this.loading = false;
  }

  #answer(choice: Choice) {
    const key = keyOf(choice);
    const answer =
      this.#answers.find((remembered) => remembered.key === key)?.answer ?? this.#load(choice);
    this.#forget(choice);
    this.#answers = [{ key, answer }, ...this.#answers].slice(0, REMEMBERED_ANSWERS);
    return answer;
  }

  #forget(choice: Choice) {
    const key = keyOf(choice);
    this.#answers = this.#answers.filter((remembered) => remembered.key !== key);
  }
}

/** Asks again for those of the figures that could not be loaded. */
export async function retryFailed(figures: Pick<PeriodFigures<unknown>, "failed" | "show">[]) {
  await Promise.all(figures.filter(({ failed }) => failed).map((one) => one.show()));
}
