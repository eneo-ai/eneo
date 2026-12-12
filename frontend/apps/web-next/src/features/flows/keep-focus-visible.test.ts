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
    input.blur();
    height = 280;
    reportResize(region, { height });
    expect(input.scrollIntoView).toHaveBeenCalledTimes(1);
  } finally {
    stop?.();
    viewport.remove();
  }
});
