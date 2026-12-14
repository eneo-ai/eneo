import { cn } from "@/lib/utils";

/**
 * The reasoning level as a gauge whose needle turns with the level: to the
 * left of straight up for less effort, to the right for more (the angle comes
 * from `reasoningNeedleAngle`). Without an angle there is no needle: no level
 * is sent, and the model reasons as it does on its own. The picture repeats
 * the level's text beside it, so it is hidden from assistive technology.
 */
export function ReasoningGauge({
  angle,
  className
}: {
  /** Degrees from straight up; null for no needle. */
  angle: number | null;
  className?: string;
}) {
  return (
    <svg
      aria-hidden="true"
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth={2}
      strokeLinecap="round"
      strokeLinejoin="round"
      className={cn("size-[15px] shrink-0", className)}
    >
      <path d="M3.34 19a10 10 0 1 1 17.32 0" />
      {/* The needle's hub, which stays when the needle is gone. */}
      <path d="M12 14h.01" />
      <path
        data-needle=""
        d="M12 14V8.34"
        // An SVG shape turns about the view box's origin unless told otherwise: the hub is the pivot.
        style={{ transform: `rotate(${angle ?? 0}deg)`, transformOrigin: "12px 14px" }}
        className={cn(
          "transition-[transform,opacity] duration-(--duration-medium) ease-[cubic-bezier(0.22,1,0.36,1)]",
          angle === null && "opacity-0"
        )}
      />
    </svg>
  );
}
