import { useLayoutEffect, useRef, type FocusEvent } from "react";

/**
 * Hands focus to `target` when the controls these handlers are on go away
 * (`gone` turns true) while one of them has focus: a newer version of the
 * flow can take them away with nothing clicked, and focus would be left on
 * the page. Focus that has moved on, or a control that stays, is left alone.
 */
export function useFocusHandoff(gone: boolean, target: () => HTMLElement | null | undefined) {
  // Whether focus was last inside: a control taken away sends no blur that names where focus went.
  const inside = useRef(false);
  useLayoutEffect(() => {
    if (!gone || !inside.current) return;
    inside.current = false;
    const active = document.activeElement;
    if (!active || active === document.body || !active.isConnected) target()?.focus();
    // eslint-disable-next-line react-hooks/exhaustive-deps -- only the change of `gone` counts; `target` is read then
  }, [gone]);
  return {
    onFocus: () => {
      inside.current = true;
    },
    onBlur: (event: FocusEvent<HTMLElement>) => {
      const next = event.relatedTarget;
      if (next) {
        if (!event.currentTarget.contains(next)) inside.current = false;
        return;
      }
      // Focus went nowhere: the author clicked empty space, or the control was
      // taken away (some browsers blur it then). Only a control still there
      // was left; a removed one is the handoff's, which has run by then.
      const left = event.target;
      queueMicrotask(() => {
        if (left.isConnected) inside.current = false;
      });
    }
  };
}
