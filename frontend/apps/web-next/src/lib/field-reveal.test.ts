// @vitest-environment jsdom
import { afterEach, describe, expect, it, vi } from "vitest";
import { setViewport } from "@/test/setup-dom";
import { isInScrollPadding, keepFieldsClearOfBars } from "./field-reveal";

const port = { top: 0, bottom: 300 };
const bars = { top: 56, bottom: 72 };

describe("isInScrollPadding", () => {
  it("finds a field under the page bar or the docked actions", () => {
    expect(isInScrollPadding({ top: 0, bottom: 23 }, port, bars)).toBe(true);
    expect(isInScrollPadding({ top: 40, bottom: 63 }, port, bars)).toBe(true);
    expect(isInScrollPadding({ top: 270, bottom: 293 }, port, bars)).toBe(true);
  });

  it("leaves a field between the bars, and one too tall to fit there", () => {
    expect(isInScrollPadding({ top: 56, bottom: 79 }, port, bars)).toBe(false);
    expect(isInScrollPadding({ top: 205, bottom: 228 }, port, bars)).toBe(false);
    expect(isInScrollPadding({ top: 0, bottom: 200 }, port, bars)).toBe(false);
  });
});

describe("keepFieldsClearOfBars", () => {
  let stop: (() => void) | undefined;
  afterEach(() => {
    stop?.();
    document.body.replaceChildren();
    vi.restoreAllMocks();
  });

  /** A scrolling panel with a 56 px page bar, holding a field at `top`. */
  function fieldAt(top: number) {
    const panel = document.createElement("div");
    panel.style.overflowY = "auto";
    Object.defineProperty(panel, "scrollHeight", { value: 900 });
    Object.defineProperty(panel, "clientHeight", { value: 300 });
    vi.spyOn(panel, "getBoundingClientRect").mockReturnValue(new DOMRect(0, 0, 390, 300));
    const field = document.createElement("input");
    vi.spyOn(field, "getBoundingClientRect").mockReturnValue(new DOMRect(25, top, 340, 23));
    field.scrollIntoView = vi.fn();
    const computed = getComputedStyle;
    vi.spyOn(window, "getComputedStyle").mockImplementation((element, pseudo) => {
      const style = computed(element, pseudo);
      if (element !== panel) return style;
      return Object.assign(Object.create(style), {
        overflowY: "auto",
        scrollPaddingTop: "56px",
        scrollPaddingBottom: "auto"
      });
    });
    panel.append(field);
    document.body.append(panel);
    return field;
  }

  it("brings a field Astryx left under the page bar back below it, on touch", () => {
    setViewport("phone");
    stop = keepFieldsClearOfBars();
    const field = fieldAt(0);

    field.focus();

    expect(field.scrollIntoView).toHaveBeenCalledWith({ block: "nearest", inline: "nearest" });
  });

  it("leaves a field that is in view, and every field under a mouse", () => {
    setViewport("phone");
    stop = keepFieldsClearOfBars();
    const shown = fieldAt(120);
    shown.focus();
    expect(shown.scrollIntoView).not.toHaveBeenCalled();

    setViewport("desktop");
    const hidden = fieldAt(0);
    hidden.focus();
    expect(hidden.scrollIntoView).not.toHaveBeenCalled();
  });

  it.each([
    { holder: "a dialog", wrap: () => document.createElement("dialog") },
    {
      holder: "a popover",
      wrap: () => {
        const layer = document.createElement("div");
        layer.setAttribute("popover", "manual");
        return layer;
      }
    },
    {
      holder: "a bar stuck to the top",
      wrap: () => {
        const bar = document.createElement("div");
        bar.style.position = "sticky";
        bar.style.top = "0px";
        return bar;
      }
    },
    {
      holder: "a fixed bar",
      wrap: () => {
        const bar = document.createElement("div");
        bar.style.position = "fixed";
        return bar;
      }
    }
  ])("leaves a field in $holder, which scrolling the page does not move", ({ wrap }) => {
    setViewport("phone");
    stop = keepFieldsClearOfBars();
    const field = fieldAt(0);
    const holder = wrap();
    field.replaceWith(holder);
    holder.append(field);

    field.focus();

    expect(field.scrollIntoView).not.toHaveBeenCalled();
  });

  it("still moves a field in a column pinned sideways, which the page scrolls past its bar", () => {
    setViewport("phone");
    stop = keepFieldsClearOfBars();
    const field = fieldAt(0);
    const cell = document.createElement("div");
    cell.style.position = "sticky";
    cell.style.left = "0px";
    field.replaceWith(cell);
    cell.append(field);

    field.focus();

    expect(field.scrollIntoView).toHaveBeenCalled();
  });
});
