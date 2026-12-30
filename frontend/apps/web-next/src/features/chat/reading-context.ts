import { createContext } from "react";

/**
 * Whether the reader is back in the conversation, reading, rather than at the composer:
 * from scrolling up in it until they write or a question is sent (`ConversationLayout`).
 * A phone's composer is one row meanwhile.
 */
export const ReadingContext = createContext<{ isReading: boolean; stopReading: () => void }>({
  isReading: false,
  stopReading: () => {}
});
