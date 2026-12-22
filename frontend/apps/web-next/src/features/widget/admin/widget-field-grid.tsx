import type { ReactNode } from "react";

const columns = {
  pair: "sm:grid-cols-2",
  footerLink: "sm:grid-cols-[minmax(0,3fr)_minmax(0,2fr)]",
  policy: "md:grid-cols-3"
};

/**
 * Astryx groups each label and its description above the control and its
 * validation message. Share those two rows so wrapped text only moves the
 * controls together, and an error stays below the control it belongs to.
 */
export function WidgetFieldGrid({
  children,
  layout = "pair"
}: {
  children: ReactNode;
  layout?: keyof typeof columns;
}) {
  return (
    <div
      className={`grid grid-cols-1 gap-6 ${columns[layout]} [&_.astryx-field]:row-span-2 [&_.astryx-field]:grid [&_.astryx-field]:grid-rows-subgrid`}
    >
      {children}
    </div>
  );
}
