import {
  getShapeBoundsResolved,
  getShapePlaceholderIdx,
  getSlideLayout,
  getSlideLayoutPlaceholders,
  getSlideMasterPartName,
  getSlideMasterPlaceholders,
  getSlideShapes,
  getSlideSize,
  isShapePlaceholder
} from "@office-kit/pptx";
import type { SlideArea } from "./use-slide-preview";

type Presentation = Parameters<typeof getSlideSize>[0];
type Slide = Parameters<typeof getSlideShapes>[0];
type Box = { x: number; y: number; w: number; h: number };

/** The master's placeholder a layout placeholder of `type` takes its box from. */
function masterKind(type: string | null): string {
  if (type === "title" || type === "ctrTitle") return "title";
  if (type === "dt" || type === "ftr" || type === "sldNum") return type;
  return "body";
}

/**
 * Where the slots of a slide are, read from the file itself: the slide's own
 * placeholders first, with what they inherit from the layout and the master,
 * then the layout's placeholders for slots the slide fills with something
 * else, as a table or a picture that took its placeholder's place. A slot is
 * a placeholder's index; one without an index is slot 0, the title.
 */
export function slideGeometry(
  presentation: Presentation,
  slide: Slide
): { ratio: number; areas: SlideArea[] } {
  const size = getSlideSize(presentation);
  if (!size || !(size.width > 0) || !(size.height > 0)) return { ratio: 16 / 9, areas: [] };
  const { width, height } = size;
  const areas = new Map<number, SlideArea>();
  function add(slot: number, box: Box | null) {
    if (!box || areas.has(slot) || !(box.w > 0) || !(box.h > 0)) return;
    // The part of the box that is on the slide.
    const left = Math.max(0, box.x / width);
    const top = Math.max(0, box.y / height);
    const right = Math.min(1, (box.x + box.w) / width);
    const bottom = Math.min(1, (box.y + box.h) / height);
    if (right <= left || bottom <= top) return;
    areas.set(slot, { slot, x: left, y: top, width: right - left, height: bottom - top });
  }
  for (const shape of getSlideShapes(slide)) {
    if (!isShapePlaceholder(shape)) continue;
    add(getShapePlaceholderIdx(shape) ?? 0, getShapeBoundsResolved(presentation, shape));
  }
  const layout = getSlideLayout(slide);
  if (layout) {
    const master = getSlideMasterPartName(layout);
    const inherited = master ? getSlideMasterPlaceholders(presentation, master) : [];
    for (const placeholder of getSlideLayoutPlaceholders(layout)) {
      // One without a box of its own sits where the master's placeholder of its kind does.
      const kind = masterKind(placeholder.type);
      add(
        placeholder.idx ?? 0,
        placeholder.bounds ?? inherited.find((other) => other.type === kind)?.bounds ?? null
      );
    }
  }
  return { ratio: width / height, areas: [...areas.values()] };
}
