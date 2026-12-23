<!--
  "Test in Eneo": mounts the real loader script and an <eneo-widget> element on
  this very page, so the launcher, panel, focus handling and keyboard flow can
  be tried exactly as on a host site before the snippet goes anywhere.
-->
<script lang="ts">
  import { isWidgetPaused } from "@eneo/eneo-js/widgets/publication";
  import type { Eneo, Widget } from "@eneo/eneo-js";
  import { Button } from "$lib/components/ui/button/index.js";
  import { onDestroy, untrack } from "svelte";
  import { page } from "$app/state";
  import { toastError } from "$lib/core/errors";
  import { m } from "$lib/paraglide/messages";
  import { currentAppScheme } from "./appScheme";
  import { loaderUrl, type LoaderRelease } from "@eneo/eneo-js/widgets/snippet";

  type Props = {
    widget: Widget;
    eneo: Eneo;
  };

  let { widget, eneo }: Props = $props();

  let element = $state<HTMLElement | null>(null);
  let loading = $state(false);
  // A start that is still waiting for its token and loader when the editor
  // stops it or leaves the page must not mount anything afterwards: the
  // launcher would land on whatever page the admin navigated to, with the
  // removal control gone. Each start belongs to one generation; stop() and
  // destruction move on.
  let generation = 0;
  let destroyed = false;

  const active = $derived(element !== null);
  // No preview token is minted for a paused widget (the pause is the kill switch).
  const paused = $derived(isWidgetPaused(widget.status));
  // The loader build the widget page loaded; null when this installation has none.
  const release = $derived((page.data?.release ?? null) as LoaderRelease | null);

  function loadLoader(channel: string): Promise<void> {
    if (customElements.get("eneo-widget")) return Promise.resolve();
    return new Promise((resolve, reject) => {
      const script = document.createElement("script");
      script.src = loaderUrl(page.url.origin, channel);
      script.async = true;
      script.onload = () => resolve();
      script.onerror = () => reject(new Error("loader"));
      document.head.appendChild(script);
    });
  }

  async function start() {
    if (!release) return;
    const run = ++generation;
    loading = true;
    try {
      const [{ token }] = await Promise.all([
        eneo.widgets.previewToken({ id: widget.id }),
        loadLoader(release.channel)
      ]);
      if (destroyed || run !== generation) return;
      const mounted = document.createElement("eneo-widget");
      mounted.setAttribute("widget-id", widget.public_id);
      mounted.setAttribute("preview", token);
      mounted.setAttribute("position", widget.theme.position ?? "bottom-right");
      // Follow the admin's current Eneo theme unless the widget pins a scheme.
      const pinned = widget.theme.color_scheme;
      mounted.setAttribute(
        "color-scheme",
        pinned === "light" || pinned === "dark" ? pinned : currentAppScheme()
      );
      if (widget.language && widget.language !== "auto") {
        mounted.setAttribute("lang", widget.language);
      }
      // The launcher takes the widget's colours from the embed page itself.
      mounted.style.setProperty("--eneo-widget-radius", `${widget.theme.radius ?? 12}px`);
      document.body.appendChild(mounted);
      element = mounted;
      (mounted as HTMLElement & { openPanel?: () => void }).openPanel?.();
    } catch (error) {
      if (destroyed || run !== generation) return;
      toastError(error, m.widget_admin_live_test_failed());
    } finally {
      if (run === generation) loading = false;
    }
  }

  function stop() {
    generation++;
    loading = false;
    element?.remove();
    element = null;
  }

  // Pausing invalidates the preview token, so a test started before it could
  // only answer that the widget is unavailable: it ends with the pause.
  $effect(() => {
    if (paused) untrack(stop);
  });

  onDestroy(() => {
    destroyed = true;
    stop();
  });
</script>

<section
  aria-labelledby="widget-live-test-title"
  class="border-default bg-primary flex flex-col gap-3 rounded-xl border p-4"
>
  <h2 id="widget-live-test-title" class="text-base font-semibold">{m.widget_admin_live_test()}</h2>
  <p class="text-secondary text-sm">
    {m.widget_admin_live_test_description()}
    {m.widget_admin_preview_cost()}
  </p>
  {#if !release}
    <p class="bg-warning-dimmer text-warning-stronger rounded-lg px-3 py-2 text-sm">
      {m.widget_admin_snippet_not_built()}
    </p>
  {/if}
  {#if paused && !active}
    <p id="widget-live-test-paused" class="text-secondary text-sm">
      {m.widget_admin_live_test_paused()}
    </p>
  {/if}
  <div>
    {#if active}
      <Button variant="outline" onclick={stop}>{m.widget_admin_live_test_stop()}</Button>
    {:else}
      <Button
        onclick={start}
        disabled={loading || !release || paused}
        aria-describedby={paused ? "widget-live-test-paused" : undefined}
        >{m.widget_admin_live_test_start()}</Button
      >
    {/if}
  </div>
</section>
