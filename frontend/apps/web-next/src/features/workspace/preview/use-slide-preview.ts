import { useEffect, useMemo, useRef, useState } from "react";

/**
 * Where a slot of a slide is drawn: its placeholder's box, as fractions of
 * the slide's width and height from its top left corner.
 */
export type SlideArea = { slot: number; x: number; y: number; width: number; height: number };

/** What the worker answers with for one slide. */
export type SlideResult = {
  index: number;
  image: Blob | null;
  /** The slide's width over its height. */
  ratio?: number;
  areas?: SlideArea[];
};

export type SlidePreview = {
  url: string;
  ratio: number;
  areas: SlideArea[];
  /** The drawing is of the version before: the new one is still being drawn. */
  stale: boolean;
};

type Drawn = { url: string | null; ratio: number; areas: SlideArea[] };

// Keep Office markup out of the page. SVGs loaded by an image element cannot
// run scripts or fetch linked resources. A drawing's URL is revoked when the
// next one takes its place, and when the view goes.
/**
 * The drawing of one slide: undefined while there is nothing to show yet,
 * null when the slide cannot be drawn. When a new version of the file
 * arrives, the same slide of the version before stays on show, marked
 * `stale`, until the new drawing is ready, so the view does not blink or
 * jump under the reader while their edits are saved.
 */
export function useSlidePreview(
  bytes: ArrayBuffer,
  index: number
): SlidePreview | null | undefined {
  const renderer = useRef<Worker | null>(null);
  const request = useMemo(() => ({ bytes, index }), [bytes, index]);
  const [result, setResult] = useState<({ request: typeof request } & Drawn) | null>(null);
  const live = useRef<string | null>(null);

  useEffect(() => {
    let worker: Worker;
    try {
      worker = new Worker(new URL("./presentation.worker.ts", import.meta.url), { type: "module" });
    } catch {
      return;
    }
    renderer.current = worker;
    return () => {
      worker.terminate();
      renderer.current = null;
    };
  }, [bytes]);

  useEffect(
    () => () => {
      if (live.current) URL.revokeObjectURL(live.current);
      live.current = null;
    },
    []
  );

  const sent = useRef<Worker | null>(null);
  useEffect(() => {
    const worker = renderer.current;
    function show(drawn: Drawn) {
      if (live.current) URL.revokeObjectURL(live.current);
      live.current = drawn.url;
      setResult({ request, ...drawn });
    }
    function failed() {
      worker?.terminate();
      renderer.current = null;
      show({ url: null, ratio: 16 / 9, areas: [] });
    }
    const timer = window.setTimeout(failed, worker ? 15000 : 0);
    if (worker) {
      worker.onerror = failed;
      worker.onmessage = ({ data }: MessageEvent<SlideResult>) => {
        if (data.index !== index) return;
        window.clearTimeout(timer);
        worker.onmessage = null;
        show({
          url: data.image ? URL.createObjectURL(data.image) : null,
          ratio: data.ratio && data.ratio > 0 ? data.ratio : 16 / 9,
          areas: data.areas ?? []
        });
      };
      worker.postMessage(sent.current === worker ? { index } : { index, bytes });
      sent.current = worker;
    }
    return () => {
      window.clearTimeout(timer);
      if (worker) {
        worker.onerror = null;
        worker.onmessage = null;
      }
    };
  }, [bytes, index, request]);

  if (!result) return undefined;
  const current = result.request === request;
  if (!current && result.request.index !== index) return undefined;
  // A slide that could not be drawn stays so while its next version is tried:
  // the list of its parts is not swapped for a loading state and back.
  if (!result.url) return null;
  return { url: result.url, ratio: result.ratio, areas: result.areas, stale: !current };
}
