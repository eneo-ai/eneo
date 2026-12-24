import type { App, AppRunSparse } from "@eneo/eneo-js";
import { untrack } from "svelte";
import { getEneo } from "$lib/core/Eneo";
import { getEneoSocket } from "$lib/core/EneoSocket";

/**
 * The runs of one app. They are read one time at a time, so an answer never replaces a newer one.
 */
class AppRunList {
  /** Not set until the runs have been read. */
  runs = $state.raw<AppRunSparse[]>();
  reading = $state(false);
  /** The runs that were read before that stay, but may no longer be all of them. */
  failed = $state(false);
  #list: () => Promise<AppRunSparse[]>;
  #changed = false;
  #deleted = new Set<string>();

  constructor(list: () => Promise<AppRunSparse[]>) {
    this.#list = list;
  }

  async read() {
    if (this.reading) {
      this.#changed = true;
      return;
    }
    this.reading = true;
    do {
      this.#changed = false;
      try {
        const runs = await this.#list();
        this.runs = runs.filter(({ id }) => !this.#deleted.has(id));
        this.failed = false;
      } catch (error) {
        console.error(error);
        this.failed = true;
      }
    } while (this.#changed);
    this.reading = false;
  }

  /** The app has been left. An answer that is still to come is the last. */
  leave() {
    this.#changed = false;
  }

  /** Leaves out a deleted run, also from an answer that was asked for before that. */
  remove({ id }: { id: string }) {
    this.#deleted.add(id);
    this.runs = this.runs?.filter((run) => run.id !== id);
  }
}

/**
 * The runs of the app that is open, kept up to date over the socket. The page stays when another
 * app is opened, so each app gets a list of its own.
 *
 * They are not part of the page's `load`: that also runs on the server, which sends the page
 * without waiting for them, and where nothing would handle a failure.
 *
 * __NOTE__: Can only be called during component initialisation.
 */
export function createAppRunList(getApp: () => App) {
  const eneo = getEneo();
  const { subscribe } = getEneoSocket();

  const appId = $derived(getApp().id);
  const list = $derived.by(() => {
    const app = { id: appId };
    return new AppRunList(() => eneo.apps.runs.list({ app }));
  });

  $effect(() => {
    const id = appId;
    const current = list;
    untrack(() => void current.read());
    const unsubscribe = subscribe("app_run_updates", (update) => {
      if (update.app_id === id) void current.read();
    });
    return () => {
      unsubscribe();
      current.leave();
    };
  });

  return {
    /** Not set until they have been read. */
    get runs() {
      return list.runs;
    },
    /** They could not be read the last time. Those from before stay. */
    get failed() {
      return list.failed;
    },
    get reading() {
      return list.reading;
    },
    retry: () => list.read(),
    remove: (run: { id: string }) => list.remove(run)
  };
}
