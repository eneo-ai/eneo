import type { ReactNode } from "react";
import { CARD_HEADING_FILL, CARD_HEADING_TINT } from "@/components/composites/settings-rows";
import { Badge } from "@/components/ui/badge";
import { cn } from "@/lib/utils";
import type { BadgeVariant } from "./use-policy-draft";

/**
 * Shared shell for the governance policy sections (models, MCP, prompt): card
 * frame, icon tile, heading + status badge and divider, so the three sections
 * stay visually identical and there is a single place to evolve that layout.
 */
export function PolicySection({
  id,
  title,
  description,
  summary,
  summaryVariant,
  icon,
  children
}: {
  /** Stable key used to build the aria ids. */
  id: string;
  title: string;
  description: string;
  summary: string;
  summaryVariant: BadgeVariant;
  icon: ReactNode;
  children: ReactNode;
}) {
  return (
    <section
      aria-labelledby={`section-${id}-title`}
      aria-describedby={`section-${id}-summary`}
      className="bg-card overflow-hidden rounded-xl border"
    >
      <header className={cn("flex items-start gap-4 border-b p-4 sm:p-5", CARD_HEADING_TINT)}>
        <div
          className={cn(
            "bg-muted text-foreground flex size-10 shrink-0 items-center justify-center rounded-lg max-sm:hidden",
            CARD_HEADING_FILL
          )}
          aria-hidden="true"
        >
          {icon}
        </div>
        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-center gap-2">
            <h2 id={`section-${id}-title`} className="text-foreground text-base font-semibold">
              {title}
            </h2>
            <Badge id={`section-${id}-summary`} variant={summaryVariant}>
              {summary}
            </Badge>
          </div>
          <p className="text-muted-foreground mt-1 text-sm">{description}</p>
        </div>
      </header>
      <div className="space-y-4 p-4 sm:p-5">{children}</div>
    </section>
  );
}
