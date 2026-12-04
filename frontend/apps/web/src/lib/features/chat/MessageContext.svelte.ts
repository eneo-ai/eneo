import { createContext } from "$lib/core/context";
import { messageDocuments } from "@eneo/eneo-js/chat/reference-documents";
import type { ConversationMessage } from "@eneo/eneo-js";

type MessageState = {
  current: () => ConversationMessage;
  isLoading: () => boolean;
  isLast: () => boolean;
};

function withCitations(state: MessageState) {
  const citations = $derived(messageDocuments(state.current()));
  return {
    ...state,
    get citations() {
      return citations;
    }
  };
}

const [getMessageContext, provideMessage] =
  createContext<ReturnType<typeof withCitations>>("messageContext");
export { getMessageContext };
export function setMessageContext(state: MessageState) {
  provideMessage(withCitations(state));
}
