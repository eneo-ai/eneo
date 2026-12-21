import { cn } from "@/lib/utils";
import type { ReactNode } from "react";
import { Card } from "@astryxdesign/core/Card";

/**
 * A page's unsaved changes and their Save: what is said on the left, the
 * buttons on the right. A raised card that floats above the bottom of the
 * page panel, as wide as the page's own column, so Save ends where the page's
 * content does. Its frame and shadow set it apart from the content that
 * scrolls behind it (a strip with only a top edge read as the content being
 * cut off at its sides; a bar across the whole panel started beside the side
 * navigation). It clears the home indicator.
 *
 * Render it last in the page's column: it sticks within the element that
 * holds it. A page keeps its focused controls clear of it with a bottom
 * scroll margin (WCAG 2.4.11). On a window too short for a bar (a phone held
 * sideways leaves about 300 px) it does not stick: it would cover the field
 * that has the focus, and a fifth of the screen is its own.
 */
export function PageSaveBar({
  label,
  className,
  children
}: {
  /** Names the bar as a region, for a bar that comes and goes with the changes. */
  label?: string;
  className?: string;
  children: ReactNode;
}) {
  const region = label ? { role: "region", "aria-label": label } : {};
  return (
    <Card
      {...region}
      elevation="med"
      padding={3}
      className={cn(
        "sticky bottom-[max(1rem,env(safe-area-inset-bottom,0px))] z-20 [@media(height<31.25rem)]:static",
        className
      )}
    >
      <div className="flex flex-wrap items-center justify-between gap-3">{children}</div>
    </Card>
  );
}
