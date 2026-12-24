import { EneoError } from "@eneo/eneo-js";
import { m } from "$lib/paraglide/messages";

const QUERY_ERROR_CODE = 9003;
/** Why the provider refused: the question is more than the model takes in. */
const CONTEXT_WINDOW_REASON = "provider_context_window_exceeded";

type ContextErrorInfo = {
  used?: number;
  limit?: number;
};

export function isConversationSubmitDisabled(state: {
  /** A conversation request is streaming. */
  isLoading: boolean;
  /**
   * A send has started but the conversation request has not been issued yet
   * (for example while a queued model switch settles). Without this, a second
   * Enter in that window would start an overlapping request that hides the
   * first one's message.
   */
  sendPending: boolean;
  hasContent: boolean;
  hasCompletionModel: boolean;
  estimatedExceedsContext: boolean;
}): boolean {
  // The estimate is advisory. Only the provider can authoritatively reject
  // the final payload after all model-specific tokenization has been applied.
  // Attachments still uploading do not block either: the message is sent as
  // soon as they finish, and it waits as a pending message meanwhile.
  return state.isLoading || state.sendPending || !state.hasContent || !state.hasCompletionModel;
}

export function getContextErrorInfo(error: unknown): ContextErrorInfo | null {
  if (error instanceof EneoError) {
    const details = error.response?.details;
    const used = details?.tokens_used;
    const limit = details?.token_limit;
    if (error.code === QUERY_ERROR_CODE || error.response?.code === CONTEXT_WINDOW_REASON) {
      return {
        used: typeof used === "number" ? used : undefined,
        limit: typeof limit === "number" ? limit : undefined
      };
    }
  }

  const message = error instanceof Error ? error.message : String(error);
  const lower = message.toLowerCase();
  const isContextError =
    lower.includes("context window") ||
    lower.includes("context length") ||
    lower.includes("maximum context") ||
    lower.includes("too many tokens") ||
    lower.includes("tokens used") ||
    lower.includes("too long");
  if (!isContextError) return null;

  const match = message.match(/(\d[\d,]*)\s*tokens?\s*used.*?limit\s*(?:is\s*)?(\d[\d,]*)/i);
  if (!match) return {};

  return {
    used: parseInt(match[1].replace(/,/g, "")),
    limit: parseInt(match[2].replace(/,/g, ""))
  };
}

/**
 * What is said below the notice that a question was too long: by how much, and
 * that it is there to shorten. `draftIsBack` is false when something newer had
 * been written meanwhile, which then stays.
 */
export function describeContextError(
  { used, limit }: ContextErrorInfo,
  { draftIsBack }: { draftIsBack: boolean }
): string {
  const facts: string[] = [];
  if (used !== undefined && limit !== undefined) {
    const excess = (used - limit).toLocaleString();
    facts.push(
      `${used.toLocaleString()} / ${limit.toLocaleString()} tokens (${excess} ${m.over()}).`
    );
  }
  if (draftIsBack) facts.push(m.context_window_input_preserved());
  return facts.join(" ");
}
