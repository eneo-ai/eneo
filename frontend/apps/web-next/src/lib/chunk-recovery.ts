const RELOAD_ATTEMPTED = "eneo:chunk-reload-attempted";

const handled = new WeakSet<object>();

/** Claim only the import failure a feature has caught and can present in place. */
export function handleChunkFailure(error: unknown) {
  if (typeof error === "object" && error !== null) handled.add(error);
}

/** One automatic recovery per tab, shared by route, boot and feature imports. */
export function installChunkRecovery(): () => void {
  let installed = true;
  const reload = () => {
    // Offline the chunk is out of reach, not removed: a reload would swap the
    // page, and what is unsaved on it, for the browser's offline page.
    if (!navigator.onLine) return;
    try {
      if (sessionStorage.getItem(RELOAD_ATTEMPTED)) return;
      // Persist before reload: it can be cancelled by an unsaved-edit guard.
      sessionStorage.setItem(RELOAD_ATTEMPTED, "1");
    } catch {
      // Without a durable budget, another document could repeat the reload forever.
      return;
    }
    window.location.reload();
  };

  function recover(event: Event) {
    if (!navigator.onLine) return;
    // Vite dispatches before rejecting the import with the same error.
    // Leave the rejection intact and let its catch run before reloading.
    const { payload } = event as Event & { payload: object };
    setTimeout(() => {
      if (installed && !handled.has(payload)) reload();
    }, 0);
  }

  window.addEventListener("vite:preloadError", recover);
  return () => {
    installed = false;
    window.removeEventListener("vite:preloadError", recover);
  };
}
