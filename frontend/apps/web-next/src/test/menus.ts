import { act, fireEvent, waitFor } from "@testing-library/react";
import { expect, onTestFinished } from "vitest";

type PointerType = "touch" | "mouse";

/**
 * jsdom has no PointerEvent, so a pointer event is a MouseEvent with its name,
 * the button and the pointer type a library reads.
 */
function pointerEvent(type: "pointerdown" | "pointermove" | "pointerup", pointerType: PointerType) {
  const event = new MouseEvent(type, { bubbles: true, cancelable: true, button: 0 });
  Object.defineProperty(event, "pointerType", { value: pointerType });
  return event;
}

/**
 * Presses and releases `element` as a finger (or a mouse) does. The click
 * carries detail 1: Astryx reads a click with detail 0 as keyboard or
 * assistive-technology activation, which takes another path.
 */
export function tap(element: HTMLElement, pointerType: PointerType = "touch") {
  fireEvent(element, pointerEvent("pointerdown", pointerType));
  fireEvent(element, pointerEvent("pointerup", pointerType));
  fireEvent.click(element, { detail: 1 });
}

/**
 * A finger that stays down, one pointer event at a time, for what `tap` cannot
 * show: a press that slides off a row before it lifts. jsdom lays nothing out,
 * so Astryx takes the element an event is fired at for the one under the finger.
 * No click follows a lift: the browser sends none after a slide, and after a
 * lift in place the test fires its own.
 */
export const finger = {
  press: (element: Element) => fireEvent(element, pointerEvent("pointerdown", "touch")),
  slideTo: (element: Element) => fireEvent(element, pointerEvent("pointermove", "touch")),
  lift: (element: Element) => fireEvent(element, pointerEvent("pointerup", "touch"))
};

/**
 * Opens the menu of `button` as a finger does and returns it. Astryx opens a
 * menu as it is pressed, as the browser's own select does, and runs nothing
 * until a row is picked: the helper checks that the lift where the finger
 * pressed leaves the menu open with no row picked (2.5.2: an action runs on
 * release, and a finger that never reached a row runs none), and that the menu
 * itself has focus. A pointer open highlights no item, unlike a keyboard open,
 * which focuses the first one.
 */
export async function openMenuByTouch(button: HTMLElement, pointerType: PointerType = "touch") {
  const id = button.getAttribute("aria-controls") ?? "";
  // Astryx mounts the menu a render after its button. Opened before that, the menu
  // opens but never takes focus; a person cannot press that fast, a test can.
  await waitFor(() => expect(document.getElementById(id)).not.toBeNull());
  fireEvent(button, pointerEvent("pointerdown", pointerType));
  fireEvent(button, pointerEvent("pointerup", pointerType));
  fireEvent.click(button, { detail: 1 });
  await waitFor(() => expect(button.getAttribute("aria-expanded")).toBe("true"));
  // Astryx focuses the opened menu in an animation frame after the open, the next one
  // or, after a layout change or a remount, a later one. Waiting for that focus itself,
  // not for a frame count or a wall-clock timeout, keeps a loaded runner from failing it.
  await menuFocus(id);
  const menu = document.getElementById(id)!;
  expect(document.activeElement).toBe(menu);
  expect(button.getAttribute("aria-expanded")).toBe("true");
  return menu;
}

/**
 * Resolves once the element with `id` has focus: at once, or on its focusin. A menu
 * that never gets focus fails at the test's timeout; the wait then ends with the test,
 * so its listener and its act() scope do not outlive it into the next test.
 */
export function menuFocus(id: string): Promise<void> {
  return act(
    () =>
      new Promise<void>((resolve) => {
        const focused = () => document.activeElement?.id === id;
        if (focused()) return resolve();
        const done = () => {
          document.removeEventListener("focusin", onFocus, true);
          resolve();
        };
        const onFocus = () => {
          if (focused()) done();
        };
        document.addEventListener("focusin", onFocus, true);
        onTestFinished(done);
      })
  );
}
