import { EneoError } from "@eneo/eneo-js";
import { describe, expect, it } from "vitest";
import { getContextErrorInfo, isConversationSubmitDisabled } from "./conversationInputState";

describe("isConversationSubmitDisabled", () => {
  it("does not block sending when only the preflight estimate exceeds context", () => {
    expect(
      isConversationSubmitDisabled({
        isLoading: false,
        sendPending: false,
        hasContent: true,
        hasCompletionModel: true,
        estimatedExceedsContext: true
      })
    ).toBe(false);
  });

  it("still blocks invalid or busy submissions", () => {
    expect(
      isConversationSubmitDisabled({
        isLoading: false,
        sendPending: false,
        hasContent: false,
        hasCompletionModel: true,
        estimatedExceedsContext: false
      })
    ).toBe(true);
  });
});

describe("isConversationSubmitDisabled", () => {
  it("lets a message with attachments still uploading be sent", () => {
    expect(
      isConversationSubmitDisabled({
        isLoading: false,
        sendPending: false,
        hasContent: true,
        hasCompletionModel: true,
        estimatedExceedsContext: false
      })
    ).toBe(false);
  });

  it("blocks a second submission while the first send is still waiting to be issued", () => {
    expect(
      isConversationSubmitDisabled({
        isLoading: false,
        sendPending: true,
        hasContent: true,
        hasCompletionModel: true,
        estimatedExceedsContext: false
      })
    ).toBe(true);
  });
});

describe("getContextErrorInfo", () => {
  const request = { endpoint: "/conversations" };

  it("reads structured backend token details", () => {
    const error = new EneoError(
      "Input is too long",
      "RESPONSE",
      400,
      9003,
      { details: { tokens_used: 23000, token_limit: 16000 } },
      request
    );

    expect(getContextErrorInfo(error)).toEqual({ used: 23000, limit: 16000 });
  });

  it("recognizes a question the model cannot take in by its reason, not by its wording", () => {
    const code = "provider_context_window_exceeded";
    // Refused before the answer started, and once the answer stream was open.
    const refused = new EneoError("Backend text", "RESPONSE", 400, 9041, { code }, request);
    const interrupted = new EneoError("Backend text", "SERVER", 200, 0, { code }, request);

    expect(getContextErrorInfo(refused)).toEqual({});
    expect(getContextErrorInfo(interrupted)).toEqual({});
  });

  it("leaves other refusals by the provider without the advice about length", () => {
    const refused = new EneoError(
      "Backend text",
      "RESPONSE",
      400,
      9041,
      { code: "provider_rejected_request" },
      request
    );

    expect(getContextErrorInfo(refused)).toBeNull();
  });

  it("recognizes provider context errors without structured details", () => {
    expect(
      getContextErrorInfo(new Error("This model's maximum context length has been exceeded"))
    ).toEqual({});
  });
});
