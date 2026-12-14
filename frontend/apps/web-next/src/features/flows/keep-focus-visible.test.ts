// @vitest-environment jsdom
import { expect, it, vi } from "vitest";
import { reportResize } from "@/test/setup-dom";
import { keepFocusVisible } from "./keep-focus-visible";

it("reveals focus on resize without pulling a reader back when the conversation grows", () => {
  const viewport = document.createElement("main");
  const region = document.createElement("section");
  const input = document.createElement("textarea");
  viewport.append(region);
  region.append(input);
  document.body.append(viewport);
  Object.defineProperty(viewport, "clientHeight", { value: 700 });
  let height = 400;
  Object.defineProperty(region, "clientHeight", { get: () => height });
  input.scrollIntoView = vi.fn();
  const stop = keepFocusVisible(region, viewport);
  try {
    input.focus();
    height = 650;
    reportResize(region, { height });
    expect(input.scrollIntoView).not.toHaveBeenCalled();
    reportResize(viewport, { height: 320 });
    expect(input.scrollIntoView).toHaveBeenCalledTimes(1);
    // A transient full-height transcript must not make its off-screen field
    // look visible and pull the reader out of the middle of the history.
    vi.spyOn(input, "getBoundingClientRect").mockReturnValue(new DOMRect(0, 1800, 100, 44));
    height = 2000;
    reportResize(viewport, { height: 700 });
    height = 440;
    reportResize(region, { height });
    expect(input.scrollIntoView).toHaveBeenCalledTimes(1);
    vi.mocked(input.getBoundingClientRect).mockReturnValue(new DOMRect(0, -80, 100, 44));
    reportResize(viewport, { height: 440 });
    expect(input.scrollIntoView).toHaveBeenCalledTimes(1);
    input.blur();
    height = 280;
    reportResize(region, { height });
    expect(input.scrollIntoView).toHaveBeenCalledTimes(1);
  } finally {
    stop?.();
    viewport.remove();
  }
});

it("measures a scrolled chat from the visible part of its scrollport", () => {
  const viewport = document.createElement("main");
  const region = document.createElement("section");
  const input = document.createElement("textarea");
  viewport.append(region);
  region.append(input);
  document.body.append(viewport);
  let height = 400;
  Object.defineProperty(viewport, "clientHeight", { get: () => height });
  Object.defineProperty(region, "clientHeight", { value: 720 });
  vi.spyOn(viewport, "getBoundingClientRect").mockImplementation(
    () => new DOMRect(0, 60, 360, height)
  );
  vi.spyOn(region, "getBoundingClientRect").mockReturnValue(new DOMRect(0, -180, 360, 720));
  const field = vi
    .spyOn(input, "getBoundingClientRect")
    .mockReturnValue(new DOMRect(0, 390, 240, 40));
  input.scrollIntoView = vi.fn();
  const stop = keepFocusVisible(region, viewport);
  try {
    input.focus();
    height = 240;
    reportResize(viewport, { height });
    expect(input.scrollIntoView).toHaveBeenCalledTimes(1);

    // A notice pushes the section and the field down as the page shrinks.
    vi.mocked(region.getBoundingClientRect).mockReturnValue(new DOMRect(0, 60, 360, 720));
    height = 400;
    field.mockReturnValue(new DOMRect(0, 390, 240, 40));
    reportResize(viewport, { height });
    vi.mocked(input.scrollIntoView).mockClear();
    vi.mocked(region.getBoundingClientRect).mockReturnValue(new DOMRect(0, 260, 360, 720));
    height = 240;
    field.mockReturnValue(new DOMRect(0, 590, 240, 40));
    reportResize(viewport, { height });
    expect(input.scrollIntoView).toHaveBeenCalledTimes(1);

    // Scrolled past the answer inside the section, above the visible page.
    field.mockReturnValue(new DOMRect(0, 10, 240, 40));
    height = 230;
    reportResize(viewport, { height });
    expect(input.scrollIntoView).toHaveBeenCalledTimes(1);
  } finally {
    stop?.();
    viewport.remove();
  }
});
