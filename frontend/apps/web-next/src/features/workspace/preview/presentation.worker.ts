import { getSlides, loadPresentation } from "@office-kit/pptx";
import { renderSlideToSvg } from "@office-kit/pptx-preview";
import { slideGeometry } from "./slide-areas";
import type { SlideResult } from "./use-slide-preview";

// Parse each version once outside the UI thread. Only the visible slide is painted.
let deck: ReturnType<typeof loadPresentation> | undefined;
self.onmessage = async ({ data }: MessageEvent<{ bytes?: ArrayBuffer; index: number }>) => {
  const { bytes, index } = data;
  try {
    if (bytes) {
      deck = loadPresentation(new Uint8Array(bytes), {
        limits: {
          maxEntries: 4096,
          maxTotalUncompressedBytes: 96 * 1024 * 1024,
          maxXmlPartBytes: 8 * 1024 * 1024,
          maxTotalXmlBytes: 32 * 1024 * 1024
        }
      });
    }
    const presentation = await deck;
    if (!presentation) throw new Error("Missing presentation");
    const slide = getSlides(presentation)[index];
    if (!slide) throw new Error("Missing slide");
    const svg = renderSlideToSvg(presentation, slide);
    const image = new Blob([svg], { type: "image/svg+xml" });
    if (image.size > 32 * 1024 * 1024) throw new Error("Slide exceeds preview limit");
    // Where the slots are is a help on top of the drawing: without it the
    // slide is still shown.
    let geometry: ReturnType<typeof slideGeometry> | undefined;
    try {
      geometry = slideGeometry(presentation, slide);
    } catch {
      geometry = undefined;
    }
    self.postMessage({ index, image, ...geometry } satisfies SlideResult);
  } catch {
    self.postMessage({ index, image: null } satisfies SlideResult);
  }
};
