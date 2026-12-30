import {
  addSlide,
  createPresentation,
  findSlideLayout,
  getShapePlaceholderIdx,
  getSlideShapes,
  removeShape
} from "@office-kit/pptx";
import { expect, it } from "vitest";
import { slideGeometry } from "./slide-areas";

function contentSlide(size: "16:9" | "4:3") {
  const presentation = createPresentation({ size });
  const slide = addSlide(presentation, {
    layout: findSlideLayout(presentation, "Title and Content")!
  });
  return { presentation, slide };
}

it("reads where a slide's title and body are, as parts of the slide whatever its shape", () => {
  for (const [size, ratio] of [
    ["16:9", 16 / 9],
    ["4:3", 4 / 3]
  ] as const) {
    const { presentation, slide } = contentSlide(size);
    const geometry = slideGeometry(presentation, slide);
    expect(geometry.ratio).toBeCloseTo(ratio, 3);
    const slots = geometry.areas.map((area) => area.slot).sort();
    // The title has no index of its own in the file: it is slot 0.
    expect(slots.slice(0, 2)).toEqual([0, 1]);
    for (const area of geometry.areas) {
      expect(area.x).toBeGreaterThanOrEqual(0);
      expect(area.y).toBeGreaterThanOrEqual(0);
      expect(area.x + area.width).toBeLessThanOrEqual(1);
      expect(area.y + area.height).toBeLessThanOrEqual(1);
      expect(area.width * area.height).toBeGreaterThan(0);
    }
    const title = geometry.areas.find((area) => area.slot === 0)!;
    const body = geometry.areas.find((area) => area.slot === 1)!;
    expect(title.y).toBeLessThan(body.y);
  }
});

it("places a slot the slide fills with something else where its layout has the placeholder", () => {
  const { presentation, slide } = contentSlide("16:9");
  const before = slideGeometry(presentation, slide).areas.find((area) => area.slot === 1)!;
  // A table or a picture takes its placeholder's place on the slide.
  removeShape(getSlideShapes(slide).find((shape) => getShapePlaceholderIdx(shape) === 1)!);
  const after = slideGeometry(presentation, slide).areas.find((area) => area.slot === 1);
  expect(after).toEqual(before);
});
