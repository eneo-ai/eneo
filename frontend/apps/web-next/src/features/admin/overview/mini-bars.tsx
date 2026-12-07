import { cn } from "@/lib/utils";

export type MiniBar = {
  key: string;
  /** Under the bar, short: "mån", "3 nov." */
  label: string;
  /** Read out with the value: the whole day or period. */
  name: string;
  value: number;
};

/**
 * A handful of vertical bars, each with its value above and a short label
 * below: a week of days, four weeks. For a screen reader it is a list whose
 * items read "name: value"; the drawing repeats those and is decorative. The
 * tallest bar fills the height, so the bars compare with each other, not with
 * a scale.
 */
export function MiniBars({
  label,
  bars,
  formatValue
}: {
  /** What the bars show, as the list's name. */
  label: string;
  bars: MiniBar[];
  formatValue: (value: number) => string;
}) {
  const max = Math.max(1, ...bars.map((bar) => bar.value));
  return (
    <ol aria-label={label} className="flex h-28 gap-2">
      {bars.map((bar) => (
        <li key={bar.key} className="flex min-w-0 flex-1 flex-col items-center gap-1">
          <span className="sr-only">{`${bar.name}: ${formatValue(bar.value)}`}</span>
          <span aria-hidden="true" className="text-xs tabular-nums">
            {formatValue(bar.value)}
          </span>
          <span aria-hidden="true" className="flex w-full flex-1 items-end justify-center">
            <span
              className={cn(
                "rounded-ax-inner min-h-0.5 w-full max-w-12",
                // A period with nothing keeps its place as a line on the baseline.
                bar.value > 0 ? "bg-ax-accent" : "bg-ax-border-strong"
              )}
              style={{ height: `${(bar.value / max) * 100}%` }}
            />
          </span>
          <span aria-hidden="true" className="text-ax-text-secondary max-w-full truncate text-xs">
            {bar.label}
          </span>
        </li>
      ))}
    </ol>
  );
}
