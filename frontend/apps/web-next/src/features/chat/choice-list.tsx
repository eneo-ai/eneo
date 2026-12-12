import { useListFocus } from "@astryxdesign/core/hooks";
import {
  createContext,
  useContext,
  type ComponentProps,
  type FocusEventHandler,
  type KeyboardEventHandler,
  type ReactNode
} from "react";
import { cn } from "@/lib/utils";

/** An option of a ChoiceGroup, as the composer's panels find the chosen one. */
export const CHOICE_OPTION_SELECTOR = "[data-choice-option]";

/** A full-width row of a choice list: 32 px with a mouse, 44 px on touch. */
export const CHOICE_ROW_CLASS =
  "hover:bg-ax-hover rounded-ax-element flex min-h-8 min-w-0 items-center gap-2 px-2 py-1.5 text-start text-[13px] pointer-coarse:min-h-11";

/** The group's arrow keys and tab stop, for its options: a group is not itself a control. */
const ChoiceKeys = createContext<{
  onKeyDown?: KeyboardEventHandler<HTMLElement>;
  onFocus?: FocusEventHandler<HTMLElement>;
}>({});

/**
 * A radio group whose arrow keys move focus and leave the choice alone: Enter,
 * Space or a click chooses. Astryx's RadioList holds native radios, which
 * choose as the arrows move, so walking the composer's model list switched the
 * chat's model at every row passed, and its rows have no place for a second
 * control (a row's info button). Astryx's `useListFocus` moves the focus here
 * and keeps the group one tab stop.
 */
export function ChoiceGroup({
  label,
  labelledBy,
  wraps = false,
  className,
  children
}: {
  /** Names the group, unless a visible heading does (`labelledBy`). */
  label?: string;
  labelledBy?: string;
  /** Options in rows that wrap: every arrow key moves, as in a toolbar. */
  wraps?: boolean;
  className?: string;
  children: ReactNode;
}) {
  const { listRef, handleKeyDown, handleFocus } = useListFocus<HTMLDivElement>({
    itemSelector: CHOICE_OPTION_SELECTOR,
    orientation: wraps ? "both" : "vertical",
    hasRovingTabIndex: true
  });
  return (
    <div
      ref={listRef}
      role="radiogroup"
      aria-label={labelledBy ? undefined : label}
      aria-labelledby={labelledBy}
      className={className}
    >
      <ChoiceKeys value={{ onKeyDown: handleKeyDown, onFocus: handleFocus }}>{children}</ChoiceKeys>
    </div>
  );
}

/** One option of a ChoiceGroup. The checked option is the group's tab stop unless `tabStop` says otherwise. */
export function ChoiceOption({
  value,
  checked,
  tabStop = checked,
  onChoose,
  className,
  children,
  ...button
}: {
  value: string;
  checked: boolean;
  /** Whether Tab stops here: one option of a group, the checked one or the one last focused. */
  tabStop?: boolean;
  onChoose: () => void;
} & Omit<
  ComponentProps<"button">,
  "value" | "type" | "role" | "onClick" | "tabIndex" | "onKeyDown" | "onFocus"
>) {
  const keys = useContext(ChoiceKeys);
  return (
    <button
      type="button"
      role="radio"
      data-choice-option=""
      aria-checked={checked}
      value={value}
      tabIndex={tabStop ? 0 : -1}
      onClick={onChoose}
      onKeyDown={keys.onKeyDown}
      onFocus={keys.onFocus}
      className={cn(
        // Inside the outline: the list's scroll box would cut one drawn outside the row.
        "focus-visible:outline-ring focus-visible:outline-2 focus-visible:-outline-offset-2",
        className
      )}
      {...button}
    >
      {children}
    </button>
  );
}
