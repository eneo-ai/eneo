import { createContext } from "$lib/core/context";
export * from "@eneo/eneo-js/chat/widget-sources";
export type WidgetMessageContext = {
  /** 0-based position of a cited id in the message's de-duplicated source list, or null. */
  referenceIndex: (citedId: string) => number | null;
  referenceAnchor: (index: number) => string;
  /** Expand the source list (if collapsed) and move focus to the given entry. */
  revealSource: (index: number) => void;
};

export const [getWidgetMessageContext, setWidgetMessageContext] =
  createContext<WidgetMessageContext>("Widget message");
