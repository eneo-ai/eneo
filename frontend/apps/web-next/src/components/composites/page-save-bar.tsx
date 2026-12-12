import { useSyncExternalStore, type ReactNode } from "react";
import { createPortal } from "react-dom";
import { cn } from "@/lib/utils";
import { PAGE_COLUMN } from "./page-frame";

const neverChanges = () => () => {};

/** The app shell's page panel, which pages scroll in; null where no shell is mounted. */
function usePagePanel(): HTMLElement | null {
  return useSyncExternalStore(neverChanges, () => document.getElementById("main-content"));
}

const ROW = "flex flex-wrap items-center justify-between gap-3";

/**
 * A page's unsaved changes and their Save: what is said on the left, the
 * buttons on the right. It sticks to the bottom of the page panel across the
 * panel's whole width, as the panel's last child (a portal), so it reads as
 * the page's own edge and not as a strip as wide as the form. Its content
 * keeps to the pages' shared column (the frames' inset and `PAGE_COLUMN`),
 * on the same left edge as the page. It sits above the home indicator and
 * the panel scrolls clear of it.
 *
 * It leaves the place it is rendered in: a submit button in it names its
 * form (`form`), and a page keeps its focused controls clear of it with a
 * bottom scroll margin (WCAG 2.4.11). On a window too short for a bar (a
 * phone held sideways leaves about 300 px) it does not stick: it would cover
 * the field that has the focus, and a fifth of the screen is its own.
 *
 * `inPlace` keeps it where it is rendered, as wide as what is around it: in
 * a dialog, which scrolls on its own. So does a render without the app shell.
 */
export function PageSaveBar({
  label,
  inPlace = false,
  children
}: {
  /** Names the bar as a region, for a bar that comes and goes with the changes. */
  label?: string;
  inPlace?: boolean;
  children: ReactNode;
}) {
  const panel = usePagePanel();
  const region = label ? { role: "region", "aria-label": label } : {};
  if (inPlace || !panel) {
    return (
      <div
        {...region}
        className={cn(
          ROW,
          "bg-background sticky bottom-0 border-t py-3 [@media(height<31.25rem)]:static"
        )}
      >
        {children}
      </div>
    );
  }
  return createPortal(
    <div
      {...region}
      className="bg-background wide:px-6 sticky bottom-0 z-20 border-t px-4 pt-3 pb-[max(0.75rem,env(safe-area-inset-bottom,0px))] shadow-lg [@media(height<31.25rem)]:static"
    >
      <div className={cn(PAGE_COLUMN, ROW)}>{children}</div>
    </div>,
    panel
  );
}
