/* eslint-disable eneo/no-raw-color -- fixtures use literal widget colours */
import { page, userEvent } from "vitest/browser";
import { render } from "vitest-browser-svelte";
import { beforeEach, describe, expect, test, vi } from "vitest";
import { EneoError, type WidgetPublicConfig } from "@eneo/eneo-js";
import "../../../../app.css";
import axe, { type AxeResults } from "axe-core";
import { virtual } from "@guidepup/virtual-screen-reader";
import { expectNoAxeViolations } from "$lib/test/axe";
import { backgroundOf, contrastAgainst } from "./contrastProbe";

/** Rule ids and targets of every axe violation on the page, for a readable diff. */
async function violations() {
  const result = await axe.run(document, {
    // Contrast needs the widget colours the page computes at runtime.
    rules: { "color-contrast": { enabled: false } }
  });
  return summarise(result);
}

/** Every WCAG 2.0–2.2 A and AA rule, contrast included; any impact counts. */
async function expectNoWidgetWcagViolations() {
  // The shared scan waits for finite intro animations before measuring contrast.
  // This embed is a whole document, so keep its page-level checks enabled too.
  await expectNoAxeViolations(document, {
    runOnly: {
      type: "tag",
      values: ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22a", "wcag22aa"]
    },
    rules: {
      region: { enabled: true },
      "landmark-one-main": { enabled: true },
      "page-has-heading-one": { enabled: true }
    }
  });
}

function summarise(result: AxeResults) {
  return result.violations.map((v) => ({
    id: v.id,
    impact: v.impact,
    targets: v.nodes.map((n) => n.target.join(" "))
  }));
}

vi.mock("$lib/paraglide/messages", () => ({
  m: new Proxy<Record<string, () => string>>({}, { get: (_target, key) => () => String(key) })
}));

type AskCall = { question: string; conversationId: string | null | undefined };

// The widget client is replaced by a fake whose `ask` holds the stream until
// the test releases it, so clicks "before the first chunk" can be exercised.
const fake = vi.hoisted(() => ({
  asks: [] as AskCall[],
  feedback: [] as unknown[],
  release: null as null | (() => void),
  sessions: 0,
  // Rejects the next feedback call when set, then clears itself.
  failNextFeedback: false,
  holdNextFeedback: false,
  releaseFeedback: null as null | (() => void),
  // Errors the next feedback calls fail with, in order.
  feedbackErrors: [] as unknown[],
  // Rejects the next question when set, then clears itself.
  failNextAsk: false,
  // A stored conversation the fake returns on restore, when set.
  restored: null as null | Record<string, unknown>,
  holdNextRestore: false,
  releaseRestore: null as null | (() => void),
  // Answer texts for the next asks, in order; the default after that.
  answers: [] as string[],
  // The next answer breaks off after its first words, then clears itself.
  breakOffNext: false,
  // Errors the next asks fail with before any chunk, in order.
  askErrors: [] as unknown[],
  // Errors the next restores fail with, in order.
  getErrors: [] as unknown[],
  // Visitor tokens minted so far.
  mints: 0,
  tokenLifetime: 3600,
  holdRenewal: null as Promise<void> | null,
  // Merged into every first chunk, and the references every answer cites.
  chunkExtras: {} as Record<string, unknown>,
  references: [] as unknown[]
}));

vi.mock("@eneo/eneo-js", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@eneo/eneo-js")>();
  const unsupported = async () => {
    throw new Error("not available to widget visitors");
  };
  return {
    ...actual,
    createWidgetClient: () => ({
      publicId: "wgt_test",
      challenge: unsupported,
      config: unsupported,
      createVisitorSession: async () => {
        fake.mints += 1;
        if (fake.holdRenewal) await fake.holdRenewal;
        return {
          token: "visitor-token",
          expires_in: fake.tokenLifetime,
          visitor_id: "11111111-1111-4111-8111-111111111111",
          visitor_key: "key"
        };
      },
      conversations: {
        ask: async ({
          conversation,
          question,
          callbacks
        }: {
          conversation?: { id: string | null };
          question: string;
          callbacks?: {
            onOpen?: () => Promise<void> | void;
            onFirstChunk?: (chunk: Record<string, unknown>) => void;
            onText?: (text: Record<string, unknown>) => void;
          };
        }) => {
          fake.asks.push({ question, conversationId: conversation?.id });
          if (fake.failNextAsk) {
            fake.failNextAsk = false;
            throw new Error("boom");
          }
          const failure = fake.askErrors.shift();
          if (failure) throw failure;
          await new Promise<void>((resolve) => {
            fake.release = resolve;
          });
          await callbacks?.onOpen?.();
          // A follow-up continues the conversation it was asked in.
          const session_id = conversation?.id || `session-${++fake.sessions}`;
          callbacks?.onFirstChunk?.({
            id: `message-${fake.asks.length}`,
            session_id,
            question,
            answer: "",
            references: [],
            files: [],
            generated_files: [],
            tools: { assistants: [] },
            ...fake.chunkExtras
          });
          const answer = fake.answers.shift();
          if (answer === undefined) {
            // Streamed in two pieces, like a model does.
            callbacks?.onText?.({ answer: "Svaret ", session_id, references: fake.references });
            callbacks?.onText?.({
              answer: "från assistenten.",
              session_id,
              references: fake.references
            });
          } else {
            callbacks?.onText?.({ answer, session_id, references: fake.references });
          }
          if (fake.breakOffNext) {
            fake.breakOffNext = false;
            // Long enough for the streamed words to reach the page first.
            await new Promise((resolve) => setTimeout(resolve, 100));
            throw new actual.EneoError(
              "The AI response stream ended unexpectedly.",
              "SERVER",
              200,
              0
            );
          }
          return {};
        },
        get: async () => {
          const failure = fake.getErrors.shift();
          if (failure) throw failure;
          if (fake.holdNextRestore) {
            fake.holdNextRestore = false;
            await new Promise<void>((resolve) => (fake.releaseRestore = resolve));
          }
          if (!fake.restored) return unsupported();
          return fake.restored;
        },
        leaveFeedback: async (args: unknown) => {
          if (fake.holdNextFeedback) {
            fake.holdNextFeedback = false;
            await new Promise<void>((resolve) => (fake.releaseFeedback = resolve));
          }
          if (fake.failNextFeedback) {
            fake.failNextFeedback = false;
            throw new Error("boom");
          }
          const failure = fake.feedbackErrors.shift();
          if (failure) throw failure;
          fake.feedback.push(args);
          return {};
        },
        preflight: async () => ({
          input_tokens: 0,
          file_tokens: 0,
          prompt_tokens: 0,
          assistant_attachment_tokens: 0,
          skill_context_tokens: 0
        }),
        list: async () => ({ items: [], total_count: 0, next_cursor: null }),
        rename: unsupported,
        delete: unsupported,
        approveTools: unsupported,
        getTurnDiagnostics: unsupported,
        getToolCallResult: unsupported
      }
    })
  };
});

import EmbedApp from "./EmbedApp.svelte";

function config(overrides: Partial<WidgetPublicConfig> = {}): WidgetPublicConfig {
  return {
    public_id: "wgt_test",
    name: "Kommunchatten",
    texts: {
      title: "Fråga kommunen",
      subtitle: "Du chattar med en AI-assistent.",
      welcome: "Hej! Vad kan jag hjälpa dig med?",
      suggested_questions: ["Vad har biblioteket för öppettider?"]
    },
    theme: { primary_color: "#1F4E79", radius: 12 },
    language: "sv",
    bot_protection: "none",
    max_question_chars: 2000,
    token_generation: 0,
    token_grace_seconds: 900,
    show_sources: true,
    show_tool_activity: true,
    show_specialist_answers: false,
    collects_feedback_text: true,
    single_turn: false,
    frame_ancestors: [],
    ...overrides
  } as WidgetPublicConfig;
}

function renderApp(
  overrides: Partial<WidgetPublicConfig> = {},
  hostScheme: "light" | "dark" | null = null
) {
  return render(EmbedApp, {
    config: config(overrides),
    publicId: "wgt_test",
    baseUrl: "http://localhost",
    hostOrigin: null,
    hostScheme
  });
}

const suggestion = () => page.getByRole("button", { name: "Vad har biblioteket för öppettider?" });
const composer = () => page.getByRole("textbox", { name: "widget_input_label" });
const answers = () => document.querySelectorAll("[data-widget-chat] [role='log'] li");
/** What the chat's polite live region currently hands a screen reader. */
const announced = () =>
  document.querySelector("[data-widget-chat] [aria-live='polite'][aria-atomic='true']")
    ?.textContent ?? "";

async function releaseAnswer(text = "Svaret från assistenten.") {
  await vi.waitFor(() => expect(fake.release).not.toBeNull());
  const release = fake.release!;
  fake.release = null;
  release();
  // In the log: the live region repeats the answer for screen readers.
  await expect.element(page.getByRole("log").getByText(text).last()).toBeVisible();
}

/** Ask a follow-up through the composer and let its answer arrive. */
async function askFollowUp(question: string, answer: string) {
  fake.answers.push(answer);
  await userEvent.fill(composer(), question);
  await userEvent.keyboard("{Enter}");
  await releaseAnswer(answer);
  await expect.element(composer()).toBeEnabled();
}

function widgetError(status: number, code: string, headers?: Record<string, string>) {
  return new EneoError(
    "failed",
    "SERVER",
    status,
    0,
    { detail: { code } },
    { endpoint: "/x" },
    headers ? new Headers(headers) : undefined
  );
}

/** A returning visitor with a remembered conversation. */
function rememberVisitor(expiresAt = Date.now() + 600_000) {
  localStorage.setItem(
    "eneo-widget:wgt_test",
    JSON.stringify({
      visitor_id: "11111111-1111-4111-8111-111111111111",
      visitor_key: "key",
      token: "visitor-token",
      expires_at: expiresAt,
      session_id: "session-9"
    })
  );
  fake.restored = {
    id: "session-9",
    name: "Tidigare",
    messages: [
      {
        id: "message-9",
        question: "Hej?",
        answer: "Hej där.",
        references: [],
        files: [],
        tools: { assistants: [] }
      }
    ],
    feedback: null
  };
}

beforeEach(() => {
  fake.asks.length = 0;
  fake.feedback.length = 0;
  fake.release = null;
  fake.sessions = 0;
  fake.restored = null;
  fake.holdNextRestore = false;
  fake.releaseRestore = null;
  fake.failNextFeedback = false;
  fake.holdNextFeedback = false;
  fake.releaseFeedback = null;
  fake.feedbackErrors.length = 0;
  fake.failNextAsk = false;
  fake.answers.length = 0;
  fake.breakOffNext = false;
  fake.askErrors.length = 0;
  fake.getErrors.length = 0;
  fake.mints = 0;
  fake.tokenLifetime = 3600;
  fake.holdRenewal = null;
  fake.chunkExtras = {};
  fake.references = [];
  localStorage.clear();
  delete document.documentElement.dataset.theme;
});

describe("WidgetChat", () => {
  test("a follow-up waiting for token renewal is discarded on start over", async () => {
    fake.tokenLifetime = 1;
    renderApp();
    await userEvent.click(suggestion());
    await releaseAnswer();
    await expect.element(composer()).toBeEnabled();
    let finishRenewal!: () => void;
    fake.holdRenewal = new Promise<void>((resolve) => {
      finishRenewal = resolve;
    });
    await userEvent.fill(composer(), "Kasta den här frågan");
    await userEvent.keyboard("{Enter}");
    await vi.waitFor(() => expect(fake.mints).toBe(2));
    await userEvent.click(page.getByRole("button", { name: "widget_new_conversation" }));
    await userEvent.click(
      page
        .getByRole("alertdialog")
        .getByRole("button", { name: "widget_new_conversation_confirm_action" })
    );
    finishRenewal();
    await askFollowUp("Ny fråga", "Nytt svar");
    expect(fake.asks.map(({ question }) => question)).toEqual([
      "Vad har biblioteket för öppettider?",
      "Ny fråga"
    ]);
  });

  test("a suggested question hands focus to the composer before it disappears", async () => {
    renderApp();
    await expect.element(suggestion()).toBeVisible();
    await userEvent.click(suggestion());
    // The button is gone with the question; focus must not fall to the body.
    await expect.element(composer()).toHaveFocus();
    await releaseAnswer();
    await expect.element(composer()).toHaveFocus();
  });

  test("offers no toggle for a description that fits on two lines", async () => {
    renderApp();
    await expect.element(composer()).toBeVisible();
    expect(page.getByRole("button", { name: "widget_subtitle_more" }).query()).toBeNull();
  });

  test("hides suggestions while composing and restores them when an unsent draft is cleared", async () => {
    renderApp();
    await expect.element(suggestion()).toBeVisible();
    await userEvent.fill(composer(), "Jag vill fråga om biblioteket");
    await expect.element(suggestion()).not.toBeInTheDocument();
    expect(fake.asks).toHaveLength(0);
    await userEvent.fill(composer(), "");
    await expect.element(suggestion()).toBeVisible();
  });

  test("repeated suggestion clicks before the first chunk start one ask", async () => {
    renderApp();
    const button = suggestion();
    await expect.element(button).toBeEnabled();
    const element = button.element() as HTMLButtonElement;
    // Two synchronous clicks: the second lands before the DOM hides the suggestions.
    element.click();
    element.click();
    await expect.element(button).not.toBeInTheDocument();
    await vi.waitFor(() => expect(fake.release).not.toBeNull());
    expect(fake.asks).toHaveLength(1);

    await releaseAnswer();
    expect(fake.asks).toHaveLength(1);
    expect(answers()).toHaveLength(1);
    await expect.element(composer()).toBeEnabled();
    // The stored conversation is remembered and can be rated.
    await expect.element(page.getByText("widget_feedback_prompt")).toBeVisible();
    expect(JSON.parse(localStorage.getItem("eneo-widget:wgt_test")!).session_id).toBe("session-1");
  });

  test("a vote is acknowledged and can carry an optional comment", async () => {
    renderApp();
    await userEvent.click(suggestion());
    await vi.waitFor(() => expect(fake.release).not.toBeNull());
    await releaseAnswer();

    // A negative vote asks what was missing; a positive one asks for more.
    await userEvent.click(page.getByRole("button", { name: "widget_feedback_unhelpful" }));
    await expect.element(page.getByRole("status")).toHaveTextContent("widget_feedback_thanks");
    await expect
      .element(page.getByRole("button", { name: "widget_feedback_more_negative" }))
      .toBeVisible();
    await expect.element(page.getByText("widget_feedback_prompt")).not.toBeInTheDocument();
    await userEvent.click(page.getByRole("button", { name: "widget_feedback_change" }));
    await userEvent.click(page.getByRole("button", { name: "widget_feedback_helpful" }));
    expect(fake.feedback.at(-1)).toEqual({
      conversation: { id: "session-1" },
      feedback: { value: 1 }
    });

    // The comment is opt-in: a link opens a dialog, nothing is asked inline.
    expect(page.getByRole("dialog").elements()).toHaveLength(0);
    await userEvent.click(page.getByRole("button", { name: "widget_feedback_more" }));
    const dialog = page.getByRole("dialog");
    await expect.element(dialog).toBeVisible();
    const send = dialog.getByRole("button", { name: "widget_feedback_send" });
    await expect.element(send).toBeDisabled();
    await userEvent.fill(dialog.getByRole("textbox"), "Svaret saknade öppettider.");
    await userEvent.click(send);

    await expect.element(page.getByRole("status")).toHaveTextContent("widget_feedback_received");
    expect(fake.feedback.at(-1)).toEqual({
      conversation: { id: "session-1" },
      feedback: { value: 1, text: "Svaret saknade öppettider." }
    });
    await vi.waitFor(() => expect(page.getByRole("dialog").elements()).toHaveLength(0));
    expect(page.getByRole("button", { name: "widget_feedback_more" }).elements()).toHaveLength(0);
  });

  test("a comment on its way cannot be edited or replaced until it has landed", async () => {
    renderApp();
    await userEvent.click(suggestion());
    await vi.waitFor(() => expect(fake.release).not.toBeNull());
    await releaseAnswer();
    await userEvent.click(page.getByRole("button", { name: "widget_feedback_helpful" }));
    await userEvent.click(page.getByRole("button", { name: "widget_feedback_more" }));
    const dialog = page.getByRole("dialog");
    await userEvent.fill(dialog.getByRole("textbox"), "Första kommentaren.");
    fake.holdNextFeedback = true;
    await userEvent.click(dialog.getByRole("button", { name: "widget_feedback_send" }));
    await vi.waitFor(() => expect(fake.releaseFeedback).not.toBeNull());

    // Still on its way: the text cannot change, and no new draft can start.
    await expect.element(dialog.getByRole("textbox")).toHaveAttribute("readonly");
    await userEvent.click(dialog.getByRole("button", { name: "cancel" }));
    await vi.waitFor(() => expect(page.getByRole("dialog").elements()).toHaveLength(0));
    await expect.element(page.getByRole("button", { name: "widget_feedback_more" })).toBeDisabled();
    // Nor can the rating change under the comment: it carries the vote it was typed under.
    await userEvent.click(page.getByRole("button", { name: "widget_feedback_change" }));
    const unhelpful = page.getByRole("button", { name: "widget_feedback_unhelpful" });
    await expect.element(unhelpful).toBeDisabled();
    expect(fake.feedback).toHaveLength(1);
    await userEvent.click(page.getByRole("button", { name: "widget_feedback_change" }));

    fake.releaseFeedback!();
    const edit = page.getByRole("button", { name: "widget_feedback_edit_comment" });
    await expect.element(edit).toBeEnabled();
    await userEvent.click(edit);
    const reopened = page.getByRole("dialog").getByRole("textbox");
    await expect.element(reopened).toHaveValue("Första kommentaren.");
    await expect.element(reopened).not.toHaveAttribute("readonly");
  });

  test("a new question clears an old feedback error so a failed ask has one alert", async () => {
    renderApp();
    await userEvent.click(suggestion());
    await releaseAnswer();
    fake.failNextFeedback = true;
    await userEvent.click(page.getByRole("button", { name: "widget_feedback_helpful" }));
    await expect.element(page.getByRole("alert")).toHaveTextContent("widget_error_generic");

    fake.failNextAsk = true;
    await userEvent.fill(composer(), "Vad är klockan?");
    await userEvent.keyboard("{Enter}");
    await vi.waitFor(() => {
      expect(page.getByRole("alert").elements()).toHaveLength(1);
      expect(document.querySelector("footer [role='alert']")?.textContent).toContain(
        "widget_error_generic"
      );
    });
    expect(document.querySelector("main [role='alert']")).toBeNull();
  });

  test("feedback clears a previous question error before showing its own failure", async () => {
    renderApp();
    await userEvent.click(suggestion());
    await releaseAnswer();
    fake.failNextAsk = true;
    await userEvent.fill(composer(), "Vad är klockan?");
    await userEvent.keyboard("{Enter}");
    await expect.element(page.getByRole("alert")).toHaveTextContent("widget_error_generic");
    fake.failNextFeedback = true;
    await userEvent.click(page.getByRole("button", { name: "widget_feedback_helpful" }));
    await vi.waitFor(() => {
      expect(page.getByRole("alert").elements()).toHaveLength(1);
      expect(document.querySelector("main [role='alert']")?.textContent).toContain(
        "widget_error_generic"
      );
    });
    expect(document.querySelector("footer [role='alert']")).toBeNull();
  });

  test("a late feedback failure cannot add a second alert after the next question", async () => {
    renderApp();
    await userEvent.click(suggestion());
    await releaseAnswer();
    fake.failNextFeedback = true;
    fake.holdNextFeedback = true;
    await userEvent.click(page.getByRole("button", { name: "widget_feedback_helpful" }));
    await vi.waitFor(() => expect(fake.releaseFeedback).not.toBeNull());
    fake.failNextAsk = true;
    await userEvent.fill(composer(), "Vad är klockan?");
    await userEvent.keyboard("{Enter}");
    await expect.element(page.getByRole("alert")).toHaveTextContent("widget_error_generic");
    fake.releaseFeedback!();
    await new Promise((resolve) => setTimeout(resolve, 100));
    expect(page.getByRole("alert").elements()).toHaveLength(1);
    expect(document.querySelector("main [role='alert']")).toBeNull();
  });

  test("a late comment failure cannot add a second alert after the next question", async () => {
    renderApp();
    await userEvent.click(suggestion());
    await releaseAnswer();
    await userEvent.click(page.getByRole("button", { name: "widget_feedback_helpful" }));
    await userEvent.click(page.getByRole("button", { name: "widget_feedback_more" }));
    const dialog = page.getByRole("dialog");
    await userEvent.fill(dialog.getByRole("textbox"), "Ett försök.");
    fake.failNextFeedback = true;
    fake.holdNextFeedback = true;
    await userEvent.click(dialog.getByRole("button", { name: "widget_feedback_send" }));
    await vi.waitFor(() => expect(fake.releaseFeedback).not.toBeNull());
    // The visitor gives up on the comment and moves on to the next question.
    await userEvent.click(dialog.getByRole("button", { name: "cancel" }));
    await vi.waitFor(() => expect(page.getByRole("dialog").elements()).toHaveLength(0));
    fake.failNextAsk = true;
    await userEvent.fill(composer(), "Vad är klockan?");
    await userEvent.keyboard("{Enter}");
    await expect.element(page.getByRole("alert")).toHaveTextContent("widget_error_generic");
    fake.releaseFeedback!();
    await new Promise((resolve) => setTimeout(resolve, 100));
    expect(page.getByRole("alert").elements()).toHaveLength(1);
    expect(document.querySelector("main [role='alert']")).toBeNull();
  });

  test("a feedback retry after starting over still goes to the conversation it was given in", async () => {
    renderApp();
    await userEvent.click(suggestion());
    await releaseAnswer();
    fake.holdNextFeedback = true;
    fake.feedbackErrors.push(widgetError(401, "visitor_token_invalid"));
    await userEvent.click(page.getByRole("button", { name: "widget_feedback_helpful" }));
    await vi.waitFor(() => expect(fake.releaseFeedback).not.toBeNull());

    await userEvent.click(page.getByRole("button", { name: "widget_new_conversation" }));
    await userEvent.click(
      page
        .getByRole("alertdialog")
        .getByRole("button", { name: "widget_new_conversation_confirm_action" })
    );
    await askFollowUp("Ny fråga?", "Nytt svar.");
    expect(fake.asks.at(-1)?.conversationId).toBeFalsy();

    fake.releaseFeedback!();
    await vi.waitFor(() => expect(fake.feedback).toHaveLength(1));
    expect(fake.feedback[0]).toEqual({
      conversation: { id: "session-1" },
      feedback: { value: 1 }
    });
    await new Promise((resolve) => setTimeout(resolve, 100));
    expect(fake.feedback).toHaveLength(1);
    await expect.element(page.getByText("widget_feedback_prompt")).toBeVisible();
    await expect
      .element(page.getByRole("button", { name: "widget_feedback_helpful" }))
      .toHaveAttribute("aria-pressed", "false");
    await expect.element(page.getByRole("status")).not.toHaveTextContent("widget_feedback_thanks");
    expect(page.getByRole("alert").elements()).toHaveLength(0);
  });

  test("a failed comment keeps the dialog open and says so inside it", async () => {
    renderApp();
    await userEvent.click(suggestion());
    await vi.waitFor(() => expect(fake.release).not.toBeNull());
    await releaseAnswer();
    await userEvent.click(page.getByRole("button", { name: "widget_feedback_helpful" }));
    await userEvent.click(page.getByRole("button", { name: "widget_feedback_more" }));
    const dialog = page.getByRole("dialog");
    await userEvent.fill(dialog.getByRole("textbox"), "Ett försök.");

    fake.failNextFeedback = true;
    await userEvent.click(dialog.getByRole("button", { name: "widget_feedback_send" }));

    await expect.element(dialog.getByRole("alert")).toHaveTextContent("widget_error_generic");
    await expect.element(dialog).toBeVisible();

    // The text is still there; the next attempt goes through and closes it.
    await userEvent.click(dialog.getByRole("button", { name: "widget_feedback_send" }));
    await expect.element(page.getByRole("status")).toHaveTextContent("widget_feedback_received");
    await vi.waitFor(() => expect(page.getByRole("dialog").elements()).toHaveLength(0));
    expect(fake.feedback.at(-1)).toEqual({
      conversation: { id: "session-1" },
      feedback: { value: 1, text: "Ett försök." }
    });
  });

  test("a restored conversation shows the vote the server remembers", async () => {
    localStorage.setItem(
      "eneo-widget:wgt_test",
      JSON.stringify({
        visitor_id: "11111111-1111-4111-8111-111111111111",
        visitor_key: "key",
        token: "visitor-token",
        expires_at: Date.now() + 600_000,
        session_id: "session-9"
      })
    );
    fake.restored = {
      id: "session-9",
      name: "Tidigare",
      messages: [
        {
          id: "message-9",
          question: "Hej?",
          answer: "Hej där.",
          references: [],
          files: [],
          tools: { assistants: [] }
        }
      ],
      feedback: { value: -1, text: null }
    };
    renderApp();

    await expect.element(page.getByText("widget_feedback_prompt")).not.toBeInTheDocument();
    await expect.element(page.getByRole("status")).toHaveTextContent("widget_feedback_thanks");
    await expect
      .element(page.getByRole("button", { name: "widget_feedback_more_negative" }))
      .toBeVisible();
    expect(fake.feedback).toHaveLength(0);
  });

  test("a vote survives a follow-up question", async () => {
    renderApp();
    await userEvent.click(suggestion());
    await releaseAnswer();
    const helpful = page.getByRole("button", { name: "widget_feedback_helpful" });
    await userEvent.click(helpful);
    await expect.element(helpful).not.toBeInTheDocument();

    await askFollowUp("Och på lördagar?", "Lördagar har biblioteket stängt.");

    await expect.element(page.getByText("widget_feedback_prompt")).not.toBeInTheDocument();
    await userEvent.click(page.getByRole("button", { name: "widget_feedback_change" }));
    await expect.element(helpful).toHaveAttribute("aria-pressed", "true");
    await expect.element(page.getByRole("status")).toHaveTextContent("widget_feedback_thanks");
    expect(fake.feedback).toHaveLength(1);
  });

  test("a restored vote the visitor changed stays changed after a follow-up", async () => {
    localStorage.setItem(
      "eneo-widget:wgt_test",
      JSON.stringify({
        visitor_id: "11111111-1111-4111-8111-111111111111",
        visitor_key: "key",
        token: "visitor-token",
        expires_at: Date.now() + 600_000,
        session_id: "session-9"
      })
    );
    fake.restored = {
      id: "session-9",
      name: "Tidigare",
      messages: [
        {
          id: "message-9",
          question: "Hej?",
          answer: "Hej där.",
          references: [],
          files: [],
          tools: { assistants: [] }
        }
      ],
      feedback: { value: -1, text: null }
    };
    renderApp();
    const helpful = page.getByRole("button", { name: "widget_feedback_helpful" });
    const unhelpful = page.getByRole("button", { name: "widget_feedback_unhelpful" });
    await userEvent.click(page.getByRole("button", { name: "widget_feedback_change" }));
    await expect.element(unhelpful).toHaveAttribute("aria-pressed", "true");
    await userEvent.click(helpful);
    await expect.element(helpful).not.toBeInTheDocument();

    await askFollowUp("En fråga till", "Ett svar till.");
    await userEvent.click(page.getByRole("button", { name: "widget_feedback_change" }));

    await expect.element(helpful).toHaveAttribute("aria-pressed", "true");
    await expect.element(unhelpful).toHaveAttribute("aria-pressed", "false");
  });

  test("a sent comment stays acknowledged when the vote changes after a follow-up", async () => {
    renderApp();
    await userEvent.click(suggestion());
    await releaseAnswer();
    await userEvent.click(page.getByRole("button", { name: "widget_feedback_unhelpful" }));
    await userEvent.click(page.getByRole("button", { name: "widget_feedback_more_negative" }));
    const dialog = page.getByRole("dialog");
    await userEvent.fill(dialog.getByRole("textbox"), "Fel öppettider.");
    await userEvent.click(dialog.getByRole("button", { name: "widget_feedback_send" }));
    await expect.element(page.getByRole("status")).toHaveTextContent("widget_feedback_received");
    await vi.waitFor(() => expect(page.getByRole("dialog").elements()).toHaveLength(0));

    await askFollowUp("Och på lördagar?", "Lördagar har biblioteket stängt.");
    await userEvent.click(page.getByRole("button", { name: "widget_feedback_change" }));
    await userEvent.click(page.getByRole("button", { name: "widget_feedback_helpful" }));

    // The server keeps the stored comment for a vote without text, so the
    // acknowledgement still holds and the saved comment can be edited.
    expect(fake.feedback.at(-1)).toEqual({
      conversation: { id: "session-1" },
      feedback: { value: 1 }
    });
    await expect.element(page.getByRole("status")).toHaveTextContent("widget_feedback_received");
    await userEvent.click(page.getByRole("button", { name: "widget_feedback_edit_comment" }));
    await expect.element(dialog.getByRole("textbox")).toHaveValue("Fel öppettider.");
    await userEvent.fill(dialog.getByRole("textbox"), "Tack, nu är öppettiderna tydliga.");
    await userEvent.click(dialog.getByRole("button", { name: "widget_feedback_send" }));
    await vi.waitFor(() => expect(page.getByRole("dialog").elements()).toHaveLength(0));
    expect(fake.feedback.at(-1)).toEqual({
      conversation: { id: "session-1" },
      feedback: { value: 1, text: "Tack, nu är öppettiderna tydliga." }
    });
  });

  test("the comment dialog closes in the widget's language and returns focus to change rating", async () => {
    renderApp();
    await userEvent.click(suggestion());
    await releaseAnswer();
    const helpful = page.getByRole("button", { name: "widget_feedback_helpful" });
    await userEvent.click(helpful);
    await userEvent.click(page.getByRole("button", { name: "widget_feedback_more" }));
    const dialog = page.getByRole("dialog");
    await expect.element(dialog.getByRole("button", { name: "close" })).toBeVisible();

    await userEvent.fill(dialog.getByRole("textbox"), "Tydligt svar.");
    await userEvent.keyboard("{Tab}{Tab}{Enter}");

    await vi.waitFor(() => expect(page.getByRole("dialog").elements()).toHaveLength(0));
    await vi.waitFor(() =>
      expect(document.activeElement).toBe(
        page.getByRole("button", { name: "widget_feedback_change" }).element()
      )
    );
  });

  test("an answer that breaks off keeps what arrived and says it is incomplete", async () => {
    renderApp();
    fake.breakOffNext = true;
    fake.answers.push("Biblioteket har öppet ");
    await userEvent.click(suggestion());
    await releaseAnswer("Biblioteket har öppet");

    await expect.element(page.getByRole("alert")).toHaveTextContent("widget_error_incomplete");
    await expect.element(page.getByText("Biblioteket har öppet")).toBeVisible();
    expect(document.querySelector("[data-widget-chat] [role='log']")!.textContent).not.toContain(
      "chat_answer_failed"
    );
    // Nothing reads the broken-off answer out as if it were whole.
    expect(announced()).toBe("");
    // The turn exists on the server: it is remembered and can be rated.
    expect(JSON.parse(localStorage.getItem("eneo-widget:wgt_test")!).session_id).toBe("session-1");
    await expect.element(page.getByText("widget_feedback_prompt")).toBeVisible();
  });

  test("forgets the old chat immediately after the configured renewal window", async () => {
    rememberVisitor(Date.now() - 120_000);
    renderApp({ token_grace_seconds: 60 });
    await vi.waitFor(() =>
      expect(JSON.parse(localStorage.getItem("eneo-widget:wgt_test")!).session_id).toBeNull()
    );
    expect(fake.mints).toBe(0);
    await expect.element(composer()).toBeEnabled();
  });

  test("retries the remembered conversation after a temporary outage", async () => {
    rememberVisitor();
    fake.getErrors.push(widgetError(503, "answer_unavailable"));
    renderApp();
    await expect.element(page.getByRole("alert")).toHaveTextContent("widget_restore_failed");
    await expect.element(composer()).toBeDisabled();
    expect(JSON.parse(localStorage.getItem("eneo-widget:wgt_test")!).session_id).toBe("session-9");
    await userEvent.click(page.getByRole("button", { name: "retry" }));
    await expect.element(page.getByText("Hej där.")).toBeVisible();
    await expect.element(composer()).toBeEnabled();
    await userEvent.fill(composer(), "Följdfråga?");
    await userEvent.keyboard("{Enter}");
    await vi.waitFor(() => expect(fake.asks[0]?.conversationId).toBe("session-9"));
    await releaseAnswer();
  });

  test("a remembered conversation is restored with a fresh token when the old one went stale", async () => {
    rememberVisitor();
    // A pause or a settings change since the last visit makes the stored token stale.
    fake.getErrors.push(widgetError(401, "visitor_token_stale"));
    renderApp();

    await expect.element(page.getByText("Hej där.")).toBeVisible();
    expect(fake.mints).toBe(1);
    expect(JSON.parse(localStorage.getItem("eneo-widget:wgt_test")!).session_id).toBe("session-9");
  });

  test("waits for a remembered conversation before sending a follow-up", async () => {
    rememberVisitor();
    fake.holdNextRestore = true;
    renderApp();
    await vi.waitFor(() => expect(fake.releaseRestore).not.toBeNull());

    await userEvent.fill(composer(), "Följdfråga?");
    await userEvent.keyboard("{Enter}");
    expect(fake.asks).toHaveLength(0);

    fake.releaseRestore?.();
    await expect.element(page.getByText("Hej där.")).toBeVisible();
    await userEvent.keyboard("{Enter}");
    await vi.waitFor(() => expect(fake.asks).toHaveLength(1));
    expect(fake.asks[0].conversationId).toBe("session-9");
    await releaseAnswer();
  });

  test("a question that fails before it reaches the server goes back into the field", async () => {
    renderApp();
    fake.askErrors.push(widgetError(400, "challenge_invalid"));
    await userEvent.fill(composer(), "Vad kostar bygglov?");
    await userEvent.keyboard("{Enter}");

    await expect.element(page.getByRole("alert")).toHaveTextContent("widget_error_verification");
    await expect.element(composer()).toHaveValue("Vad kostar bygglov?");

    // The same text can simply be sent again.
    await userEvent.click(composer());
    await userEvent.keyboard("{Enter}");
    await releaseAnswer();
    expect(fake.asks.map((ask) => ask.question)).toEqual([
      "Vad kostar bygglov?",
      "Vad kostar bygglov?"
    ]);
  });

  test("a full conversation says to start a new one and moves focus there", async () => {
    renderApp();
    await userEvent.click(suggestion());
    await releaseAnswer();

    fake.askErrors.push(widgetError(400, "session_turns_exceeded"));
    await userEvent.fill(composer(), "En fråga för mycket");
    await userEvent.keyboard("{Enter}");

    await expect.element(page.getByRole("alert")).toHaveTextContent("widget_error_session_limit");
    await expect
      .element(page.getByRole("button", { name: "widget_new_conversation" }))
      .toHaveFocus();
    await expect.element(composer()).toHaveValue("En fråga för mycket");
  });

  test("a conversation the server no longer has is replaced by a new one", async () => {
    renderApp();
    await userEvent.click(suggestion());
    await releaseAnswer();

    fake.askErrors.push(widgetError(404, "session_not_owned"));
    await userEvent.fill(composer(), "Och på lördagar?");
    await userEvent.keyboard("{Enter}");

    await expect.element(page.getByRole("alert")).toHaveTextContent("widget_error_session_gone");
    expect(answers()).toHaveLength(0);
    expect(JSON.parse(localStorage.getItem("eneo-widget:wgt_test")!).session_id).toBeNull();
    await expect.element(composer()).toHaveValue("Och på lördagar?");

    await userEvent.click(composer());
    await userEvent.keyboard("{Enter}");
    await vi.waitFor(() => expect(fake.asks).toHaveLength(3));
    // The gone conversation is never asked in again.
    expect(fake.asks[2].conversationId).toBeFalsy();
    await releaseAnswer();
  });

  test("asking the same question again shows it as pending until the answer starts", async () => {
    renderApp();
    await userEvent.click(suggestion());
    await releaseAnswer();
    await expect.element(composer()).toBeEnabled();
    expect(answers()).toHaveLength(1);

    await userEvent.fill(composer(), "Vad har biblioteket för öppettider?");
    await userEvent.keyboard("{Enter}");
    await vi.waitFor(() => expect(fake.release).not.toBeNull());

    // The first answer plus the pending question with its typing indicator.
    await vi.waitFor(() => expect(answers()).toHaveLength(2));
    expect(answers()[1].textContent).toContain("Vad har biblioteket för öppettider?");
    await releaseAnswer();
    expect(answers()).toHaveLength(2);
  });

  test.each([true, false])(
    "shows the sources and the tool activity only when the widget does (%s)",
    async (shown) => {
      fake.chunkExtras = {
        mcp_tool_calls: [
          {
            server_name: "TimeMCP",
            tool_name: "get_current_time",
            arguments: { timezone: "Europe/Stockholm" },
            tool_call_id: "c1",
            result_status: "completed"
          }
        ]
      };
      fake.references = [
        {
          id: "bbbbbbbb-0000-4000-8000-000000000002",
          metadata: { title: "Öppettider.pdf", url: null, embedding_model_id: "em", size: 10 },
          group_id: null,
          website_id: null,
          original_available: true
        }
      ];
      renderApp({ show_sources: shown, show_tool_activity: shown });
      await userEvent.click(suggestion());
      await releaseAnswer();

      const count = shown ? 1 : 0;
      expect(page.getByRole("button", { name: /widget_sources_count/ }).elements()).toHaveLength(
        count
      );
      expect(page.getByRole("group", { name: "widget_activity" }).elements()).toHaveLength(count);
    }
  );

  test("the send arrow sends and hands focus back to the question field", async () => {
    renderApp();
    await userEvent.fill(composer(), "Vad kostar bygglov?");
    await userEvent.click(page.getByRole("button", { name: "widget_send" }));

    await vi.waitFor(() =>
      expect(fake.asks.map((ask) => ask.question)).toEqual(["Vad kostar bygglov?"])
    );
    await expect.element(composer()).toHaveFocus();
    await releaseAnswer();
  });

  describe.each(["light", "dark"] as const)("focus in the %s scheme", (scheme) => {
    const FOCUSABLE =
      "button:not([disabled]), a[href], textarea:not([disabled]), input:not([disabled]), [tabindex]:not([tabindex='-1'])";

    /** Focus every control from the keyboard and check the indicator it shows. */
    async function checkEveryControl(scope: Element) {
      const controls = Array.from(scope.querySelectorAll<HTMLElement>(FOCUSABLE));
      for (const control of controls) {
        // A key press first, so focus counts as keyboard focus.
        await userEvent.keyboard("{Shift}");
        control.focus();
        const name = `${control.tagName} ${control.getAttribute("aria-label") ?? control.textContent?.trim()}`;
        expect(control.matches(":focus-visible"), name).toBe(true);
        // The question field's box carries its indicator.
        const indicator = control.matches(".widget-composer textarea")
          ? control.closest("form")!
          : control;
        // Buttons that transition every property reach their colour later.
        await Promise.all(indicator.getAnimations().map((animation) => animation.finished));
        const style = getComputedStyle(indicator);
        expect(style.outlineStyle, name).not.toBe("none");
        expect(parseFloat(style.outlineWidth), name).toBeGreaterThanOrEqual(2);
        const ratio = contrastAgainst(style.outlineColor, indicator.parentElement);
        expect(ratio, `${name}: ${ratio.toFixed(2)}:1`).toBeGreaterThanOrEqual(3);
      }
      return controls.length;
    }

    test("a dark-only header color follows the active scheme", async () => {
      renderApp({ theme: { header_color_dark: "#123456" } }, scheme);
      const header = document.querySelector("[data-widget-chat] header")!;
      await vi.waitFor(() =>
        expect(header.classList.contains("widget-header-tinted")).toBe(scheme === "dark")
      );
      if (scheme === "dark")
        expect(getComputedStyle(header).backgroundColor).toBe("rgb(18, 52, 86)");
    });

    test("every control shows an indicator of at least 3:1", async () => {
      renderApp(
        {
          theme: { primary_color: "#000000", header_color: "#000000" },
          texts: {
            title: "Fråga kommunen",
            subtitle: "Du chattar med en AI-assistent. ".repeat(8),
            welcome: "Hej!",
            suggested_questions: ["Vad har biblioteket för öppettider?"],
            footer_text: "Läs mer",
            footer_link_url: "https://www.kommun.se/integritet"
          }
        } as Partial<WidgetPublicConfig>,
        scheme
      );
      const chat = document.querySelector("[data-widget-chat]")!;
      expect(backgroundOf(chat)[0] < 128).toBe(scheme === "dark");
      // Suggestion, question field and footer link.
      expect(await checkEveryControl(chat)).toBeGreaterThanOrEqual(3);

      await userEvent.click(suggestion());
      await releaseAnswer();
      await userEvent.click(page.getByRole("button", { name: "widget_feedback_helpful" }));
      await userEvent.fill(composer(), "En till fråga");
      // New conversation, change rating, comment, question field, send, footer link.
      expect(await checkEveryControl(chat)).toBeGreaterThanOrEqual(6);

      await userEvent.click(page.getByRole("button", { name: "widget_feedback_more" }));
      const dialog = page.getByRole("dialog");
      await expect.element(dialog).toBeVisible();
      await userEvent.fill(dialog.getByRole("textbox"), "Bra.");
      // Comment field, cancel, send and the close button.
      expect(await checkEveryControl(dialog.element())).toBeGreaterThanOrEqual(4);
    });
  });

  test("the chat, its acknowledgement and the comment dialog pass axe", async () => {
    renderApp();
    await userEvent.click(suggestion());
    await vi.waitFor(() => expect(fake.release).not.toBeNull());
    await releaseAnswer();
    await userEvent.click(page.getByRole("button", { name: "widget_feedback_unhelpful" }));
    await expect.element(page.getByRole("status")).toHaveTextContent("widget_feedback_thanks");
    expect(JSON.stringify(await violations())).toBe("[]");

    await userEvent.click(page.getByRole("button", { name: "widget_feedback_more_negative" }));
    await expect.element(page.getByRole("dialog")).toBeVisible();
    expect(JSON.stringify(await violations())).toBe("[]");
  });

  test("a screen reader hears that the question went off and then every answer", async () => {
    renderApp();
    await userEvent.click(suggestion());
    await vi.waitFor(() => expect(announced()).toBe("assistant_is_typing"));
    // The typing dots themselves stay silent.
    expect(page.getByRole("status", { name: "assistant_is_typing" }).elements()).toHaveLength(0);
    await releaseAnswer();
    await vi.waitFor(() => expect(announced()).toBe("widget_assistant: Svaret från assistenten."));

    // The same answer again is read again: the region is emptied in between.
    await userEvent.fill(composer(), "En följdfråga");
    await userEvent.keyboard("{Enter}");
    await vi.waitFor(() => expect(announced()).toBe("assistant_is_typing"));
    await releaseAnswer();
    await vi.waitFor(() => expect(announced()).toBe("widget_assistant: Svaret från assistenten."));
  });

  test("a short panel scrolls as one page so the composer stays reachable", async () => {
    // A 400 x 220 frame is what the panel gets on a laptop zoomed to 200 %;
    // with a full set of texts the header and composer alone need more.
    const before = { width: window.innerWidth, height: window.innerHeight };
    await page.viewport(400, 220);
    try {
      renderApp({
        texts: {
          title: "Fråga kommunen",
          subtitle:
            "Du chattar med en AI-assistent. Svaren kan innehålla fel – kontrollera viktig information.",
          welcome: "Hej! Vad kan jag hjälpa dig med?",
          suggested_questions: [
            "Vad har biblioteket för öppettider?",
            "Hur ansöker jag om bygglov?",
            "När töms mitt sopkärl?",
            "Var kan jag parkera i centrum?"
          ],
          footer_text: "Läs om hur vi hanterar personuppgifter."
        }
      });
      await expect.element(composer()).toBeVisible();
      const textarea = composer().element() as HTMLElement;
      textarea.scrollIntoView();
      const box = textarea.getBoundingClientRect();
      expect(box.top).toBeGreaterThanOrEqual(0);
      expect(box.bottom).toBeLessThanOrEqual(window.innerHeight);
    } finally {
      await page.viewport(before.width, before.height);
    }
  });

  test("a single-turn widget offers a new question instead of follow-up or feedback", async () => {
    renderApp({ single_turn: true });
    await userEvent.click(suggestion());
    await releaseAnswer();

    const newQuestion = page.getByRole("button", { name: "widget_new_question" });
    await expect.element(newQuestion).toBeVisible();
    await expect.element(newQuestion).toHaveFocus();
    await expect.element(composer()).toBeDisabled();
    expect(document.querySelector("#widget-feedback-prompt")).toBeNull();
    expect(JSON.parse(localStorage.getItem("eneo-widget:wgt_test")!).session_id).toBeNull();

    await userEvent.click(newQuestion);
    await expect.element(composer()).toBeEnabled();
    await expect.element(composer()).toHaveFocus();
    expect(answers()).toHaveLength(0);

    await userEvent.fill(composer(), "En helt ny fråga");
    await userEvent.keyboard("{Enter}");
    await vi.waitFor(() => expect(fake.asks).toHaveLength(2));
    // The deleted session is never sent again.
    expect(fake.asks[1].conversationId).toBeFalsy();
    await releaseAnswer();
    expect(fake.feedback).toHaveLength(0);
  });
});

describe("WidgetChat with a persona", () => {
  const persona = { name: "Sigge", avatar_icon_id: null, avatar_in_launcher: false };
  const bylines = () => document.querySelectorAll("[data-widget-chat] .widget-byline");

  test("opens with the welcome text as the persona's first message, then names every answer", async () => {
    renderApp({ persona });
    await expect.element(composer()).toBeVisible();
    // The opening: the same byline every answer gets, then the welcome text,
    // inside the conversation log.
    expect(answers()).toHaveLength(1);
    const opening = answers()[0];
    expect(opening.querySelector(".widget-byline")?.textContent?.replace(/\s+/g, " ").trim()).toBe(
      "S Sigge widget_persona_ai_chip widget_persona_ai_assistant"
    );
    expect(opening.querySelector(".widget-avatar")?.getAttribute("aria-hidden")).toBe("true");
    expect(opening.textContent).toContain("Hej! Vad kan jag hjälpa dig med?");
    expect(page.getByText("Hej! Vad kan jag hjälpa dig med?").elements()).toHaveLength(1);

    await userEvent.click(suggestion());
    // The opening stays; the pending answer already carries the byline.
    await vi.waitFor(() => expect(answers()).toHaveLength(2));
    expect(answers()[0]).toBe(opening);
    expect(answers()[1].querySelector(".widget-byline")?.textContent).toContain("Sigge");
    await releaseAnswer();
    expect(answers()).toHaveLength(2);
    // The byline is the sender: no second, hidden "Assistant:" prefix.
    const hidden = [...answers()[1].querySelectorAll(".sr-only")].map((el) =>
      el.textContent?.trim()
    );
    expect(hidden).not.toContain("widget_assistant:");
    expect(answers()[1].querySelector(".widget-ai-chip")?.textContent).toContain(
      "widget_persona_ai_assistant"
    );
  });

  test("announces who is answering and prefixes the answer with the name", async () => {
    renderApp({ persona });
    await expect.element(composer()).toBeVisible();
    await userEvent.click(suggestion());
    await vi.waitFor(() => expect(announced()).toBe("widget_persona_answering"));
    await releaseAnswer();
    await vi.waitFor(() => expect(announced()).toBe("Sigge: Svaret från assistenten."));
  });

  test("shows the avatar when one is set and falls back to the monogram when it cannot load", async () => {
    renderApp({ persona: { ...persona, avatar_icon_id: "11111111-1111-4111-8111-111111111111" } });
    await expect.element(composer()).toBeVisible();
    const image = bylines()[0].querySelector("img") as HTMLImageElement;
    expect(image.src).toBe("http://localhost/api/v1/icons/11111111-1111-4111-8111-111111111111/");
    expect(image.alt).toBe("");
    image.dispatchEvent(new Event("error"));
    await vi.waitFor(() => expect(bylines()[0].querySelector("img")).toBeNull());
    expect(bylines()[0].querySelector(".widget-avatar")?.textContent?.trim()).toBe("S");
  });

  test("keeps the neutral chat exactly as before without a persona", async () => {
    renderApp();
    await expect.element(composer()).toBeVisible();
    expect(bylines()).toHaveLength(0);
    await userEvent.click(suggestion());
    await releaseAnswer();
    expect(answers()[0].querySelector(".widget-byline")).toBeNull();
    const hidden = [...answers()[0].querySelectorAll(".sr-only")].map((el) =>
      el.textContent?.trim()
    );
    expect(hidden).toContain("widget_assistant:");
  });
});

describe("WidgetChat for screen reader users", () => {
  /** Walk the whole page with the virtual screen reader's reading cursor. */
  async function readThrough(): Promise<string[]> {
    for (let step = 0; step < 100; step++) {
      if ((await virtual.lastSpokenPhrase()) === "end of document") break;
      await virtual.next();
    }
    return virtual.spokenPhraseLog();
  }

  /** What live regions said, not the reading cursor. An emptied region says nothing. */
  async function announcements(): Promise<string[]> {
    return (await virtual.spokenPhraseLog()).filter((phrase) =>
      /^(polite|assertive): \S/.test(phrase)
    );
  }

  test("reads the title, the AI disclosure and a labelled composer in landmarks", async () => {
    renderApp();
    await expect.element(composer()).toBeVisible();
    await virtual.start({ container: document.body });
    try {
      expect(await readThrough()).toEqual([
        "document",
        "banner",
        "heading, Fråga kommunen, level 1",
        "paragraph",
        "Du chattar med en AI-assistent.",
        "end of paragraph",
        "end of banner",
        "main",
        "paragraph",
        "Hej! Vad kan jag hjälpa dig med?",
        "end of paragraph",
        "list, widget_suggested_questions",
        "listitem, level 1, position 1, set size 1",
        "button, Vad har biblioteket för öppettider?",
        "end of listitem, level 1, position 1, set size 1",
        "end of list, widget_suggested_questions",
        "end of main",
        "contentinfo",
        "form",
        "widget_input_label",
        "textbox, widget_input_label, placeholder widget_input_placeholder",
        "button, widget_send, disabled",
        "end of form",
        "end of contentinfo",
        "end of document"
      ]);
    } finally {
      await virtual.stop();
    }
  });

  test("announces each question and every answer once, never the stream", async () => {
    renderApp();
    await expect.element(composer()).toBeVisible();
    await virtual.start({ container: document.body });
    try {
      await userEvent.click(suggestion());
      await vi.waitFor(async () =>
        expect(await announcements()).toEqual(["polite: assistant_is_typing"])
      );
      await releaseAnswer();
      await vi.waitFor(async () =>
        expect(await announcements()).toEqual([
          "polite: assistant_is_typing",
          "polite: widget_assistant: Svaret från assistenten."
        ])
      );

      // The same answer again is announced again.
      await userEvent.fill(composer(), "En följdfråga");
      await userEvent.keyboard("{Enter}");
      await vi.waitFor(async () => expect(await announcements()).toHaveLength(3));
      await releaseAnswer();
      await vi.waitFor(async () =>
        expect(await announcements()).toEqual([
          "polite: assistant_is_typing",
          "polite: widget_assistant: Svaret från assistenten.",
          "polite: assistant_is_typing",
          "polite: widget_assistant: Svaret från assistenten."
        ])
      );
    } finally {
      await virtual.stop();
    }
  });

  test("a failed question is an alert that no pending announcement follows", async () => {
    renderApp();
    await expect.element(composer()).toBeVisible();
    await virtual.start({ container: document.body });
    try {
      fake.failNextAsk = true;
      await userEvent.click(suggestion());
      // Screen readers read an alert as it appears (the virtual one does not
      // model that), so the role is what matters here.
      await expect.element(page.getByRole("alert")).toHaveTextContent("widget_error_generic");
      await new Promise((resolve) => setTimeout(resolve, 300));
      expect(await announcements()).toEqual([]);
    } finally {
      await virtual.stop();
    }
  });

  test("announces the acknowledgement of a vote", async () => {
    renderApp();
    await userEvent.click(suggestion());
    await releaseAnswer();
    await virtual.start({ container: document.body });
    try {
      await userEvent.click(page.getByRole("button", { name: "widget_feedback_helpful" }));
      await vi.waitFor(async () =>
        expect(await announcements()).toContain("polite: widget_feedback_thanks")
      );
    } finally {
      await virtual.stop();
    }
  });
});

describe("WidgetChat against WCAG 2.2 A and AA", () => {
  test.each(["light", "dark"] as const)(
    "the empty and the answered chat pass every rule, contrast included (%s)",
    async (scheme) => {
      render(EmbedApp, {
        config: config(),
        publicId: "wgt_test",
        baseUrl: "http://localhost",
        hostOrigin: null,
        hostScheme: scheme
      });
      await expect.element(composer()).toBeVisible();
      expect(document.documentElement.dataset.theme).toBe(scheme);
      await expectNoWidgetWcagViolations();

      await userEvent.click(suggestion());
      await releaseAnswer();
      await expect.element(page.getByText("widget_feedback_prompt")).toBeVisible();
      await expectNoWidgetWcagViolations();
    }
  );

  test.each(["light", "dark"] as const)(
    "a persona's intro, byline and AI marker pass every rule, contrast included (%s)",
    async (scheme) => {
      render(EmbedApp, {
        config: config({
          persona: {
            name: "Sigge",
            avatar_icon_id: "11111111-1111-4111-8111-111111111111",
            avatar_in_launcher: false
          }
        }),
        publicId: "wgt_test",
        baseUrl: "http://localhost",
        hostOrigin: null,
        hostScheme: scheme
      });
      await expect.element(composer()).toBeVisible();
      await expectNoWidgetWcagViolations();

      await userEvent.click(suggestion());
      await releaseAnswer();
      await expect.element(page.getByText("widget_feedback_prompt")).toBeVisible();
      await expectNoWidgetWcagViolations();
    }
  );

  test("an error and the single-turn follow-up pass every rule", async () => {
    renderApp({ single_turn: true });
    fake.failNextAsk = true;
    await userEvent.click(suggestion());
    await expect.element(page.getByRole("alert")).toHaveTextContent("widget_error_generic");
    await expectNoWidgetWcagViolations();

    await expect.element(composer()).toHaveValue("Vad har biblioteket för öppettider?");
    await userEvent.click(page.getByRole("button", { name: "widget_send", exact: true }));
    await releaseAnswer();
    await expect.element(page.getByRole("button", { name: "widget_new_question" })).toBeVisible();
    await expectNoWidgetWcagViolations();
  });
});

describe("WidgetChat when text is enlarged or spaced out", () => {
  /** Texts as long as real widgets carry them. */
  const fullTexts = {
    title: "Fråga Sundsvalls kommun om bygglov och tillstånd",
    subtitle:
      "Du chattar med en AI-assistent. Svaren kan innehålla fel – kontrollera viktig information.",
    welcome: "Hej! Vad kan jag hjälpa dig med?",
    suggested_questions: [
      "Vad har biblioteket för öppettider?",
      "Hur ansöker jag om bygglov?",
      "När töms mitt sopkärl?",
      "Var kan jag parkera i centrum?"
    ],
    footer_text: "Läs om hur vi hanterar personuppgifter."
  };

  /** Elements that cut off their own content (overflow hidden or clip, content larger than the box). */
  function clipped(root: Element): string[] {
    const cuts = (value: string) => value === "hidden" || value === "clip";
    return Array.from(root.querySelectorAll<HTMLElement>("*"))
      .filter((element) => {
        // Visually hidden on purpose.
        if (element.closest(".sr-only")) return false;
        // Collapsed on purpose, with a control beside it that reveals the rest
        // (the two-line description): nothing is lost, 1.4.12 is kept.
        if (
          element.id &&
          root.querySelector(`[aria-controls="${element.id}"][aria-expanded="false"]`)
        ) {
          return false;
        }
        const style = getComputedStyle(element);
        return (
          (cuts(style.overflowX) && element.scrollWidth > element.clientWidth + 1) ||
          (cuts(style.overflowY) && element.scrollHeight > element.clientHeight + 1)
        );
      })
      .map((element) => element.outerHTML.slice(0, 80));
  }

  /** Nothing scrolls sideways and nothing is cut off; the composer can be reached. */
  async function expectReadable() {
    const chat = document.querySelector("[data-widget-chat]")!;
    expect(document.documentElement.scrollWidth).toBeLessThanOrEqual(window.innerWidth);
    expect(chat.scrollWidth).toBeLessThanOrEqual(chat.clientWidth);
    expect(clipped(chat)).toEqual([]);
    const textarea = composer().element() as HTMLElement;
    textarea.scrollIntoView();
    const box = textarea.getBoundingClientRect();
    expect(box.top).toBeGreaterThanOrEqual(0);
    expect(box.bottom).toBeLessThanOrEqual(window.innerHeight);
  }

  async function atViewport(width: number, height: number, body: () => Promise<void>) {
    const before = { width: window.innerWidth, height: window.innerHeight };
    await page.viewport(width, height);
    try {
      await body();
    } finally {
      await page.viewport(before.width, before.height);
    }
  }

  test("keeps the composer at the bottom when a phone keyboard shortens the panel", async () => {
    await atViewport(390, 360, async () => {
      renderApp();
      await expect.element(composer()).toBeVisible();
      const chat = document.querySelector<HTMLElement>("[data-widget-chat]")!;
      const footer = chat.querySelector("footer")!;
      expect(footer.querySelector(".widget-suggestions")).toBeNull();
      expect(chat.querySelector("main .widget-suggestions")).not.toBeNull();
      expect(footer.getBoundingClientRect().bottom).toBeCloseTo(
        chat.getBoundingClientRect().bottom,
        0
      );
      await userEvent.fill(composer(), "Min fråga");
      expect(footer.getBoundingClientRect().bottom).toBeCloseTo(
        chat.getBoundingClientRect().bottom,
        0
      );
      expect(chat.querySelector("main")!.getBoundingClientRect().height).toBeGreaterThan(100);
      await expectReadable();
    });
  });

  test("reflows at 320 px without scrolling sideways (1.4.10)", async () => {
    await atViewport(320, 480, async () => {
      renderApp({ texts: fullTexts });
      await expect.element(composer()).toBeVisible();
      await expectReadable();
      await userEvent.click(suggestion());
      await releaseAnswer();
      await expectReadable();
    });
  });

  test("clamps a long description to two lines and offers to show all of it", async () => {
    const long = "Du chattar med en AI-assistent som svarar utifrån kommunens egna texter. ".repeat(
      4
    );
    await atViewport(375, 700, async () => {
      renderApp({ texts: { ...config().texts, subtitle: long.trim() } });
      const toggle = page.getByRole("button", { name: "widget_subtitle_more" });
      await expect.element(toggle).toBeVisible();
      // WCAG 2.5.8: the control stays a 24 CSS px target whatever the root font size.
      expect(toggle.element().getBoundingClientRect().height).toBeGreaterThanOrEqual(24);
      const description = document.getElementById("widget-subtitle")!;
      // Visually two lines; the whole text stays in the document for screen readers.
      expect(description.scrollHeight).toBeGreaterThan(description.clientHeight);
      expect(description.textContent?.trim()).toBe(long.trim());
      await userEvent.click(toggle);
      const less = page.getByRole("button", { name: "widget_subtitle_less" });
      await expect.element(less).toHaveAttribute("aria-expanded", "true");
      await vi.waitFor(() =>
        expect(description.scrollHeight).toBeLessThanOrEqual(description.clientHeight + 1)
      );
      await expectReadable();
    });
  });

  test("keeps everything readable with WCAG text spacing (1.4.12)", async () => {
    // The spacing 1.4.12 requires content to survive, applied to everything.
    const spacing = document.createElement("style");
    spacing.textContent = `
      * { line-height: 1.5 !important; letter-spacing: 0.12em !important; word-spacing: 0.16em !important; }
      p { margin-bottom: 2em !important; }
    `;
    document.head.appendChild(spacing);
    try {
      await atViewport(400, 700, async () => {
        renderApp({ texts: fullTexts });
        await expect.element(composer()).toBeVisible();
        await expectReadable();
        await userEvent.click(suggestion());
        await releaseAnswer();
        await expectReadable();
      });
    } finally {
      spacing.remove();
    }
  });
});

describe("WidgetChat inside the loader's panel", () => {
  const HOST = "https://www.kommun.se";
  const layoutMessage = (full: boolean, expanded: boolean) => ({
    ns: "eneo-widget",
    v: 1,
    type: "layout",
    payload: { full, expanded }
  });

  /** What a loader on the host page would send; the test page runs in a frame too. */
  function fromLoader(data: unknown) {
    window.dispatchEvent(
      new MessageEvent("message", { data, origin: HOST, source: window.parent })
    );
  }

  function renderFramed() {
    return render(EmbedApp, {
      config: config(),
      publicId: "wgt_test",
      baseUrl: "http://localhost",
      hostOrigin: HOST,
      hostScheme: null
    });
  }

  const expandButton = () => page.getByRole("button", { name: "widget_expand" });
  const shrinkButton = () => page.getByRole("button", { name: "widget_collapse" });

  test("offers to enlarge only once a loader has reported the panel's layout", async () => {
    const posted = vi.spyOn(window.parent, "postMessage");
    try {
      renderFramed();
      // Framed: the header closes the panel, but a loader from before the
      // layout message cannot enlarge it, so nothing is offered yet.
      await expect.element(page.getByRole("button", { name: "widget_close" })).toBeVisible();
      expect(expandButton().query()).toBeNull();

      fromLoader(layoutMessage(false, false));
      await expect.element(expandButton()).toBeVisible();
      await userEvent.click(expandButton());
      expect(posted).toHaveBeenCalledWith({ ns: "eneo-widget", v: 1, type: "expand" }, HOST);

      // The loader confirms; the same control now shrinks, and keeps focus.
      fromLoader(layoutMessage(true, true));
      await expect.element(shrinkButton()).toBeVisible();
      expect(expandButton().query()).toBeNull();
      expect(document.activeElement).toBe(shrinkButton().element());
      // The icon alone is silent; a screen reader hears that it took effect.
      await vi.waitFor(() => expect(announced()).toBe("widget_expanded_announced"));
      await userEvent.click(shrinkButton());
      expect(posted).toHaveBeenCalledWith({ ns: "eneo-widget", v: 1, type: "collapse" }, HOST);

      fromLoader(layoutMessage(false, false));
      await expect.element(expandButton()).toBeVisible();
      await vi.waitFor(() => expect(announced()).toBe("widget_collapsed_announced"));
    } finally {
      posted.mockRestore();
    }
  });

  test("Escape in the enlarged chat shrinks it before a second Escape closes it", async () => {
    renderFramed();
    await expect.element(page.getByRole("button", { name: "widget_close" })).toBeVisible();
    fromLoader(layoutMessage(true, true));
    await expect.element(shrinkButton()).toBeVisible();
    const posted = vi.spyOn(window.parent, "postMessage");
    try {
      await userEvent.keyboard("{Escape}");
      expect(posted).toHaveBeenLastCalledWith({ ns: "eneo-widget", v: 1, type: "collapse" }, HOST);
      fromLoader(layoutMessage(false, false));
      await expect.element(expandButton()).toBeVisible();
      await userEvent.keyboard("{Escape}");
      expect(posted).toHaveBeenLastCalledWith({ ns: "eneo-widget", v: 1, type: "close" }, HOST);
    } finally {
      posted.mockRestore();
    }
  });

  test("the first layout is not announced", async () => {
    renderFramed();
    await expect.element(page.getByRole("button", { name: "widget_close" })).toBeVisible();
    fromLoader(layoutMessage(true, true));
    await expect.element(shrinkButton()).toBeVisible();
    // Long enough for the announcer's delay to have passed.
    await new Promise((resolve) => setTimeout(resolve, 300));
    expect(announced()).toBe("");
  });

  test("keeps the conversation and the composer in a readable column when wide", async () => {
    renderFramed();
    await expect.element(composer()).toBeVisible();
    const columns = document.querySelectorAll("[data-widget-chat] .widget-column");
    // One in the conversation, one around the composer; the header runs edge to edge.
    expect(columns).toHaveLength(2);
    // 42rem, whatever root size the embed page uses.
    const rem = parseFloat(getComputedStyle(document.documentElement).fontSize);
    for (const column of columns) {
      expect(getComputedStyle(column).maxWidth).toBe(`${42 * rem}px`);
    }
    expect(document.querySelector("[data-widget-chat] header .widget-column")).toBeNull();
  });

  test("offers nothing on a small screen that already fills the viewport", async () => {
    renderFramed();
    await expect.element(page.getByRole("button", { name: "widget_close" })).toBeVisible();
    fromLoader(layoutMessage(true, false));
    // A later message is handled; the control is not merely slow to appear.
    fromLoader({ ns: "eneo-widget", v: 1, type: "theme", payload: { scheme: "dark" } });
    await vi.waitFor(() => expect(document.documentElement.dataset.theme).toBe("dark"));
    expect(expandButton().query()).toBeNull();
    expect(shrinkButton().query()).toBeNull();
  });

  test("ignores a layout from anywhere but the host page", async () => {
    renderFramed();
    await expect.element(page.getByRole("button", { name: "widget_close" })).toBeVisible();
    window.dispatchEvent(
      new MessageEvent("message", {
        data: layoutMessage(false, false),
        origin: "https://evil.example",
        source: window.parent
      })
    );
    fromLoader({ ns: "eneo-widget", v: 1, type: "theme", payload: { scheme: "dark" } });
    await vi.waitFor(() => expect(document.documentElement.dataset.theme).toBe("dark"));
    expect(expandButton().query()).toBeNull();
  });

  test("the enlarged chat's header passes axe", async () => {
    renderFramed();
    await expect.element(page.getByRole("button", { name: "widget_close" })).toBeVisible();
    fromLoader(layoutMessage(true, true));
    await expect.element(shrinkButton()).toBeVisible();
    expect(await violations()).toEqual([]);
  });
});
