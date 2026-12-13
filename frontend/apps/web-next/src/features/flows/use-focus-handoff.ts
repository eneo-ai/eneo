import { useLayoutEffect, useRef, type FocusEvent } from "react";

/**
 * Restore focus when the marked controls disappear or their key changes.
 * Leave focus alone if the user has already moved to another control.
 */
export function useFocusHandoff(
  removedOrKey: boolean | string,
  target: () => HTMLElement | null | undefined
) {
  const inside = useRef(false);
  useLayoutEffect(() => {
    if (removedOrKey === false || !inside.current) return;
    inside.current = false;
    const active = document.activeElement;
    if (!active || active === document.body || !active.isConnected) target()?.focus();
    // eslint-disable-next-line react-hooks/exhaustive-deps -- read the target only when the controls go away or are replaced
  }, [removedOrKey]);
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
      // A blur without a destination may come from removal or a click on
      // empty space. Wait for the DOM update to distinguish the two.
      const left = event.target;
      queueMicrotask(() => {
        if (left.isConnected) inside.current = false;
      });
    }
  };
}
