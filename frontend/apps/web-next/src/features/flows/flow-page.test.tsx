// @vitest-environment jsdom
import type { ChatView as ConversationView } from "@/features/chat/chat-view";
import { focusManager } from "@tanstack/react-query";
import { act, cleanup, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { Suspense, useEffect, useRef } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { expectNoAxeViolations } from "@/test/axe";
import { openMenuOnRelease, tap } from "@/test/menus";
import type { Permission } from "@/lib/auth/permissions";
import { renderInApp, testAppContext, testQueryClient } from "@/test/render";
import { resetNavigation, setRoute } from "@/test/navigation";
import { setViewport } from "@/test/setup-dom";
import { makeSpace } from "@/features/spaces/testing/space-fixture";
import { makeAssistant, makeKindOption, makeKindPlace } from "./editor/testing/fixtures";
import { flowPermissions, makeFlow, makeStep } from "./flow-fixtures";
import { flowKeys, type FlowPublic } from "./flows-api";
import { makeContract } from "./runs/run-fixtures";
import { flowSuggestionKeys } from "./flow-suggestions";
import messages from "@/lib/i18n/messages/sv.json";
import { FlowPage } from "./flow-page";
import type { FlowDiagram } from "./flow-diagram";
import { FlowChangeCard } from "./chat/flow-change-card";

/**
 * A narrow window on a computer. A phone (narrow and touched) gets the lean page, tested in
 * flow-phone-page.test.tsx; the workspace's one-view-at-a-time layout is what a desktop window
 * dragged narrow shows.
 */
const NARROW_WINDOW = { width: 390, height: 844, pointer: "fine" } as const;

type Reply = { data?: unknown; error?: unknown; response: Response };

const ok = (data: unknown): Reply => ({ data, response: new Response(null, { status: 200 }) });
const refused = (status: number, body: Record<string, unknown>): Reply => ({
  error: { eneo_error_code: 9007, ...body },
  response: new Response(null, { status })
});

const state = vi.hoisted(() => ({
  announce: vi.fn(),
  toastSuccess: vi.fn(),
  toastWarning: vi.fn(),
  flow: null as unknown,
  failedAssistant: null as string | null,
  chat: null as unknown,
  tool: { toolName: "update_step", structuredContent: null as Record<string, unknown> | null },
  chatBody: null as React.ReactNode,
  chatWork: undefined as ((active: boolean) => void) | undefined,
  editor: null as unknown,
  publish: null as unknown,
  runs: null as unknown,
  unpublish: null as unknown,
  mode: null as unknown,
  kinds: null as unknown,
  suggestions: null as unknown,
  // The suggestions measured over the latest runs (`?runs=`).
  measured: null as unknown,
  apply: null as unknown,
  // The answers to a dismissal (`POST .../dismissal/`) and to taking one back (`DELETE`).
  dismiss: null as unknown,
  restore: null as unknown,
  dirty: false,
  // What went into the chat's composer, text and pills (by the value they send) in order.
  inserted: [] as string[],
  composer: {
    startLineAtEnd: vi.fn(),
    insertText: (text: string) => state.inserted.push(text),
    insertToken: (token: { value: string }) => state.inserted.push(token.value)
  },
  /** The step assistants' prompts by assistant id; null leaves the reads unanswered. */
  prompts: null as Record<string, string> | null
}));

const ASSISTANT = "/api/v1/flows/{id}/assistants/{assistant_id}/";

const api = vi.hoisted(() => ({
  GET: vi.fn(
    async (
      path: string,
      init?: { params?: { query?: { runs?: number }; path?: { assistant_id?: string } } }
    ) => {
      if (path === "/api/v1/flows/{id}/") return state.flow;
      if (path === "/api/v1/flows/{id}/assistants/{assistant_id}/" && state.prompts) {
        const id = init?.params?.path?.assistant_id ?? "";
        if (state.failedAssistant === id) return refused(503, { message: "Unavailable" });
        return {
          data: makeAssistant({
            id,
            prompt: { text: state.prompts[id] ?? "" } as ReturnType<typeof makeAssistant>["prompt"]
          }),
          response: new Response(null, { status: 200 })
        };
      }
      if (path === "/api/v1/flows/{id}/runs/") return state.runs;
      if (path === "/api/v1/flows/{id}/run-contract/") return ok(makeContract());
      if (path === "/api/v1/flows/{id}/step-kinds/") return state.kinds;
      if (path === "/api/v1/flows/{id}/suggestions/") {
        return init?.params?.query?.runs ? state.measured : state.suggestions;
      }
      if (path === "/api/v1/assistants/{id}/") {
        return {
          data: { id: "assistant-chat", name: "Medborgarbrev", mcp_servers: [] },
          response: new Response()
        };
      }
      if (path === "/api/v1/conversations/{session_id}/") {
        return { data: { id: "session-1", name: "", messages: [] }, response: new Response() };
      }
      return { data: undefined, response: new Response() };
    }
  ),
  POST: vi.fn(async (path: string) => {
    if (path === "/api/v1/flows/{id}/authoring-chat/") return state.chat;
    if (path === "/api/v1/flows/{id}/publish/") return state.publish;
    if (path === "/api/v1/flows/{id}/security-classification/preview") return ok({ steps: [] });
    if (path === "/api/v1/flows/{id}/unpublish/") return state.unpublish;
    if (path === "/api/v1/flows/{id}/suggestions/apply/") return state.apply;
    if (path === "/api/v1/flows/{id}/suggestions/{fingerprint}/dismissal/") return state.dismiss;
    return { data: undefined, response: new Response() };
  }),
  PATCH: vi.fn(async (path: string) => {
    if (path === "/api/v1/flows/{id}/editor/") return state.editor;
    if (path === "/api/v1/flows/{id}/authoring-chat/{session_id}/") return state.mode;
    return { data: undefined, response: new Response() };
  }),
  PUT: vi.fn(),
  DELETE: vi.fn(async (path: string) => {
    if (path === "/api/v1/flows/{id}/suggestions/{fingerprint}/dismissal/") return state.restore;
    return { data: undefined, response: new Response(null, { status: 204 }) };
  })
}));

vi.mock("@/lib/api/browser", () => ({ browserApi: api }));
vi.mock("./flow-diagram-view", () => ({
  default: ({ diagram }: { diagram: FlowDiagram }) => (
    <p data-links={diagram.edges.map(({ source, target }) => `${source}-${target}`).join(" ")}>
      {diagram.description}
    </p>
  )
}));
vi.mock("@/lib/navigation", () => import("@/test/navigation"));
vi.mock("@/lib/toast", async (importOriginal) => {
  const { toast } = await importOriginal<typeof import("@/lib/toast")>();
  return { toast: { ...toast, success: state.toastSuccess, warning: state.toastWarning } };
});
vi.mock("@astryxdesign/core/hooks", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@astryxdesign/core/hooks")>()),
  useAnnounce: () => state.announce
}));
// The conversation itself is the chat feature's; the page only follows what it reports.
vi.mock("@/features/chat/chat-view", async () => {
  const { useEffect } = await import("react");
  return {
    // The stub shows what the flow page puts in the composer's footer (the
    // Fråga/Redigera picker) and its placeholder, and offers the callbacks.
    // It reports a composer that records what is put into it, as the real
    // one does through `references.onComposer`.
    ChatView: function ChatView({
      onWorkChange,
      onToolCallFinished,
      onAnswerFinished,
      sendUnavailable,
      footerActions,
      placeholder,
      references
    }: {
      onWorkChange?: (active: boolean) => void;
      onToolCallFinished: (
        call: typeof state.tool & {
          serverName: string;
          isInternal: boolean;
          state: string;
          resultStatus: string;
        }
      ) => void;
      onAnswerFinished: () => void;
      sendUnavailable?: string | null;
      footerActions?: React.ComponentProps<typeof ConversationView>["footerActions"];
      placeholder?: string;
      references?: { onComposer?: (input: unknown) => void };
    }) {
      useEffect(() => {
        state.chatWork = onWorkChange;
        references?.onComposer?.(state.composer);
        return () => references?.onComposer?.(null);
      }, [references, onWorkChange]);
      return (
        <div>
          <button
            type="button"
            onClick={() =>
              onToolCallFinished({
                ...state.tool,
                serverName: "flows",
                isInternal: true,
                state: "output-available",
                resultStatus: "succeeded"
              })
            }
          >
            Verktyg klart
          </button>
          <button type="button" onClick={onAnswerFinished}>
            Svar klart
          </button>
          {state.chatBody}
          {sendUnavailable}
          {footerActions?.(false, false, "")}
          <p>{placeholder}</p>
        </div>
      );
    }
  };
});
// The editor is its own tests'; the page owns where it is (?step=) and what
// it opens. Native navigation and the real dirty editor are tested together
// in flow-page.navigation.test.tsx.
vi.mock("./editor/flow-step-editor", async () => {
  return {
    FlowStepEditor: function FlowStepEditor({
      stepId,
      onCancel,
      navigation,
      suggestionFix,
      suggestionRuns,
      anchorRequest
    }: {
      stepId: string;
      anchorRequest?: { anchor: string } | null;
      onCancel: () => void;
      navigation: { next: { id: string } | null; onGo: (id: string) => void };
      suggestionFix?: {
        onFix: (fingerprints: string[]) => Promise<number | null>;
        pending: boolean;
      };
      suggestionRuns?: number;
    }) {
      const next = navigation.next;
      // Like the editor: each request moves focus to its field.
      const field = useRef<HTMLInputElement>(null);
      useEffect(() => {
        if (anchorRequest) field.current?.focus();
      }, [anchorRequest]);
      return (
        <div>
          <p>Redigerar {stepId}</p>
          {anchorRequest ? (
            <>
              <p>Vid fältet {anchorRequest.anchor}</p>
              <input ref={field} aria-label={`Fältet ${anchorRequest.anchor}`} />
            </>
          ) : null}
          {suggestionRuns ? <p>Förslagen räknas med {suggestionRuns} körningar</p> : null}
          {suggestionFix ? (
            <button
              type="button"
              disabled={suggestionFix.pending}
              onClick={() => void suggestionFix.onFix(["e".repeat(64)])}
            >
              Åtgärda i steget
            </button>
          ) : null}
          <button type="button" onClick={onCancel}>
            Alla steg
          </button>
          <button type="button" disabled={!next} onClick={() => next && navigation.onGo(next.id)}>
            Nästa
          </button>
        </div>
      );
    }
  };
});
vi.mock("@/features/spaces/use-space", async () => {
  const { useSpaceFromQuery } = await import("@/features/spaces/testing/space-query");
  const { makeSpace: space } = await import("@/features/spaces/testing/space-fixture");
  return {
    useSpace: () => useSpaceFromQuery(() => space({})),
    // The step editor's own provider; the page's space serves it here.
    SpaceProvider: ({ children }: { children: React.ReactNode }) => children
  };
});

const steps = [
  makeStep(1, { user_description: "Sammanfatta" }),
  makeStep(2, { user_description: "Skriv svar" })
];

/** One `duplicate_read` on step 2, reading step 1 as its input and in its prompt. */
const DUPLICATE_READ = {
  code: "duplicate_read",
  fingerprint: "f".repeat(64),
  steps: ["step-2", "step-1"],
  params: {
    producer_step_order: 1,
    producer_step_id: "step-1",
    contained: false,
    redundant_reads: [1],
    reads: [
      { channel: "input", site: "input_source", selector: [] },
      { channel: "prompt", site: "assistant_prompt:step_1.output.text", selector: [] }
    ]
  },
  message: "Step 2 reads step 1 twice.",
  impact: { basis: "definition", level: "high" },
  fix: { kind: "patch" }
};

const suggestions = (revision: number, items: unknown[]) =>
  ok({ flow_id: "flow-1", draft_revision: revision, items });

/** The duplicate once an editor of the flow dismissed it, as the core lists it. */
const DISMISSED_DUPLICATE = {
  ...DUPLICATE_READ,
  dismissed: { dismissed_by: "user-1", dismissed_at: "2026-10-25T09:30:00Z" }
};
const withDismissed = (revision: number, items: unknown[]) =>
  ok({ flow_id: "flow-1", draft_revision: revision, dismissed_count: 1, items });
/** The core's answer to a dismissal. */
const DISMISSAL = ok({
  flow_id: "flow-1",
  fingerprint: DUPLICATE_READ.fingerprint,
  code: "duplicate_read",
  dismissed_by: "user-1",
  dismissed_at: "2026-10-25T09:30:00Z"
});

/** What the page posted to dismiss suggestions: the path's fingerprint and the body. */
function dismissals() {
  return api.POST.mock.calls
    .filter(([path]) => path === "/api/v1/flows/{id}/suggestions/{fingerprint}/dismissal/")
    .map((call) => {
      const init = (call as unknown as [string, { params: { path: unknown }; body: unknown }])[1];
      return { path: init.params.path, body: init.body };
    });
}

/** "Ignorera" of the suggestion on step 2's card, its list and row opened. */
async function cardDismiss() {
  const second = screen.getByRole("article", { name: "Steg 2 Skriv svar" });
  fireEvent.click(await within(second).findByRole("button", { name: /^\d+ förslag/ }));
  fireEvent.click(within(second).getByRole("button", { name: /^Mer om/ }));
  const button = within(second).getByRole("button", { name: /^Ignorera ”/ });
  button.focus();
  return button;
}

/** Another patch suggestion on step 2, for "Granska ändringar". */
const SECOND_DUPLICATE = { ...DUPLICATE_READ, fingerprint: "d".repeat(64) };

/** The core's answer to a fix: the flow at its new revision and what became of each. */
const fixed = (applied: string[], skipped: string[] = []) =>
  ok({ flow: makeFlow({ draft_revision: 5, steps }), applied, skipped });

function applyBodies() {
  return api.POST.mock.calls
    .filter(([path]) => path === "/api/v1/flows/{id}/suggestions/apply/")
    .map((call) => (call as unknown as [string, { body: unknown }])[1].body);
}

const suggestionReads = () =>
  api.GET.mock.calls.filter(([path]) => path === "/api/v1/flows/{id}/suggestions/").length;

/** The suggestion reads by the runs they measured: 0 for the definition alone. */
const suggestionRuns = () =>
  api.GET.mock.calls
    .filter(([path]) => path === "/api/v1/flows/{id}/suggestions/")
    .map(([, init]) => init?.params?.query?.runs ?? 0);

/** The revision's suggestions measured over the latest runs: the duplicate, with its cost. */
const measuredSuggestions = (revision: number) =>
  ok({
    flow_id: "flow-1",
    draft_revision: revision,
    runs: { requested: 10, counted: 8, left_out: 0 },
    items: [
      {
        ...DUPLICATE_READ,
        impact: {
          basis: "runs",
          level: "high",
          tokens_per_run: 1840,
          run_count: 8,
          version: 3,
          step_changed_since: false
        }
      }
    ]
  });

/** The "Åtgärda direkt" of the suggestion on step 2's card, by its role and name, its list opened. */
async function cardFix() {
  const second = screen.getByRole("article", { name: "Steg 2 Skriv svar" });
  fireEvent.click(await within(second).findByRole("button", { name: /^\d+ förslag/ }));
  return within(second).findByRole("button", { name: /^Åtgärda direkt ”/ });
}

/** The step list, with the suggestions summary at its top. */
const stepsRegion = () => screen.getByRole("region", { name: "Steg" });
/** "Före publicering". */
const draftCheck = () => screen.getByRole("region", { name: "Före publicering" });

/** The flow's chat, opened for someone who may edit. */
const CHAT = { flow_id: "flow-1", assistant_id: "assistant-chat", session_id: "session-1" };

/** Posts that open the chat and check the draft; anything else would be news. */
const OPENING_POSTS = [
  "/api/v1/flows/{id}/authoring-chat/",
  "/api/v1/flows/{id}/security-classification/preview"
];

/** A finished run of the flow: a flow with one has something to measure the suggestions over. */
const RUN = {
  id: "run-1",
  flow_id: "flow-1",
  flow_version: 3,
  tenant_id: "tenant-1",
  trace_id: "trace-1",
  status: "completed",
  purpose: "production",
  principal_type: "user",
  revision: 3,
  dispatch_attempt_count: 1,
  created_at: "2026-10-21T08:00:00Z",
  started_at: "2026-10-21T08:00:02Z",
  finished_at: "2026-10-21T08:01:07Z",
  updated_at: "2026-10-21T08:01:07Z"
};

/** What the page posted, by path. */
const posted = () => api.POST.mock.calls.map(([path]) => path);

beforeEach(() => {
  state.flow = ok(makeFlow({ steps }));
  state.suggestions = suggestions(4, []);
  state.runs = ok({ count: 1, items: [RUN], has_more: false });
  state.inserted = [];
  state.tool = { toolName: "update_step", structuredContent: null };
  state.chatBody = null;
  state.failedAssistant = null;
  state.chatWork = undefined;
  state.dirty = false;
  // Without edit access the chat is not offered; most tests are about the definition.
  state.chat = refused(403, { code: "insufficient_space_permission", message: "No." });
});

afterEach(() => {
  cleanup();
  // Astryx's own announcements (an empty flow's empty state) leave a live
  // region with role="alert" on the body, which a later test's alert query would find.
  document.querySelectorAll("[data-astryx-live-region]").forEach((region) => region.remove());
  vi.clearAllMocks();
  resetNavigation();
  window.history.replaceState(null, "", "/");
  vi.useRealTimers();
  state.prompts = null;
});

function assistantReads() {
  return api.GET.mock.calls.filter(([path]) => path === ASSISTANT).length;
}

function renderPage(
  flow: FlowPublic = makeFlow({ steps }),
  permissions: Permission[] = ["flows_view", "flows_manage"],
  space = makeSpace({})
) {
  const queryClient = testQueryClient();
  queryClient.setQueryData(flowKeys.flow(flow.id), flow);
  queryClient.setQueryData(["spaces", "space-1"], space);
  return renderInApp(
    <Suspense>
      <FlowPage flowId={flow.id} />
    </Suspense>,
    {
      queryClient,
      appContext: testAppContext({ permissions })
    }
  );
}

function editorBody() {
  const call = api.PATCH.mock.calls.find(([path]) => path === "/api/v1/flows/{id}/editor/");
  return (call as unknown as [string, { body: unknown }] | undefined)?.[1].body;
}

describe("FlowPage", () => {
  it("shows the definition beside the chat", async () => {
    const { container } = renderPage();
    expect(screen.getByRole("heading", { level: 1, name: "Medborgarbrev" })).toBeTruthy();
    expect(screen.getByText("Utkast")).toBeTruthy();
    expect(screen.getByRole("region", { name: "Flödet" })).toBeTruthy();
    expect(screen.getByRole("tab", { name: "Definition", selected: true })).toBeTruthy();
    expect(screen.getByRole("heading", { level: 2, name: "Steg" })).toBeTruthy();
    expect(await screen.findByText("Chatten är inte tillgänglig")).toBeTruthy();
    await expectNoAxeViolations(container);
  });

  it("offers a handle to resize the chat beside the definition, not on a phone", async () => {
    renderPage();
    const handle = screen.getByRole("separator", { name: "Ändra storlek på chatten" });
    expect(handle.getAttribute("aria-orientation")).toBe("vertical");
    expect(handle.getAttribute("aria-valuemin")).toBe("352");
    expect(handle.tabIndex).toBe(0);

    act(() => setViewport(NARROW_WINDOW));
    expect(screen.queryByRole("separator", { name: "Ändra storlek på chatten" })).toBeNull();
    // The chat is one of the tabbed views there, laid out by the stylesheet alone.
    expect(screen.getByRole("tabpanel", { name: messages.flows_view_chat }).style.width).toBe("");
  });

  it("moves a step through the editor, fenced on the revision on screen", async () => {
    state.editor = ok(
      makeFlow({
        draft_revision: 5,
        steps: [
          { ...steps[1]!, step_order: 1 },
          { ...steps[0]!, step_order: 2 }
        ]
      })
    );
    renderPage();
    fireEvent.click(screen.getByRole("button", { name: "Flytta ner Steg 1: Sammanfatta" }));

    await waitFor(() =>
      expect(state.announce).toHaveBeenCalledWith("Steg 1: Sammanfatta flyttades till plats 2")
    );
    expect(editorBody()).toEqual({
      step_order: [{ step_id: "step-2" }, { step_id: "step-1" }],
      definition: {},
      expected_revision: 4
    });
    const firstStep = screen.getAllByRole("article")[0]!;
    expect(within(firstStep).getByText("Skriv svar")).toBeTruthy();
  });

  it("saves the draft check's repair of a read of a removed step as a step edit", async () => {
    const broken = {
      ...steps[1]!,
      input_bindings: { question: "Om {{step_3_deleted.output.text}}" }
    };
    const repaired = { ...steps[1]!, input_bindings: { question: "Om {{step_1.output.text}}" } };
    state.editor = ok(makeFlow({ draft_revision: 5, steps: [steps[0]!, repaired] }));
    renderPage(makeFlow({ steps: [steps[0]!, broken] }));

    fireEvent.click(
      await screen.findByRole("button", {
        name: "Välj vad som ska användas i stället för {{step_3_deleted.output.text}} i Steg 2: Skriv svar"
      })
    );
    fireEvent.click(await screen.findByRole("menuitem", { name: /Steg 1: Sammanfatta/ }));

    await waitFor(() =>
      expect(state.announce).toHaveBeenCalledWith("Hänvisningen i Steg 2: Skriv svar är ersatt.")
    );
    expect(editorBody()).toEqual({
      step_edits: [
        {
          step_id: "step-2",
          changes: { input_bindings: { question: "Om {{step_1.output.text}}" } }
        }
      ],
      definition: {},
      expected_revision: 4
    });
  });

  it("adds the step that names the speakers from the shortcut after the transcription", async () => {
    const transcribe = makeStep(1, {
      user_description: "Transkribera",
      input_type: "audio",
      output_mode: "transcribe_only"
    });
    const wizard = { transcription_enabled: true, transcription_speaker_service: { id: "svc-1" } };
    const flow = makeFlow({ steps: [transcribe], metadata_json: { wizard } });
    state.editor = ok(
      makeFlow({
        draft_revision: 5,
        steps: [transcribe, makeStep(2, { output_mode: "speaker_mapping", output_type: "json" })],
        metadata_json: { wizard }
      })
    );
    const space = makeSpace({
      overrides: {
        transcription_services: [
          {
            id: "svc-1",
            name: "Talare",
            available: true,
            meets_security_classification: true,
            is_default: true
          }
        ]
      }
    });
    // The core allows the speaker step after the transcription, configured to read it.
    const speakers = makeKindOption("speakers", {
      configuration: {
        output_mode: "speaker_mapping",
        output_type: "json",
        review_policy: { mode: "edit" },
        output_config: { speaker_mapping: { participants_field: null } }
      }
    });
    state.kinds = ok({
      flow_id: "flow-1",
      draft_revision: 4,
      insertions: [makeKindPlace(2, [speakers])],
      steps: []
    });
    renderPage(flow, undefined, space);

    expect(await screen.findByText("Vill du granska transkriptet?")).toBeTruthy();
    expect(api.GET).toHaveBeenCalledWith("/api/v1/flows/{id}/step-kinds/", {
      params: { path: { id: "flow-1" }, query: { position: 2 } }
    });
    fireEvent.click(
      screen.getByRole("button", {
        name: "Lägg till ett steg som granskar transkriptet efter Steg 1: Transkribera"
      })
    );

    await waitFor(() => expect(state.announce).toHaveBeenCalledWith("Steget lades till"));
    expect(editorBody()).toMatchObject({
      expected_revision: 4,
      step_order: [{ step_id: "step-1" }, { new_step: 0 }],
      new_steps: [
        {
          name: "Granska transkript",
          configuration: {
            output_mode: "speaker_mapping",
            output_config: { speaker_mapping: { participants_field: "deltagare" } }
          }
        }
      ],
      definition: {
        metadata_json: {
          form_schema: { fields: [{ name: "deltagare", label: "Deltagare", type: "list" }] }
        }
      }
    });
    expect(screen.queryByText("Vill du granska transkriptet?")).toBeNull();
  });

  it("explains a refused removal by the step that reads the removed one", async () => {
    state.editor = refused(400, {
      code: "flow_step_read_lost_producer",
      message: "Skriv svar (step 2) reads a step this change removes: step 1 in its prompt.",
      context: { step_id: "step-2", step_order: 2, site: "prompt", reads_step: 1 }
    });
    renderPage();
    const trigger = screen.getByRole("button", { name: "Fler åtgärder för Steg 1: Sammanfatta" });
    fireEvent.click(trigger);
    const menu = document.getElementById(trigger.getAttribute("aria-controls") ?? "")!;
    fireEvent.click(within(menu).getByRole("menuitem", { name: "Ta bort steg" }));
    const dialog = await screen.findByRole("alertdialog", { name: "Ta bort steget?" });
    fireEvent.click(within(dialog).getByRole("button", { name: "Ta bort steg" }));

    const alert = await screen.findByRole("alert");
    expect(within(alert).getByText("Ändringen sparades inte")).toBeTruthy();
    expect(
      within(alert).getByText(/Steg 2: Skriv svar läser Steg 1: Sammanfatta i sin instruktion/)
    ).toBeTruthy();
    expect(editorBody()).toMatchObject({ step_order: [{ step_id: "step-2" }] });
  });

  it("reloads a draft that changed elsewhere and says so", async () => {
    state.editor = refused(400, { code: "stale_revision", message: "Stale." });
    state.flow = ok(makeFlow({ draft_revision: 7, steps }));
    renderPage();
    fireEvent.click(screen.getByRole("button", { name: "Flytta upp Steg 2: Skriv svar" }));

    expect(await screen.findByText("Flödet hade ändrats")).toBeTruthy();
    await waitFor(() =>
      expect(api.GET).toHaveBeenCalledWith("/api/v1/flows/{id}/", expect.anything())
    );
  });

  it("adds from the list before a last step that sends, also on a draft read again after another author's insert", async () => {
    const first = makeStep(1, { user_description: "Sammanfatta" });
    const sender = (order: number) =>
      makeStep(order, {
        id: "step-send",
        user_description: "Skicka",
        output_mode: "http_post",
        output_config: { url: "https://mottagare.example.org/in", auth: { mode: "none" } }
      });
    // Another author's step, inserted before the one that sends while the dialog was open.
    const other = makeStep(2, { id: "step-other", user_description: "Granska" });
    const added = makeStep(3, { id: "step-new", user_description: "Sammanfatta 2" });
    state.kinds = ok({
      flow_id: "flow-1",
      draft_revision: 4,
      insertions: [makeKindPlace(2), makeKindPlace(3)],
      steps: []
    });
    state.editor = refused(400, { code: "stale_revision", message: "Stale." });
    renderPage(makeFlow({ steps: [first, sender(2)] }));

    fireEvent.click(within(stepsRegion()).getByRole("button", { name: messages.flows_add_step }));
    const dialog = await screen.findByRole("dialog", { name: messages.flow_step_editor_add_title });
    fireEvent.click(await within(dialog).findByRole("button", { name: "Lägg till Sammanfatta" }));
    state.flow = ok(makeFlow({ draft_revision: 5, steps: [first, other, sender(3)] }));
    fireEvent.click(
      await within(dialog).findByRole("button", { name: messages.flow_step_editor_reload })
    );
    await waitFor(() =>
      expect(
        within(dialog).queryByRole("button", { name: messages.flow_step_editor_reload })
      ).toBeNull()
    );
    state.editor = ok(makeFlow({ draft_revision: 6, steps: [first, other, added, sender(4)] }));
    fireEvent.click(await within(dialog).findByRole("button", { name: "Lägg till Sammanfatta" }));

    await waitFor(() => expect(state.announce).toHaveBeenCalledWith("Steget lades till"));
    const patches = api.PATCH.mock.calls.filter(([path]) => path === "/api/v1/flows/{id}/editor/");
    expect((patches.at(-1) as unknown as [string, { body: unknown }])[1].body).toMatchObject({
      expected_revision: 5,
      step_order: [
        { step_id: "step-1" },
        { step_id: "step-other" },
        { new_step: 0 },
        { step_id: "step-send" }
      ]
    });
    // Focus goes to the step this add made, not to the other author's.
    await waitFor(() =>
      expect(document.activeElement).toBe(
        screen.getByRole("button", { name: "Redigera Steg 3: Sammanfatta 2" })
      )
    );
  });

  it.each(["Definition", "Körningar"])(
    "reveals the empty step list from chat over %s",
    async (tab) => {
      setViewport(NARROW_WINDOW);
      state.runs = ok({ count: 0, items: [], has_more: false });
      renderPage(makeFlow({ steps: [] }));
      fireEvent.click(screen.getByRole("tab", { name: tab }));
      await screen.findByRole("tab", { name: tab, selected: true });
      fireEvent.click(screen.getByRole("tab", { name: messages.flows_view_chat }));
      fireEvent.click(screen.getByRole("button", { name: "Publicera" }));

      expect(await screen.findByText(messages.flows_publish_needs_steps)).toBeTruthy();
      await screen.findByRole("tab", { name: "Definition", selected: true });
      expect(document.activeElement).toBe(
        screen.getByRole("heading", { name: messages.flows_steps_heading })
      );
      expect(posted()).not.toContain("/api/v1/flows/{id}/publish/");
    }
  );

  it("publishes the revision on screen and puts a refusal on the step it names", async () => {
    state.publish = refused(400, {
      code: "typed_io_tool_not_allowed",
      message: "Tool not allowed.",
      context: { step_order: 2, refusal: "space" }
    });
    renderPage();
    fireEvent.click(screen.getByRole("button", { name: "Publicera" }));

    const alert = await screen.findByRole("alert");
    expect(within(alert).getByText("Flödet publicerades inte")).toBeTruthy();
    expect(within(alert).getByText(/^Steg 2: Skriv svar: /)).toBeTruthy();
    expect(api.POST).toHaveBeenCalledWith("/api/v1/flows/{id}/publish/", {
      params: { path: { id: "flow-1" }, query: { expected_revision: 4 } }
    });
    // The step it names is one press away.
    fireEvent.click(screen.getByRole("button", { name: "Öppna Steg 2: Skriv svar" }));
    expect(await screen.findByText("Redigerar step-2")).toBeTruthy();
  });

  it("names the read publish refused, opens the step at it, and stops calling the draft ready", async () => {
    state.prompts = { "assistant-1": "Sammanfatta brevet.", "assistant-2": "Skriv ett svar." };
    state.publish = refused(400, {
      code: "flow_input_binding_invalid_step_reference",
      message: "Step 2 references unknown step 'datun'.",
      context: { step_order: 2, field: "prompt", reference: "datun" }
    });
    renderPage();
    expect(await within(draftCheck()).findByText("Redo att publicera")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Publicera" }));

    const alert = await screen.findByRole("alert");
    expect(
      within(alert).getByText(
        "Steg 2: Skriv svar: Steget läser {{datun}} i sin instruktion, men inget i flödet heter så. Välj en variabel med Infoga variabel."
      )
    ).toBeTruthy();
    // The check saw nothing; the core did. The two do not contradict each other.
    expect(within(draftCheck()).queryByText("Redo att publicera")).toBeNull();
    expect(
      within(draftCheck()).getByText("Publiceringen nekades. Se meddelandet ovan.")
    ).toBeTruthy();
    // One press opens the step at the instruction.
    fireEvent.click(screen.getByRole("button", { name: "Öppna Steg 2: Skriv svar" }));
    expect(await screen.findByText("Redigerar step-2")).toBeTruthy();
    expect(screen.getByText("Vid fältet prompt")).toBeTruthy();
    const field = screen.getByRole("textbox", { name: "Fältet prompt" });
    await waitFor(() => expect(document.activeElement).toBe(field));
    // With the step open, the notice still takes focus back to the field.
    field.blur();
    fireEvent.click(screen.getByRole("button", { name: messages.flows_notice_go_to_field }));
    await waitFor(() => expect(document.activeElement).toBe(field));
  });

  it("holds publishing while speakers are on and no service is chosen to label them", async () => {
    state.prompts = { "assistant-1": "" };
    const flow = makeFlow({
      steps: [
        makeStep(1, {
          user_description: "Transkribera",
          input_type: "audio",
          output_mode: "transcribe_only"
        })
      ],
      metadata_json: {
        wizard: { transcription_enabled: true, transcription_model: { id: "whisper" } }
      }
    });
    const space = makeSpace({
      overrides: {
        transcription_models: [{ id: "whisper", name: "kb-whisper-large" }],
        transcription_services: [
          {
            id: "svc-1",
            name: "Talare",
            available: true,
            meets_security_classification: true,
            is_default: true
          }
        ]
      }
    });
    renderPage(flow, undefined, space);

    expect(
      await within(draftCheck()).findByText(
        "Välj en tjänst under Ordtider och talare, eller slå av Märk talare."
      )
    ).toBeTruthy();
    expect(within(draftCheck()).queryByText("Redo att publicera")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Publicera" }));
    const alert = await screen.findByRole("alert");
    expect(within(alert).getByText("1 sak hindrar publicering")).toBeTruthy();
    expect(api.POST).not.toHaveBeenCalledWith("/api/v1/flows/{id}/publish/", expect.anything());
  });

  it("says which service to choose when publish is refused for speakers without one", async () => {
    state.publish = refused(400, {
      code: "flow_speaker_service_not_chosen",
      message: "Choose which speaker identification service the flow uses.",
      context: { issue_code: "flow_speaker_service_not_chosen" }
    });
    renderPage();
    fireEvent.click(screen.getByRole("button", { name: "Publicera" }));

    const alert = await screen.findByRole("alert");
    expect(within(alert).getByText("Flödet publicerades inte")).toBeTruthy();
    expect(
      within(alert).getByText(
        "Välj vilken tjänst som ska märka talarna under Ordtider och talare. Om inget steg kräver talare kan du också slå av Märk talare."
      )
    ).toBeTruthy();
    expect(within(alert).queryByText(messages.request_failed)).toBeNull();
  });

  it("puts focus on Kör flödet once published, where Publicera was", async () => {
    state.publish = ok(makeFlow({ steps, published_version: 1 }));
    renderPage();
    const publish = screen.getByRole("button", { name: "Publicera" });
    publish.focus();
    fireEvent.click(publish);
    const run = await screen.findByRole("button", { name: "Kör flödet" });
    await waitFor(() => expect(document.activeElement).toBe(run));
  });

  it("keeps one order, empty or not: the check, the steps, then the settings", () => {
    const settingsLast = () => {
      const settings = screen.getByRole("region", { name: messages.flows_settings_heading });
      return stepsRegion().compareDocumentPosition(settings) & Node.DOCUMENT_POSITION_FOLLOWING;
    };
    renderPage();
    expect(
      draftCheck().compareDocumentPosition(stepsRegion()) & Node.DOCUMENT_POSITION_FOLLOWING
    ).toBeTruthy();
    expect(settingsLast()).toBeTruthy();
    cleanup();
    renderPage(makeFlow({ steps: [] }));
    expect(settingsLast()).toBeTruthy();
  });

  it("offers the header's way to the settings only where they are not on screen", async () => {
    renderPage();
    // Beside the definition the section's own "Ändra inställningar" is the way.
    expect(screen.queryByRole("button", { name: messages.flows_settings_heading })).toBeNull();
    const edit = screen.getByRole("button", { name: messages.flows_settings_edit });
    edit.focus();
    fireEvent.click(edit);
    // Its button has left with the summary: focus is on the form's first field.
    const name = await screen.findByRole("textbox", { name: /^Namn/ });
    await waitFor(() => expect(document.activeElement).toBe(name));
  });

  it("leaves the runs for the settings the header asks for, once", async () => {
    state.runs = ok({ count: 0, items: [], has_more: false });
    renderPage();
    fireEvent.click(screen.getByRole("tab", { name: "Körningar" }));
    fireEvent.click(screen.getByRole("button", { name: messages.flows_settings_heading }));
    expect(await screen.findByRole("button", { name: messages.flows_settings_save })).toBeTruthy();
    expect(screen.getByRole("tab", { name: "Definition", selected: true })).toBeTruthy();

    // Off to the runs and back: the ask is spent, the form stays closed.
    fireEvent.click(screen.getByRole("button", { name: messages.cancel }));
    fireEvent.click(screen.getByRole("tab", { name: "Körningar" }));
    fireEvent.click(await screen.findByRole("tab", { name: "Definition" }));
    expect(await screen.findByRole("button", { name: messages.flows_settings_edit })).toBeTruthy();
    expect(screen.queryByRole("button", { name: messages.flows_settings_save })).toBeNull();
  });

  it("offers no way to the settings while a step is open: the settings are not there", () => {
    setRoute("/?step=step-1");
    window.history.replaceState(null, "", "/?step=step-1");
    renderPage();
    expect(screen.getByText("Redigerar step-1")).toBeTruthy();
    expect(screen.queryByRole("button", { name: messages.flows_settings_heading })).toBeNull();
  });

  it("marks the settings as unsaved while they differ, and shows that they were saved", async () => {
    const renamed = makeFlow({ name: "Nytt namn", steps, draft_revision: 5 });
    state.editor = ok(renamed);
    renderPage();
    const unsaved = () => screen.queryByText(messages.flow_page_settings_unsaved);
    expect(unsaved()).toBeNull();

    fireEvent.click(screen.getByRole("button", { name: messages.flows_settings_edit }));
    expect(unsaved()).toBeNull();
    fireEvent.change(await screen.findByRole("textbox", { name: /^Namn/ }), {
      target: { value: "Nytt namn" }
    });
    expect(await screen.findByText(messages.flow_page_settings_unsaved)).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: messages.flows_settings_save }));
    await waitFor(() =>
      expect(state.toastSuccess).toHaveBeenCalledWith(messages.flows_settings_saved)
    );
    await waitFor(() => expect(unsaved()).toBeNull());
  });

  it("publishes nothing while the settings form is open, and says to save or cancel it", async () => {
    state.publish = ok(makeFlow({ steps, published_version: 1 }));
    renderPage();
    fireEvent.click(screen.getByRole("button", { name: messages.flows_settings_edit }));
    fireEvent.click(screen.getByRole("button", { name: "Publicera" }));

    expect(await screen.findByText(messages.flows_publish_unsaved)).toBeTruthy();
    expect(posted()).not.toContain("/api/v1/flows/{id}/publish/");

    fireEvent.click(screen.getByRole("button", { name: messages.cancel }));
    // Nothing is left unsaved, so the notice that said so goes.
    await waitFor(() => expect(screen.queryByText(messages.flows_publish_unsaved)).toBeNull());
    fireEvent.click(screen.getByRole("button", { name: "Publicera" }));
    await waitFor(() => expect(posted()).toContain("/api/v1/flows/{id}/publish/"));
  });

  it("keeps a published flow read only until it is unpublished", async () => {
    const published = makeFlow({ steps, published_version: 3 });
    state.suggestions = suggestions(published.draft_revision, [DUPLICATE_READ]);
    state.unpublish = ok({ ...published, published_version: null });
    renderPage(published);
    expect(screen.getByText("Publicerad, version 3")).toBeTruthy();
    expect(screen.queryByRole("button", { name: /Flytta/ })).toBeNull();

    // Prior versions can have runs, but saving a suggestion requires an unpublished draft.
    expect(screen.queryByRole("button", { name: "Granska 1 ändring" })).toBeNull();

    // One way to unpublish, in the header: the banner only says it is needed.
    expect(screen.getAllByRole("button", { name: /^Avpublicera/ })).toHaveLength(1);
    fireEvent.click(screen.getByRole("button", { name: "Avpublicera" }));
    const dialog = await screen.findByRole("alertdialog", { name: "Avpublicera flödet?" });
    fireEvent.click(within(dialog).getByRole("button", { name: "Avpublicera" }));

    await waitFor(() =>
      expect(state.announce).toHaveBeenCalledWith("Flödet avpublicerades. Nu kan du ändra det.")
    );
    expect(api.POST).toHaveBeenCalledWith("/api/v1/flows/{id}/unpublish/", {
      params: { path: { id: "flow-1" }, query: { expected_revision: 4 } }
    });
    expect(
      await screen.findByRole("button", { name: "Flytta ner Steg 1: Sammanfatta" })
    ).toBeTruthy();
    // Avpublicera has gone: focus is on Publicera, not left on the page.
    await waitFor(() =>
      expect(document.activeElement).toBe(screen.getByRole("button", { name: "Publicera" }))
    );
    expect(await screen.findByRole("button", { name: "Granska 1 ändring" })).toBeTruthy();
  });

  it("offers a run of a published flow to someone who may run it", async () => {
    const published = makeFlow({
      steps,
      published_version: 3,
      permissions: flowPermissions({ can_edit: false, can_publish: false, can_delete: false })
    });
    renderPage(published);
    fireEvent.click(screen.getByRole("button", { name: "Kör flödet" }));
    expect(await screen.findByRole("dialog", { name: "Kör Medborgarbrev" })).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Avpublicera" })).toBeNull();
    expect(screen.getByText("Ett publicerat flöde kan inte ändras.")).toBeTruthy();
  });

  it("starts the header's actions with the primary one, published or not", () => {
    const comesBefore = (first: string, last: string) =>
      screen
        .getByRole("button", { name: first })
        .compareDocumentPosition(screen.getByRole("button", { name: last })) &
      Node.DOCUMENT_POSITION_FOLLOWING;
    renderPage(makeFlow({ steps, published_version: 3 }));
    expect(comesBefore("Kör flödet", "Avpublicera")).toBeTruthy();
    cleanup();
    renderPage(makeFlow({ steps }));
    expect(comesBefore("Publicera", "Fler åtgärder")).toBeTruthy();
  });

  it("makes Publicera the primary action only once the draft has a step", () => {
    const isPrimary = () =>
      screen.getByRole("button", { name: "Publicera" }).getAttribute("data-variant");
    renderPage(makeFlow({ steps: [] }));
    expect(isPrimary()).toBe("secondary");
    cleanup();
    renderPage(makeFlow({ steps }));
    expect(isPrimary()).toBe("primary");
  });

  it("keeps the export in Fler åtgärder, where it opens the export", async () => {
    renderPage();
    expect(screen.queryByRole("button", { name: "Exportera" })).toBeNull();
    const menu = await openMenuOnRelease(screen.getByRole("button", { name: "Fler åtgärder" }));
    tap(within(menu).getByRole("menuitem", { name: "Exportera som paket" }));
    expect(await screen.findByRole("dialog", { name: /Exportera/ })).toBeTruthy();
  });

  it("offers no run of a draft, nor to someone who may not run the flow", () => {
    renderPage(makeFlow({ steps }));
    expect(screen.queryByRole("button", { name: "Kör flödet" })).toBeNull();
    cleanup();
    renderPage(
      makeFlow({ steps, published_version: 3, permissions: flowPermissions({ can_run: false }) })
    );
    expect(screen.queryByRole("button", { name: "Kör flödet" })).toBeNull();
  });

  it("shows a draft read only to someone the core lets read it, whatever their role", () => {
    const viewOnly = flowPermissions({
      can_edit: false,
      can_publish: false,
      can_delete: false,
      can_run: false,
      can_view_runs: false
    });
    renderPage(makeFlow({ steps, permissions: viewOnly }), ["flows_view", "flows_manage"]);

    expect(screen.getByRole("button", { name: "Visa Steg 1: Sammanfatta" })).toBeTruthy();
    for (const name of [/Flytta/, "Publicera", "Fler åtgärder", "Lägg till steg"]) {
      expect(screen.queryByRole("button", { name })).toBeNull();
    }
    // Without the runs to read there is one view, so no tabs.
    expect(screen.queryByRole("tab", { name: "Körningar" })).toBeNull();
    // The chat needs edit access, so it is not asked for.
    expect(screen.getByText(messages.flows_chat_no_access)).toBeTruthy();
    expect(api.POST).not.toHaveBeenCalledWith(
      "/api/v1/flows/{id}/authoring-chat/",
      expect.anything()
    );
  });

  it("offers publishing by the flag, not by role", () => {
    renderPage(makeFlow({ steps, permissions: flowPermissions({ can_publish: false }) }));
    expect(screen.queryByRole("button", { name: "Publicera" })).toBeNull();
    expect(screen.getByRole("button", { name: "Flytta ner Steg 1: Sammanfatta" })).toBeTruthy();
    cleanup();
    renderPage(makeFlow({ steps }), ["flows_view"]);
    expect(screen.getByRole("button", { name: "Publicera" })).toBeTruthy();
  });

  it("offers a personal space's flow time only to someone who may edit the flow", () => {
    const personal = makeSpace({ permissions: ["read"], overrides: { personal: true } });
    const permissions: Permission[] = ["flows_view", "flows_manage", "retention_manage"];
    const change = () => screen.queryByRole("button", { name: messages.flows_retention_change });
    renderPage(
      makeFlow({ steps, permissions: flowPermissions({ can_edit: false }) }),
      permissions,
      personal
    );
    expect(change()).toBeNull();
    cleanup();
    renderPage(makeFlow({ steps }), permissions, personal);
    expect(change()).toBeTruthy();
    cleanup();
    // A published flow keeps its time dialog.
    renderPage(makeFlow({ steps, published_version: 3 }), permissions, personal);
    expect(change()).toBeTruthy();
  });

  it.each([
    [
      "edits the space and manages retention",
      ["read", "edit"],
      ["retention_manage"],
      {},
      true,
      true
    ],
    ["edits the space without the permission", ["read", "edit"], [], {}, false, false],
    [
      "manages retention without editing the space",
      ["read"],
      ["retention_manage"],
      {},
      false,
      false
    ],
    [
      "edits the organization's space and manages retention",
      ["read", "edit"],
      ["retention_manage"],
      { organization: true },
      false,
      true
    ]
  ] as const)(
    "links to the space's retention time, and offers the change, only as the access allows for someone who %s",
    (_, spacePermissions, extra, overrides, linked, changes) => {
      const space = makeSpace({ permissions: [...spacePermissions], overrides });
      const flow = makeFlow({
        steps,
        run_history_retention: {
          state: "configured",
          source: "space",
          effective_days: 90,
          contributors: { space: { days: 90 }, flow: null }
        }
      });
      renderPage(flow, ["flows_view", "flows_manage", ...extra], space);
      const section = screen.getByRole("region", {
        name: messages.flows_retention_section_heading
      });
      const link = within(section).queryByRole("link", {
        name: messages.flows_retention_space_link
      });
      expect(link?.getAttribute("href") ?? null).toBe(
        linked ? "/spaces/space-1/settings?section=security#security" : null
      );
      // The page decides who may change it, once; the settings show what it decided.
      expect(
        within(section).queryByRole("button", { name: messages.flows_retention_change }) !== null
      ).toBe(changes);
    }
  );

  it("says a personal space's runs are not removed automatically", () => {
    const personal = makeSpace({ permissions: ["read"], overrides: { personal: true } });
    const flow = makeFlow({
      steps,
      run_history_retention: {
        state: "configured",
        source: "flow",
        effective_days: 30,
        contributors: { space: null, flow: { days: 30 } }
      }
    });
    renderPage(flow, ["flows_view", "flows_manage", "retention_manage"], personal);
    expect(screen.getByText(messages.flows_retention_personal)).toBeTruthy();
    expect(screen.queryByText(messages.flows_retention_applies_none)).toBeNull();
  });

  it("lists the flow's runs in their own tab and remembers it in the address", async () => {
    const { container } = renderPage(makeFlow({ steps, published_version: 3 }));

    fireEvent.click(screen.getByRole("tab", { name: "Körningar" }));

    expect(screen.getByRole("tab", { name: "Körningar", selected: true })).toBeTruthy();
    const table = await screen.findByRole("table", { name: "Körningar" });
    expect(within(table).getByText("Klar")).toBeTruthy();
    expect(window.location.search).toBe("?tab=runs");
    await expectNoAxeViolations(container);
    window.history.replaceState(null, "", "/");
  });

  it("skips redundant reads but announces a concurrent edit when a read-only answer finishes", async () => {
    state.chat = ok({ ...CHAT, editing: false });
    state.flow = ok(
      makeFlow({
        draft_revision: 5,
        steps: [makeStep(1, { user_description: "Kontrollera underlaget" }), steps[1]!]
      })
    );
    renderPage();
    const reads = () => api.GET.mock.calls.filter(([path]) => path === "/api/v1/flows/{id}/");
    state.tool = {
      toolName: "read_flow",
      structuredContent: { flow_id: "flow-1", draft_revision: 4 }
    };
    const read = await screen.findByRole("button", { name: "Verktyg klart" });
    fireEvent.click(read);
    fireEvent.click(read);
    expect(reads()).toHaveLength(0);
    fireEvent.click(screen.getByRole("button", { name: "Svar klart" }));
    expect(await screen.findByText("Ändrat")).toBeTruthy();
    expect(state.announce).toHaveBeenCalledWith("Steg 1: Kontrollera underlaget ändrades.");
    expect(reads()).toHaveLength(1);
    // The same receipt no longer describes the draft on screen.
    fireEvent.click(screen.getByRole("button", { name: "Verktyg klart" }));
    await waitFor(() => expect(reads()).toHaveLength(2));
  });

  it("shows what changed when a tool finishes and says so", async () => {
    const chat = { flow_id: "flow-1", assistant_id: "assistant-chat", session_id: "session-1" };
    state.chat = ok({ ...chat, editing: true });
    state.flow = ok(
      makeFlow({
        draft_revision: 5,
        steps: [...steps, makeStep(3, { user_description: "Granska svaret" })]
      })
    );
    renderPage();
    fireEvent.click(await screen.findByRole("button", { name: "Verktyg klart" }));

    expect(await screen.findByText("Granska svaret")).toBeTruthy();
    expect(state.announce).toHaveBeenCalledWith("Steg 3: Granska svaret lades till.");
    // The new card is marked, for a while.
    expect(screen.getByText("Tillagt")).toBeTruthy();

    // An answer that changed nothing is not news.
    state.announce.mockClear();
    fireEvent.click(screen.getByRole("button", { name: "Svar klart" }));
    await waitFor(() =>
      expect(api.GET.mock.calls.filter(([path]) => path === "/api/v1/flows/{id}/")).toHaveLength(2)
    );
    expect(state.announce).not.toHaveBeenCalled();
  });

  it("turns on the chat's edit mode, fenced on the revision on screen", async () => {
    const chat = { flow_id: "flow-1", assistant_id: "assistant-chat", session_id: "session-1" };
    state.chat = ok({ ...chat, editing: false });
    state.mode = ok({ ...chat, editing: true });
    renderPage();

    // The mode is picked beside the send button, in the composer's footer.
    fireEvent.click(await screen.findByRole("button", { name: "Läge: Fråga" }));
    fireEvent.click(await screen.findByRole("menuitemradio", { name: /Redigera/ }));

    expect(await screen.findByRole("button", { name: "Läge: Redigera" })).toBeTruthy();
    // The composer follows the saved chat, which can arrive after the picker updates.
    expect(await screen.findByText("Beskriv ändringen…")).toBeTruthy();
    await waitFor(() =>
      expect(state.announce).toHaveBeenCalledWith(
        "Redigeringsläget är på. Chatten kan nu ändra flödet."
      )
    );
    expect(api.PATCH).toHaveBeenCalledWith("/api/v1/flows/{id}/authoring-chat/{session_id}/", {
      params: { path: { id: "flow-1", session_id: "session-1" } },
      body: { editing: true, expected_revision: 4 }
    });
  });

  it("follows the new conversation edit mode starts after a pause, without a reload", async () => {
    const chat = { flow_id: "flow-1", assistant_id: "assistant-chat", session_id: "session-1" };
    state.chat = ok({ ...chat, editing: false });
    state.mode = ok({ ...chat, session_id: "session-2", editing: true });
    renderPage();

    fireEvent.click(await screen.findByRole("button", { name: "Läge: Fråga" }));
    fireEvent.click(await screen.findByRole("menuitemradio", { name: /Redigera/ }));

    await waitFor(() =>
      expect(state.announce).toHaveBeenCalledWith(
        "Redigeringsläget är på. Det var ett tag sedan sist, så chatten började en ny konversation."
      )
    );
    await waitFor(() =>
      expect(api.GET).toHaveBeenCalledWith("/api/v1/conversations/{session_id}/", {
        params: { path: { session_id: "session-2" } },
        signal: expect.anything()
      })
    );
    expect(await screen.findByRole("button", { name: "Ny konversation" })).toBeTruthy();
  });

  it.each([true, false])(
    "refreshes a stale draft when the mode recheck succeeds: %s",
    async (succeeds) => {
      const chat = { flow_id: "flow-1", assistant_id: "assistant-chat", session_id: "session-1" };
      state.chat = ok({ ...chat, editing: false });
      state.mode = refused(400, { code: "stale_revision", message: "Stale." });
      renderPage();

      fireEvent.click(await screen.findByRole("button", { name: "Läge: Fråga" }));
      state.chat = succeeds
        ? ok({ ...chat, editing: true })
        : refused(503, { message: "Unavailable" });
      api.GET.mockClear();
      fireEvent.click(await screen.findByRole("menuitemradio", { name: /Redigera/ }));
      expect(await screen.findByText("Flödet hade ändrats")).toBeTruthy();
      await waitFor(() =>
        expect(api.GET).toHaveBeenCalledWith("/api/v1/flows/{id}/", expect.anything())
      );
      expect(
        await screen.findByRole("button", {
          name: succeeds ? "Läge: Redigera" : "Kontrollera läget igen"
        })
      ).toBeTruthy();
      expect(api.PATCH).toHaveBeenCalledTimes(1);
    }
  );

  it("warns about the separate draft if only a fresh read identifies another conversation", async () => {
    const chat = { flow_id: "flow-1", assistant_id: "assistant-chat", session_id: "session-1" };
    state.chat = ok({ ...chat, editing: false });
    state.mode = refused(503, { message: "Unknown outcome" });
    renderPage();

    fireEvent.click(await screen.findByRole("button", { name: "Läge: Fråga" }));
    state.chat = ok({ ...chat, editing: true, session_id: "session-2" });
    fireEvent.click(await screen.findByRole("menuitemradio", { name: /Redigera/ }));
    expect(await screen.findByRole("button", { name: "Läge: Redigera" })).toBeTruthy();
    expect(state.toastWarning).toHaveBeenCalledWith(messages.flows_chat_conversation_changed);
    expect(state.announce).not.toHaveBeenCalledWith(
      messages.flows_chat_new_conversation_after_pause
    );
    expect(api.PATCH).toHaveBeenCalledTimes(1);
  });

  it("ignores an older tool read and announces the answer's change once", async () => {
    state.chat = ok({ ...CHAT, editing: true });
    const slow = Promise.withResolvers<Reply>();
    state.flow = slow.promise;
    const { queryClient } = renderPage();
    fireEvent.click(await screen.findByRole("button", { name: "Verktyg klart" }));

    const latest = makeFlow({
      draft_revision: 6,
      steps: [...steps, makeStep(3, { user_description: "Granska svaret" })]
    });
    state.flow = ok(latest);
    fireEvent.click(screen.getByRole("button", { name: "Svar klart" }));
    await screen.findByText("Granska svaret");
    await act(async () => slow.resolve(ok(makeFlow({ draft_revision: 5, steps }))));
    expect(queryClient.getQueryData(flowKeys.flow(latest.id))).toEqual(latest);
    expect(state.announce).toHaveBeenCalledExactlyOnceWith("Steg 3: Granska svaret lades till.");
  });

  it("keeps a publication and checks for newer edits when a chat read overlapped it", async () => {
    state.chat = ok({ ...CHAT, editing: true });
    const slow = Promise.withResolvers<Reply>();
    state.flow = slow.promise;
    const draft = makeFlow({ steps });
    state.publish = ok({ ...draft, published_version: 1 });
    const { queryClient } = renderPage(draft);
    fireEvent.click(await screen.findByRole("button", { name: "Svar klart" }));
    const newest = { ...draft, published_version: 1, draft_revision: draft.draft_revision + 1 };
    state.flow = ok(newest);
    fireEvent.click(screen.getByRole("button", { name: "Publicera" }));
    await screen.findByText("Publicerad, version 1");
    await act(async () => slow.resolve(ok(draft)));
    expect(queryClient.getQueryData(flowKeys.flow(draft.id))).toEqual(newest);
  });

  it("clears a failed chat read when a publication supplies the saved flow", async () => {
    state.chat = ok({ ...CHAT, editing: true });
    state.flow = refused(503, { message: "Unavailable" });
    state.publish = ok(makeFlow({ steps, published_version: 1 }));
    renderPage();
    fireEvent.click(await screen.findByRole("button", { name: "Svar klart" }));
    await screen.findByRole("button", { name: messages.flows_chat_flow_retry });

    fireEvent.click(screen.getByRole("button", { name: "Publicera" }));
    await screen.findByText("Publicerad, version 1");
    expect(screen.queryByText(messages.flows_chat_flow_failed)).toBeNull();
    expect(screen.queryByRole("button", { name: messages.flows_chat_flow_retry })).toBeNull();
  });

  it("keeps the message and offers a retry when only the flow read after an answer fails", async () => {
    state.chat = ok({ ...CHAT, editing: true });
    state.chatBody = <input aria-label="Påbörjat meddelande" />;
    const flow = makeFlow({ steps });
    const { queryClient } = renderPage(flow);
    const list = flowKeys.list(flow.space_id);
    queryClient.setQueryData(list, [flow]);
    const field = await screen.findByRole("textbox", { name: "Påbörjat meddelande" });
    fireEvent.change(field, { target: { value: "Fortsätt här" } });
    state.flow = refused(503, { message: "Unavailable" });
    fireEvent.click(screen.getByRole("button", { name: "Svar klart" }));

    const retry = await screen.findByRole("button", { name: messages.flows_chat_flow_retry });
    expect(screen.getByText(messages.flows_chat_flow_failed)).toBeTruthy();
    expect(screen.getByDisplayValue("Fortsätt här")).toBe(field);

    state.flow = ok(
      makeFlow({
        draft_revision: 5,
        steps: [...steps, makeStep(3, { user_description: "Granska svaret" })]
      })
    );
    fireEvent.click(retry);
    await screen.findByText("Granska svaret");
    expect(await screen.findByRole("button", { name: "Läge: Redigera" })).toBeTruthy();
    expect(screen.getByDisplayValue("Fortsätt här")).toBe(field);
    expect(screen.queryByText(messages.flows_chat_flow_failed)).toBeNull();
    expect(queryClient.getQueryState(list)?.isInvalidated).toBe(true);
    expect(screen.queryByText("Tillagt")).toBeNull();
    expect(state.announce).toHaveBeenCalledWith(messages.flows_chat_flow_reloaded);
  });

  it.each(["prompt edit", "reorder"])("checks diagram revision on %s", async (change) => {
    const first = steps[0]!;
    const second = makeStep(2, { input_source: "flow_input" });
    const current =
      change === "reorder"
        ? [
            { ...second, step_order: 1 },
            { ...first, step_order: 2 }
          ]
        : [first, second];
    state.prompts = { [current[1]!.assistant_id]: "Läs {{step_1.output.text}}." };
    const check = Promise.withResolvers<Reply>();
    state.flow = check.promise;
    renderPage(makeFlow({ steps: [first, second] }));
    await waitFor(() => expect(assistantReads()).toBe(2));
    fireEvent.click(screen.getByRole("button", { name: messages.flows_diagram_show }));
    const dialog = within(await screen.findByRole("dialog"));
    await waitFor(() =>
      expect(api.GET.mock.calls.some(([path]) => path === "/api/v1/flows/{id}/")).toBe(true)
    );
    expect(dialog.queryByText(messages.flows_diagram_description)).toBeNull();
    expect(dialog.queryByRole("heading", { name: /revision 4/ })).toBeNull();

    expect(dialog.queryByText(messages.flows_diagram_unavailable)).toBeNull();
    await act(async () => check.resolve(ok(makeFlow({ steps: current, draft_revision: 5 }))));
    const diagram = await dialog.findByText(messages.flows_diagram_description);
    expect(diagram.getAttribute("data-links")).toContain("s1-s2");
    expect(dialog.getByRole("heading", { name: /revision 5/ })).toBeTruthy();
    expect(assistantReads()).toBe(4);
  });

  it("does not accept the cached revision when a concurrent page refresh is canceled", async () => {
    state.prompts = {};
    const check = Promise.withResolvers<Reply>();
    state.flow = check.promise;
    const { queryClient } = renderPage();
    const reads = () => api.GET.mock.calls.filter(([path]) => path === "/api/v1/flows/{id}/");
    fireEvent.click(await screen.findByRole("button", { name: messages.flows_diagram_show }));
    const dialog = within(await screen.findByRole("dialog"));
    await waitFor(() => expect(reads()).toHaveLength(1));
    const key = flowKeys.flow("flow-1");
    await act(async () => {
      void queryClient.refetchQueries({ queryKey: key });
    });
    await waitFor(() => expect(reads()).toHaveLength(2));
    await act(async () => queryClient.cancelQueries({ queryKey: key }));
    expect(dialog.queryByText(messages.flows_diagram_description)).toBeNull();
    expect(dialog.queryByRole("heading", { name: /revision 4/ })).toBeNull();
    await act(async () => check.resolve(ok(makeFlow({ steps }))));
    expect(await dialog.findByText(messages.flows_diagram_description)).toBeTruthy();
    expect(dialog.getByRole("heading", { name: /revision 4/ })).toBeTruthy();
    expect(assistantReads()).toBe(2);
  });

  it("retries the saved definition in the diagram after an answer without exposing stale steps", async () => {
    state.chat = ok({ ...CHAT, editing: true });
    state.chatBody = <input aria-label="Påbörjat meddelande" />;
    state.prompts = { "assistant-2": "Skriv svar." };
    renderPage();
    const field = await screen.findByRole("textbox", { name: "Påbörjat meddelande" });
    fireEvent.change(field, { target: { value: "Fortsätt här" } });
    state.flow = refused(503, { message: "Unavailable" });
    fireEvent.click(screen.getByRole("button", { name: "Svar klart" }));
    await screen.findByRole("button", { name: messages.flows_chat_flow_retry });

    fireEvent.click(screen.getByRole("button", { name: messages.flows_diagram_show }));
    const dialog = within(await screen.findByRole("dialog"));
    const retry = await dialog.findByRole("button", { name: /^Försök igen/ });
    expect(dialog.getByText(messages.flow_step_editor_reload_failed)).toBeTruthy();
    expect(dialog.queryByText(messages.flows_diagram_description)).toBeNull();

    const pending = Promise.withResolvers<Reply>();
    state.flow = pending.promise;
    api.GET.mockClear();
    retry.focus();
    fireEvent.click(retry);
    await waitFor(() => expect(retry.getAttribute("aria-busy")).toBe("true"));
    expect(document.activeElement).toBe(retry);
    expect(dialog.queryByText(messages.flows_diagram_description)).toBeNull();
    fireEvent.click(retry);
    expect(api.GET.mock.calls.filter(([path]) => path === "/api/v1/flows/{id}/")).toHaveLength(1);

    await act(async () => pending.resolve(ok(makeFlow({ steps, draft_revision: 5 }))));
    expect(await dialog.findByText(messages.flows_diagram_description)).toBeTruthy();
    expect(document.activeElement).toBe(dialog.getByRole("heading", { name: /revision 5/ }));
    expect(screen.getByDisplayValue("Fortsätt här")).toBe(field);
    expect(screen.queryByText(messages.flows_chat_flow_failed)).toBeNull();
  });

  it("shows Fråga after an answer when the server left edit mode after a pause, and says so", async () => {
    const chat = { flow_id: "flow-1", assistant_id: "assistant-chat", session_id: "session-1" };
    state.chat = ok({ ...chat, editing: true });
    renderPage();
    expect(await screen.findByRole("button", { name: "Läge: Redigera" })).toBeTruthy();

    state.chat = ok({ ...chat, editing: false });
    fireEvent.click(screen.getByRole("button", { name: "Svar klart" }));

    expect(await screen.findByRole("button", { name: "Läge: Fråga" })).toBeTruthy();
    expect(state.announce).toHaveBeenCalledWith(messages.flows_chat_mode_ask_after_pause);
  });

  it.each([820, 1180])(
    "keeps the active answer and its focus when a touch workspace shrinks from %i px",
    async (width) => {
      setViewport({ width, height: 900, pointer: "coarse" });
      state.chat = ok({ ...CHAT, editing: true });
      state.chatBody = <input aria-label="Påbörjat svar" />;
      renderPage();
      const chatTab = () => screen.getByRole("tab", { name: messages.flows_view_chat });
      if (width === 820) fireEvent.click(chatTab());
      const answer = await screen.findByRole("textbox", { name: "Påbörjat svar" });
      act(() => answer.focus());
      fireEvent.change(answer, { target: { value: "Fortsätt här" } });
      act(() => state.chatWork?.(true));

      act(() => setViewport({ width: 820, height: 430, pointer: "coarse" }));
      expect(chatTab().getAttribute("aria-selected")).toBe("true");
      expect(document.activeElement).toBe(answer);
      act(() => answer.blur());
      fireEvent.click(screen.getByRole("tab", { name: "Definition" }));
      act(() => setViewport({ width: 600, height: 900, pointer: "coarse" }));
      fireEvent.click(chatTab());
      expect(screen.getByDisplayValue("Fortsätt här")).toBe(answer);
    }
  );

  it.each([null, 1])(
    "retries only the failed diagram read and keeps the chat draft (published version %s)",
    async (published_version) => {
      state.chat = ok({ ...CHAT, editing: false });
      state.chatBody = <input aria-label="Påbörjat meddelande" />;
      state.prompts = { "assistant-2": "Skriv svar." };
      state.failedAssistant = "assistant-2";
      const flow = makeFlow({ steps, published_version });
      state.flow = ok(flow);
      renderPage(flow);
      const field = await screen.findByRole("textbox", { name: "Påbörjat meddelande" });
      fireEvent.change(field, { target: { value: "Fortsätt här" } });
      fireEvent.click(screen.getByRole("button", { name: messages.flows_diagram_show }));
      const dialog = within(await screen.findByRole("dialog"));
      const retry = await dialog.findByRole("button", { name: /^Försök igen/ });
      expect(dialog.getByText(messages.flow_step_editor_assistant_failed)).toBeTruthy();
      expect(dialog.queryByText(messages.flows_diagram_load_failed)).toBeNull();

      state.failedAssistant = null;
      api.GET.mockClear();
      retry.focus();
      fireEvent.click(retry);
      expect(await dialog.findByText(messages.flows_diagram_description)).toBeTruthy();
      expect(document.activeElement).toBe(dialog.getByRole("heading"));
      expect(
        api.GET.mock.calls
          .filter(([path]) => path === ASSISTANT)
          .map(([, init]) => init?.params?.path?.assistant_id)
      ).toEqual(["assistant-2"]);
      expect(screen.getByDisplayValue("Fortsätt här")).toBe(field);
    }
  );

  it("keeps the focused diagram open when a touch workspace narrows", async () => {
    setViewport("tablet-portrait");
    renderPage();
    fireEvent.click(await screen.findByRole("button", { name: messages.flows_diagram_show }));
    const dialog = await screen.findByRole("dialog");
    const title = within(dialog).getByRole("heading");
    act(() => title.focus());
    expect(document.activeElement).toBe(title);
    act(() => setViewport({ width: 390, height: 844, pointer: "coarse" }));
    expect(screen.getByRole("dialog")).toBe(dialog);
    expect(document.activeElement).toBe(title);
  });

  it("keeps a short workspace through blur and a finished turn, then reassesses on the next split", async () => {
    setViewport("tablet-portrait");
    state.chat = ok({ ...CHAT, editing: false });
    state.chatBody = <input aria-label="Fortsätt skriva" />;
    renderPage();
    const chat = screen.getByRole("tab", { name: messages.flows_view_chat });
    fireEvent.click(chat);
    const field = await screen.findByRole("textbox", { name: "Fortsätt skriva" });
    act(() => field.focus());
    act(() => setViewport({ width: 820, height: 430, pointer: "coarse" }));
    act(() => field.blur());
    expect(document.body.contains(field)).toBe(true);
    act(() => state.chatWork?.(true));
    act(() => state.chatWork?.(false));
    expect(screen.getByRole("tab", { name: messages.flows_view_chat, selected: true })).toBe(chat);

    act(() => setViewport("tablet-portrait"));
    act(() => setViewport({ width: 600, height: 900, pointer: "coarse" }));
    expect(screen.queryByRole("tab")).toBeNull();
  });

  it("holds the definition, the runs and the chat in one row of tabs below lg", async () => {
    setViewport(NARROW_WINDOW);
    renderPage();
    const tablist = screen.getByRole("tablist", { name: messages.flow_runs_tabs_label });
    for (const name of ["Definition", "Körningar", messages.flows_view_chat]) {
      expect(within(tablist).getByRole("tab", { name })).toBeTruthy();
    }
    expect(screen.queryByRole("radiogroup")).toBeNull();
    const chat = screen.getByRole("tabpanel", { name: messages.flows_view_chat });
    const definition = screen.getByRole("region", { name: "Flödet" });

    const chatTab = screen.getByRole("tab", { name: messages.flows_view_chat });
    fireEvent.click(chatTab);
    // The selected tab controls the chat's panel, and the hidden definition is no tab's panel.
    expect(document.getElementById(chatTab.getAttribute("aria-controls") ?? "")).toBe(chat);
    expect(screen.getAllByRole("tabpanel")).toEqual([chat]);
    expect(chat.className).not.toContain("max-lg:hidden");
    expect(definition.className).toContain("max-lg:hidden");
    // The settings are off screen here: the header leads back to them.
    fireEvent.click(screen.getByRole("button", { name: messages.flows_settings_heading }));
    expect(await screen.findByRole("button", { name: messages.flows_settings_save })).toBeTruthy();
    expect(screen.getByRole("tab", { name: "Definition", selected: true })).toBeTruthy();
    expect(definition.className).not.toContain("max-lg:hidden");
  });

  it.each([
    { narrow: true, search: "" },
    { narrow: true, search: "?tab=runs" },
    { narrow: false, search: "?tab=runs" }
  ])(
    "reveals the requested step from chat (narrow=$narrow, search=$search)",
    async ({ narrow, search }) => {
      if (narrow) setViewport(NARROW_WINDOW);
      setRoute(`/${search}`);
      window.history.replaceState(null, "", `/${search}`);
      state.chat = ok({ ...CHAT, editing: true });
      state.chatBody = (
        <FlowChangeCard
          steps={[
            {
              stepId: "step-2",
              stepOrder: 2,
              name: "Skriv svar",
              fields: [{ field: "assistant.prompt", before: "Kort", after: "Utförlig" }]
            }
          ]}
        />
      );
      renderPage();
      const showChat = () =>
        fireEvent.click(screen.getByRole("tab", { name: messages.flows_view_chat }));
      if (narrow) showChat();
      fireEvent.click(await screen.findByRole("button", { name: "Visa steget" }));
      expect(await screen.findByText("Redigerar step-2")).toBeTruthy();
      expect(window.location.search).toBe("?step=step-2");
      await waitFor(() =>
        expect(document.activeElement).toBe(screen.getByRole("textbox", { name: "Fältet prompt" }))
      );
      if (!narrow) return;
      const definition = () => screen.getByRole("tab", { name: "Definition", selected: true });
      expect(definition()).toBeTruthy();

      window.history.back();
      await waitFor(() => expect(window.location.search).toBe(search));
      showChat();
      window.history.forward();
      expect(await screen.findByText("Redigerar step-2")).toBeTruthy();
      expect(definition()).toBeTruthy();
    }
  );

  it("hands a suggestion to the chat, bringing the chat into view on a phone, unsent", async () => {
    state.chat = ok({ ...CHAT, editing: false });
    state.suggestions = suggestions(4, [DUPLICATE_READ]);
    setViewport(NARROW_WINDOW);
    const { container } = renderPage();
    const definition = screen.getByRole("region", { name: "Flödet" });
    const chat = screen.getByRole("tabpanel", { name: messages.flows_view_chat });
    expect(chat.className).toContain("max-lg:hidden");

    fireEvent.click(await screen.findByRole("button", { name: /^1 förslag/ }));
    fireEvent.click(screen.getByRole("button", { name: /^Mer om/ }));
    // Offered once the chat's composer is on the page.
    fireEvent.click(
      await screen.findByRole("button", {
        name: "Fråga assistenten om ”Svaret från Steg 1: Sammanfatta skickas två gånger”"
      })
    );
    // Text as typed, each step a pill that carries its id (a pill brings its own space).
    await waitFor(() =>
      expect(state.inserted).toEqual([
        "Förklara förslaget ”Svaret från ",
        "@[Sammanfatta](step:step-1)",
        "skickas två gånger” (duplicate_read) och föreslå hur flödet kan ändras. Steg: ",
        "@[Skriv svar](step:step-2)",
        "@[Sammanfatta](step:step-1)"
      ])
    );
    expect(definition.className).toContain("max-lg:hidden");
    expect(chat.className).not.toContain("max-lg:hidden");
    expect(state.composer.startLineAtEnd).toHaveBeenCalledTimes(1);
    // The chat was opened and the draft checked; nothing was sent, and the mode stayed.
    expect(posted().every((path) => OPENING_POSTS.includes(path))).toBe(true);
    expect(api.PATCH).not.toHaveBeenCalled();
    expect(screen.getByRole("button", { name: "Läge: Fråga" })).toBeTruthy();
    await expectNoAxeViolations(container);
  });

  it("offers no request to a chat that is not available", async () => {
    state.suggestions = suggestions(4, [DUPLICATE_READ]);
    renderPage();
    fireEvent.click(await screen.findByRole("button", { name: /^1 förslag/ }));
    fireEvent.click(screen.getByRole("button", { name: /^Mer om/ }));
    expect(screen.queryByRole("button", { name: /^Fråga assistenten/ })).toBeNull();
    expect(screen.queryByRole("button", { name: messages.flow_suggestions_optimize })).toBeNull();
  });

  it.each([false, true])(
    "inserts a suggestion request without sending or switching mode (editing %s)",
    async (editing) => {
      state.chat = ok({ ...CHAT, editing });
      renderPage();
      fireEvent.click(
        await screen.findByRole("button", { name: messages.flow_suggestions_optimize })
      );
      await waitFor(() => expect(state.inserted.join("")).toMatch(/^Gå igenom flödets förslag/));
      // Once, however often the page renders afterwards.
      expect(state.inserted).toHaveLength(1);
      expect(
        screen.getByRole("button", { name: editing ? "Läge: Redigera" : "Läge: Fråga" })
      ).toBeTruthy();
      expect(posted().every((path) => OPENING_POSTS.includes(path))).toBe(true);
      expect(api.PATCH).not.toHaveBeenCalled();
    }
  );

  it("asks for the suggestions again when the chat's tools change the draft", async () => {
    state.chat = ok({ ...CHAT, editing: true });
    state.suggestions = suggestions(4, [DUPLICATE_READ]);
    renderPage();
    const second = screen.getByRole("article", { name: "Steg 2 Skriv svar" });
    expect(await within(second).findByRole("button", { name: /^1 förslag/ })).toBeTruthy();
    // The summary above the steps, and the line in "Före publicering", from the same read.
    expect(
      within(stepsRegion()).getByText("1 förslag kan göra flödet enklare eller billigare")
    ).toBeTruthy();
    expect(
      within(draftCheck()).getByText("1 förslag kan göra flödet enklare eller billigare")
    ).toBeTruthy();

    // The chat removed the duplicate: a new revision, and no suggestion on it.
    state.flow = ok(makeFlow({ draft_revision: 5, steps }));
    state.suggestions = suggestions(5, []);
    fireEvent.click(await screen.findByRole("button", { name: "Verktyg klart" }));

    await waitFor(() =>
      expect(within(second).queryByRole("button", { name: /^1 förslag/ })).toBeNull()
    );
    expect(screen.queryByText(/förslag kan göra flödet/)).toBeNull();
    // One request per revision.
    expect(
      api.GET.mock.calls.filter(([path]) => path === "/api/v1/flows/{id}/suggestions/")
    ).toHaveLength(2);
  });

  it("offers no measuring to someone who may not view flow traces, and reads no runs", async () => {
    state.suggestions = suggestions(4, [DUPLICATE_READ]);
    renderPage();
    expect(
      await within(stepsRegion()).findByText("1 förslag kan göra flödet enklare eller billigare")
    ).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Räkna med de senaste körningarna" })).toBeNull();
    expect(suggestionRuns()).toEqual([0]);
  });

  it("offers no measuring of a flow that has never run, and says what the suggestions rest on", async () => {
    state.suggestions = suggestions(4, [DUPLICATE_READ]);
    state.runs = ok({ count: 0, items: [], has_more: false });
    renderPage(makeFlow({ steps }), ["flows_view", "flows_manage", "flows_trace"]);
    expect(
      await within(stepsRegion()).findByText("1 förslag kan göra flödet enklare eller billigare")
    ).toBeTruthy();
    await waitFor(() =>
      expect(api.GET).toHaveBeenCalledWith("/api/v1/flows/{id}/runs/", expect.anything())
    );
    expect(screen.queryByRole("button", { name: "Räkna med de senaste körningarna" })).toBeNull();
    cleanup();

    state.runs = ok({ count: 1, items: [RUN], has_more: false });
    renderPage(makeFlow({ steps }), ["flows_view", "flows_manage", "flows_trace"]);
    expect(
      await screen.findByRole("button", { name: "Räkna med de senaste körningarna" })
    ).toBeTruthy();
    expect(screen.getByText(messages.flow_suggestions_runs_context)).toBeTruthy();
  });

  it("measures the suggestions on a press for the visit, and again only for a new revision", async () => {
    state.chat = ok({ ...CHAT, editing: true });
    state.suggestions = suggestions(4, [DUPLICATE_READ]);
    state.measured = measuredSuggestions(4);
    const { container } = renderPage(makeFlow({ steps }), [
      "flows_view",
      "flows_manage",
      "flows_trace"
    ]);
    const measure = await screen.findByRole("button", { name: "Räkna med de senaste körningarna" });
    expect(suggestionRuns()).toEqual([0]);

    fireEvent.click(measure);
    await waitFor(() => expect(state.announce).toHaveBeenCalledWith("Baserat på 8 körningar."));
    expect(screen.getByText("Baserat på 8 körningar.")).toBeTruthy();
    expect(suggestionRuns()).toEqual([0, 10]);
    await expectNoAxeViolations(container);

    // The editor is given the same measured answer; back on the list, it is not read again.
    fireEvent.click(screen.getByRole("button", { name: "Redigera Steg 2: Skriv svar" }));
    expect(screen.getByText("Förslagen räknas med 10 körningar")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Alla steg" }));
    expect(await screen.findByText("Baserat på 8 körningar.")).toBeTruthy();
    expect(suggestionRuns()).toEqual([0, 10]);

    // The chat's tools changed the draft: the new revision is measured.
    state.flow = ok(makeFlow({ draft_revision: 5, steps }));
    state.suggestions = suggestions(5, []);
    state.measured = measuredSuggestions(5);
    fireEvent.click(await screen.findByRole("button", { name: "Verktyg klart" }));
    await waitFor(() => expect(suggestionRuns()).toEqual([0, 10, 10]));

    // The way back reads the revision's plain answer, and says so.
    fireEvent.click(screen.getByRole("button", { name: "Visa utan körningarna" }));
    await waitFor(() => expect(suggestionRuns()).toEqual([0, 10, 10, 0]));
    expect(state.announce).toHaveBeenCalledWith("Förslagen bygger nu bara på flödets definition.");
    await waitFor(() => expect(screen.queryByText(/Baserat på/)).toBeNull());
    expect(screen.getByRole("button", { name: "Räkna med de senaste körningarna" })).toBeTruthy();
  });

  it("keeps a measured answer out of a re-read after a stale fix", async () => {
    state.suggestions = suggestions(4, [DUPLICATE_READ]);
    state.measured = measuredSuggestions(4);
    state.apply = refused(409, { code: "flow_suggestion_stale", message: "Gone." });
    renderPage(makeFlow({ steps }), ["flows_view", "flows_manage", "flows_trace"]);
    fireEvent.click(
      await screen.findByRole("button", { name: "Räkna med de senaste körningarna" })
    );
    expect(await screen.findByText("Baserat på 8 körningar.")).toBeTruthy();

    fireEvent.click(await cardFix());
    expect(await screen.findByRole("alert")).toBeTruthy();
    // Each measured read writes an audit entry: a refused fix reads none.
    expect(suggestionRuns()).toEqual([0, 10]);
  });

  it("fixes a suggestion from its card on the revision on screen and takes the new draft", async () => {
    state.suggestions = suggestions(4, [DUPLICATE_READ]);
    state.apply = fixed([DUPLICATE_READ.fingerprint]);
    renderPage();
    const button = await cardFix();
    const description = document.getElementById(button.getAttribute("aria-describedby") ?? "");
    expect(description?.textContent).toContain("Hänvisningen");
    expect(description?.textContent).toContain("Steget får fortfarande svaret");
    // The fixed draft has no suggestion left.
    state.suggestions = suggestions(5, []);

    fireEvent.click(button);

    await waitFor(() => expect(state.announce).toHaveBeenCalledWith("Förslaget är åtgärdat"));
    expect(applyBodies()).toEqual([
      { expected_revision: 4, fingerprints: [DUPLICATE_READ.fingerprint] }
    ]);
    // The flow came back with the answer: its revision asks for its suggestions.
    await waitFor(() =>
      expect(screen.queryByRole("button", { name: /^Åtgärda direkt ”/ })).toBeNull()
    );
    expect(suggestionReads()).toBe(2);
    expect(api.GET).not.toHaveBeenCalledWith("/api/v1/flows/{id}/", expect.anything());
  });

  it("applies only the chosen suggestion when another step also has a fix", async () => {
    const third = makeStep(3, { user_description: "Granska svaret" });
    const allSteps = [...steps, third];
    const other = { ...SECOND_DUPLICATE, steps: ["step-3", "step-1"] };
    state.suggestions = suggestions(4, [DUPLICATE_READ, other]);
    state.apply = ok({
      flow: makeFlow({ draft_revision: 5, steps: allSteps }),
      applied: [other.fingerprint],
      skipped: []
    });
    renderPage(makeFlow({ steps: allSteps }));
    await screen.findByRole("button", { name: "Granska 2 ändringar" });
    const card = within(screen.getByRole("article", { name: "Steg 3 Granska svaret" }));
    fireEvent.click(card.getByRole("button", { name: /^1 förslag/ }));
    state.suggestions = suggestions(5, [DUPLICATE_READ]);
    fireEvent.click(card.getByRole("button", { name: /^Åtgärda direkt ”/ }));

    await screen.findByRole("button", { name: "Granska 1 ändring" });
    expect(applyBodies()).toEqual([{ expected_revision: 4, fingerprints: [other.fingerprint] }]);
    expect(await cardFix()).toBeTruthy();
  });

  it("fixes every patch suggestion at once after Granska ändringar is confirmed", async () => {
    state.suggestions = suggestions(4, [DUPLICATE_READ, SECOND_DUPLICATE]);
    state.apply = fixed([DUPLICATE_READ.fingerprint, SECOND_DUPLICATE.fingerprint]);
    renderPage();

    fireEvent.click(await screen.findByRole("button", { name: "Granska 2 ändringar" }));
    const dialog = await screen.findByRole("alertdialog", {
      name: "Spara 2 ändringar i utkastet?"
    });
    expect(applyBodies()).toEqual([]);
    fireEvent.click(within(dialog).getByRole("button", { name: "Spara i utkastet" }));

    await waitFor(() => expect(state.announce).toHaveBeenCalledWith("2 förslag är åtgärdade"));
    expect(applyBodies()).toEqual([
      {
        expected_revision: 4,
        fingerprints: [DUPLICATE_READ.fingerprint, SECOND_DUPLICATE.fingerprint]
      }
    ]);
  });

  it.each(["revision", "fingerprints"])(
    "asks for another review after a change of %s",
    async (change) => {
      const original = [DUPLICATE_READ, SECOND_DUPLICATE];
      state.suggestions = suggestions(4, original);
      const { queryClient } = renderPage();
      fireEvent.click(await screen.findByRole("button", { name: "Granska 2 ändringar" }));
      const dialog = await screen.findByRole("alertdialog", {
        name: "Spara 2 ändringar i utkastet?"
      });
      expect(within(dialog).getAllByText(/Hänvisningen/)).toHaveLength(2);
      expect(within(dialog).getByText(/kan den senare hoppas över/)).toBeTruthy();
      const focused = change === "revision" ? "Spara i utkastet" : "Avbryt";
      within(dialog).getByRole("button", { name: focused }).focus();

      await act(async () => {
        const revision = change === "revision" ? 5 : 4;
        const items =
          change === "revision"
            ? original
            : [DUPLICATE_READ, { ...SECOND_DUPLICATE, fingerprint: "a".repeat(64) }];
        queryClient.setQueryData(
          flowSuggestionKeys.list("flow-1", revision),
          suggestions(revision, items).data
        );
        if (revision !== 4)
          queryClient.setQueryData(
            flowKeys.flow("flow-1"),
            makeFlow({ draft_revision: revision, steps })
          );
      });

      const review = await screen.findByRole("alertdialog", {
        name: "Granskningen är inte längre aktuell"
      });
      if (change === "fingerprints") {
        await act(async () => {
          queryClient.setQueryData(
            flowSuggestionKeys.list("flow-1", 4),
            suggestions(4, original).data
          );
        });
      }
      expect(within(review).queryByRole("button", { name: "Spara i utkastet" })).toBeNull();
      const close = within(review).getByRole("button", {
        name: "Stäng",
        description: messages.flow_suggestions_review_again
      });
      expect(within(review).getAllByRole("button")).toEqual([close]);
      expect(document.activeElement).toBe(close);
      fireEvent.click(close);
      expect(applyBodies()).toEqual([]);
    }
  );

  it("rescues focus after the last batch action disappears during review", async () => {
    state.suggestions = suggestions(4, [DUPLICATE_READ]);
    const { queryClient } = renderPage();
    const opener = await screen.findByRole("button", { name: "Granska 1 ändring" });
    opener.focus();
    fireEvent.click(opener);
    await screen.findByRole("alertdialog", { name: "Spara ändringen i utkastet?" });
    await act(async () => {
      queryClient.setQueryData(flowSuggestionKeys.list("flow-1", 4), suggestions(4, []).data);
    });
    const review = await screen.findByRole("alertdialog", {
      name: "Granskningen är inte längre aktuell"
    });
    const close = within(review).getByRole("button", {
      name: "Stäng",
      description: messages.flow_suggestions_nothing_to_review
    });
    fireEvent.click(close);
    await waitFor(() =>
      expect(document.activeElement).toBe(
        screen.getByRole("heading", { name: messages.flows_steps_heading })
      )
    );
    expect(applyBodies()).toEqual([]);
  });

  it("notes the suggestions an earlier fix made unnecessary", async () => {
    state.suggestions = suggestions(4, [DUPLICATE_READ, SECOND_DUPLICATE]);
    state.apply = fixed([DUPLICATE_READ.fingerprint], [SECOND_DUPLICATE.fingerprint]);
    renderPage();

    fireEvent.click(await screen.findByRole("button", { name: "Granska 2 ändringar" }));
    const dialog = await screen.findByRole("alertdialog", {
      name: "Spara 2 ändringar i utkastet?"
    });
    fireEvent.click(within(dialog).getByRole("button", { name: "Spara i utkastet" }));

    const title = await screen.findByText("Ett förslag hoppades över");
    const note = title.closest("[role=status]");
    expect(note).not.toBeNull();
    expect(
      within(note as HTMLElement).getByText(
        "En tidigare ändring påverkade vilka förslag som gick att genomföra. Kontrollera stegen i utkastet."
      )
    ).toBeTruthy();
    expect(state.announce).toHaveBeenCalledWith("Förslaget är åtgärdat");
    expect(state.announce).not.toHaveBeenCalledWith("2 förslag är åtgärdade");
  });

  it("explains a fix of a suggestion that no longer holds and asks for the suggestions again", async () => {
    state.suggestions = suggestions(4, [DUPLICATE_READ]);
    state.apply = refused(409, { code: "flow_suggestion_stale", message: "Gone." });
    renderPage();
    const button = await cardFix();
    expect(suggestionReads()).toBe(1);

    fireEvent.click(button);

    const notice = await screen.findByRole("alert");
    expect(within(notice).getByText("Inget förslag åtgärdades")).toBeTruthy();
    expect(within(notice).getByText(messages.flow_error_flow_suggestion_stale)).toBeTruthy();
    await waitFor(() => expect(suggestionReads()).toBe(2));
    expect(state.announce).not.toHaveBeenCalledWith("Förslaget är åtgärdat");
  });

  it("explains a fix that is not a patch with the catalogue's text", async () => {
    state.suggestions = suggestions(4, [DUPLICATE_READ]);
    state.apply = refused(409, { code: "flow_suggestion_not_patchable", message: "No." });
    renderPage();

    fireEvent.click(await cardFix());

    const notice = await screen.findByRole("alert");
    expect(
      within(notice).getByText(messages.flow_error_flow_suggestion_not_patchable)
    ).toBeTruthy();
  });

  it("makes one fix at a time: a press while one is saved is ignored", async () => {
    state.suggestions = suggestions(4, [DUPLICATE_READ]);
    let answer: (reply: Reply) => void = () => {};
    state.apply = new Promise<Reply>((resolve) => {
      answer = resolve;
    });
    renderPage();
    const button = await cardFix();

    fireEvent.click(button);
    await waitFor(() => expect(applyBodies()).toHaveLength(1));
    // The same button, now showing that it saves, and "Granska ändringar".
    fireEvent.click(button);
    fireEvent.click(screen.getByRole("button", { name: /^Granska \d+ ändring/ }));

    expect(applyBodies()).toHaveLength(1);
    expect(screen.queryByRole("alertdialog")).toBeNull();
    await act(async () => answer(fixed([DUPLICATE_READ.fingerprint])));
    await waitFor(() => expect(state.announce).toHaveBeenCalledWith("Förslaget är åtgärdat"));
  });

  it("fixes the open step's suggestion from its editor through the same call", async () => {
    setRoute("/?step=step-2");
    window.history.replaceState(null, "", "/?step=step-2");
    let answer: (reply: Reply) => void = () => {};
    state.apply = new Promise<Reply>((resolve) => {
      answer = resolve;
    });
    renderPage();
    const button = screen.getByRole("button", { name: "Åtgärda i steget" });

    fireEvent.click(button);

    await waitFor(() => expect((button as HTMLButtonElement).disabled).toBe(true));
    expect(applyBodies()).toEqual([{ expected_revision: 4, fingerprints: ["e".repeat(64)] }]);
    await act(async () => answer(fixed(["e".repeat(64)])));
    await waitFor(() => expect((button as HTMLButtonElement).disabled).toBe(false));
  });

  it("dismisses a suggestion with its code, reads the plain suggestions again and keeps focus", async () => {
    state.suggestions = suggestions(4, [DUPLICATE_READ]);
    state.dismiss = DISMISSAL;
    renderPage();
    const button = await cardDismiss();
    expect(within(draftCheck()).getByText(/^1 förslag kan göra flödet/)).toBeTruthy();
    // The core lists it as dismissed from now on.
    state.suggestions = withDismissed(4, [DISMISSED_DUPLICATE]);

    fireEvent.click(button);

    await waitFor(() =>
      expect(state.announce).toHaveBeenCalledWith(messages.flow_suggestion_dismissed_done)
    );
    expect(dismissals()).toEqual([
      {
        path: { id: "flow-1", fingerprint: DUPLICATE_READ.fingerprint },
        body: { code: "duplicate_read" }
      }
    ]);
    // The revision stays: the suggestions on screen are read once more, measuring nothing.
    expect(suggestionRuns()).toEqual([0, 0]);
    await waitFor(() =>
      expect(document.activeElement).toBe(
        screen.getByRole("button", { name: "Redigera Steg 2: Skriv svar" })
      )
    );
    // Dismissed, it counts nowhere, before publishing included.
    expect(within(draftCheck()).queryByText(/förslag kan göra flödet/)).toBeNull();
    expect(screen.getByRole("button", { name: "Visa ignorerade (1)" })).toBeTruthy();
  });

  it("measures once more after a dismissal while the page measures, and never otherwise", async () => {
    state.suggestions = suggestions(4, [DUPLICATE_READ]);
    state.measured = measuredSuggestions(4);
    state.dismiss = DISMISSAL;
    renderPage(makeFlow({ steps }), ["flows_view", "flows_manage", "flows_trace"]);
    fireEvent.click(
      await screen.findByRole("button", { name: "Räkna med de senaste körningarna" })
    );
    expect(await screen.findByText("Baserat på 8 körningar.")).toBeTruthy();
    expect(suggestionRuns()).toEqual([0, 10]);

    fireEvent.click(await cardDismiss());

    await waitFor(() =>
      expect(state.announce).toHaveBeenCalledWith(messages.flow_suggestion_dismissed_done)
    );
    // Exactly one measured read, and no plain one while the plain answer is off screen.
    expect(suggestionRuns()).toEqual([0, 10, 10]);
    // Back to the definition alone, its answer is read anew (it was dismissed since).
    fireEvent.click(screen.getByRole("button", { name: "Visa utan körningarna" }));
    await waitFor(() => expect(suggestionRuns()).toEqual([0, 10, 10, 0]));
  });

  it("explains a refused dismissal above the definition, and reads nothing again", async () => {
    state.suggestions = suggestions(4, [DUPLICATE_READ]);
    state.dismiss = refused(403, { code: "insufficient_space_permission", message: "No." });
    renderPage();

    fireEvent.click(await cardDismiss());

    const notice = await screen.findByRole("alert");
    expect(within(notice).getByText("Förslaget ignorerades inte")).toBeTruthy();
    expect(within(notice).getByText(messages.flows_refusal_no_permission)).toBeTruthy();
    expect(state.announce).not.toHaveBeenCalledWith(messages.flow_suggestion_dismissed_done);
    expect(suggestionRuns()).toEqual([0]);
  });

  it("reads the plain suggestions again when the draft no longer has the one dismissed", async () => {
    state.suggestions = suggestions(4, [DUPLICATE_READ]);
    state.dismiss = refused(409, { code: "flow_suggestion_stale", message: "Gone." });
    renderPage();

    fireEvent.click(await cardDismiss());

    const notice = await screen.findByRole("alert");
    expect(within(notice).getByText(messages.flow_error_flow_suggestion_stale)).toBeTruthy();
    await waitFor(() => expect(suggestionRuns()).toEqual([0, 0]));
  });

  it("shows the dismissed suggestions for the visit and takes a dismissal back", async () => {
    state.suggestions = withDismissed(4, [DISMISSED_DUPLICATE]);
    state.restore = { data: undefined, response: new Response(null, { status: 204 }) };
    renderPage();

    fireEvent.click(await screen.findByRole("button", { name: "Visa ignorerade (1)" }));
    // Held for the visit: the list remembers it after a step was open.
    fireEvent.click(screen.getByRole("button", { name: "Redigera Steg 2: Skriv svar" }));
    fireEvent.click(screen.getByRole("button", { name: "Alla steg" }));
    const hide = await screen.findByRole("button", { name: "Dölj ignorerade (1)" });
    expect(hide.getAttribute("aria-expanded")).toBe("true");
    expect(suggestionRuns()).toEqual([0]);

    state.suggestions = suggestions(4, [DUPLICATE_READ]);
    fireEvent.click(
      screen.getByRole("button", {
        name: "Visa ”Svaret från Steg 1: Sammanfatta skickas två gånger” igen"
      })
    );

    await waitFor(() =>
      expect(state.announce).toHaveBeenCalledWith(messages.flow_suggestion_restored_done)
    );
    expect(api.DELETE.mock.calls.map((call) => (call as unknown as [string, unknown])[1])).toEqual([
      { params: { path: { id: "flow-1", fingerprint: DUPLICATE_READ.fingerprint } } }
    ]);
    expect(suggestionRuns()).toEqual([0, 0]);
    // Back on the card, and before publishing counted again.
    expect(within(draftCheck()).getByText(/^1 förslag kan göra flödet/)).toBeTruthy();
    expect(screen.queryByRole("button", { name: /ignorerade/ })).toBeNull();
  });

  it("takes a dismissal back that someone else already took back, without a refusal", async () => {
    state.suggestions = withDismissed(4, [DISMISSED_DUPLICATE]);
    state.restore = refused(404, { message: "This suggestion is not dismissed." });
    renderPage();
    fireEvent.click(await screen.findByRole("button", { name: "Visa ignorerade (1)" }));
    state.suggestions = suggestions(4, [DUPLICATE_READ]);

    fireEvent.click(screen.getByRole("button", { name: /^Visa ”.*” igen$/ }));

    await waitFor(() =>
      expect(state.announce).toHaveBeenCalledWith(messages.flow_suggestion_restored_done)
    );
    expect(screen.queryByRole("alert")).toBeNull();
    expect(suggestionRuns()).toEqual([0, 0]);
  });

  it("brings the suggestions summary into view and focus from Före publicering", async () => {
    state.suggestions = suggestions(4, [DUPLICATE_READ]);
    const { container } = renderPage();

    fireEvent.click(await within(draftCheck()).findByRole("button", { name: "Visa förslagen" }));

    const summary = within(stepsRegion())
      .getByText("1 förslag kan göra flödet enklare eller billigare")
      .closest("[tabindex='-1']");
    expect(summary).not.toBeNull();
    expect(document.activeElement).toBe(summary);
    // Advice only: publishing is offered as before.
    expect(screen.getByRole("button", { name: "Publicera" })).toBeTruthy();
    await expectNoAxeViolations(container);
  });

  it("opens one reference card for both sides, and inserts from the definition into the chat", async () => {
    state.chat = ok({ ...CHAT, editing: false });
    state.suggestions = suggestions(4, [DUPLICATE_READ]);
    setViewport(NARROW_WINDOW);
    renderPage();
    const chat = screen.getByRole("tabpanel", { name: messages.flows_view_chat });

    const card = screen.getByRole("article", { name: "Steg 2 Skriv svar" });
    fireEvent.click(await within(card).findByRole("button", { name: /^1 förslag/ }));
    fireEvent.click(within(card).getByRole("button", { name: "Steg 1: Sammanfatta" }));
    const dialog = await screen.findByRole("dialog", { name: "Referens" });
    fireEvent.click(within(dialog).getByRole("button", { name: "Infoga i meddelandet" }));

    expect(state.inserted).toEqual(["@[Sammanfatta](step:step-1)"]);
    expect(chat.className).not.toContain("max-lg:hidden");
    expect(screen.queryByRole("dialog", { name: "Referens" })).toBeNull();
  });

  it("opens a step in the address, and Back and Forward close and reopen it", async () => {
    renderPage();
    fireEvent.click(screen.getByRole("button", { name: "Redigera Steg 2: Skriv svar" }));
    expect(screen.getByText("Redigerar step-2")).toBeTruthy();
    expect(new URL(window.location.href).searchParams.get("step")).toBe("step-2");
    expect(document.activeElement).toBe(
      screen.getByRole("region", { name: "Inställningar för Steg 2: Skriv svar" })
    );

    window.history.back();
    const open = await screen.findByRole("button", { name: "Redigera Steg 2: Skriv svar" });
    await waitFor(() => expect(document.activeElement).toBe(open));
    expect(window.location.search).toBe("");

    window.history.forward();
    expect(await screen.findByText("Redigerar step-2")).toBeTruthy();
  });

  it("goes back to the list from the editor, through the history it opened", async () => {
    const { container } = renderPage();
    fireEvent.click(screen.getByRole("button", { name: "Redigera Steg 1: Sammanfatta" }));
    fireEvent.click(screen.getByRole("button", { name: "Nästa" }));
    expect(screen.getByText("Redigerar step-2")).toBeTruthy();
    expect(new URL(window.location.href).searchParams.get("step")).toBe("step-2");

    fireEvent.click(screen.getByRole("button", { name: "Alla steg" }));
    const open = await screen.findByRole("button", { name: "Redigera Steg 2: Skriv svar" });
    await waitFor(() => expect(document.activeElement).toBe(open));
    expect(window.location.search).toBe("");
    await expectNoAxeViolations(container);
  });

  it("walks Back through the steps visited before the list", async () => {
    renderPage();
    fireEvent.click(screen.getByRole("button", { name: "Redigera Steg 1: Sammanfatta" }));
    fireEvent.click(screen.getByRole("button", { name: "Nästa" }));
    window.history.back();
    expect(await screen.findByText("Redigerar step-1")).toBeTruthy();
    expect(new URL(window.location.href).searchParams.get("step")).toBe("step-1");
  });

  it("opens the step a link names, and the list for a step the flow does not have", () => {
    setRoute("/?step=step-2");
    window.history.replaceState(null, "", "/?step=step-2");
    renderPage();
    expect(screen.getByText("Redigerar step-2")).toBeTruthy();
    cleanup();

    setRoute("/?step=step-9");
    renderPage();
    expect(screen.getByRole("button", { name: "Redigera Steg 1: Sammanfatta" })).toBeTruthy();
  });

  describe("step prompts", () => {
    const three = [
      makeStep(1, { user_description: "Sammanfatta" }),
      makeStep(2, { user_description: "Skriv svar" }),
      makeStep(3, { user_description: "Granska", input_source: "flow_input" })
    ];

    it("are not asked for by someone who may not edit the flow", async () => {
      state.prompts = {};
      renderPage(makeFlow({ steps, permissions: flowPermissions({ can_edit: false }) }));
      await act(() => new Promise((resolve) => setTimeout(resolve, 20)));
      expect(assistantReads()).toBe(0);
    });

    it("are read once per AI step for an editor, not again on a refocus", async () => {
      vi.useFakeTimers({ shouldAdvanceTime: true });
      state.prompts = {};
      renderPage();
      await waitFor(() => expect(assistantReads()).toBe(2));

      await act(() => vi.advanceTimersByTimeAsync(31_000));
      act(() => {
        focusManager.setFocused(false);
        focusManager.setFocused(true);
      });
      focusManager.setFocused(undefined);
      await act(() => vi.advanceTimersByTimeAsync(100));
      expect(assistantReads()).toBe(2);
    });

    it("are read again after a move, which may rewrite what a prompt names", async () => {
      state.prompts = { "assistant-3": "Jämför med {{step_2.output.text}}." };
      state.editor = ok(
        makeFlow({
          draft_revision: 5,
          steps: [{ ...three[1]!, step_order: 1 }, { ...three[0]!, step_order: 2 }, three[2]!]
        })
      );
      renderPage(makeFlow({ steps: three }));
      const granska = () => screen.getByRole("article", { name: "Steg 3 Granska" });
      expect(await within(granska()).findByText("Steg 2: Skriv svar")).toBeTruthy();
      expect(assistantReads()).toBe(3);

      // The core follows the moved step: the prompt now names it by its new place.
      state.prompts = { "assistant-3": "Jämför med {{step_1.output.text}}." };
      fireEvent.click(screen.getByRole("button", { name: "Flytta upp Steg 2: Skriv svar" }));
      expect(await within(granska()).findByText("Steg 1: Skriv svar")).toBeTruthy();
      expect(within(granska()).queryByText("Steg 2: Sammanfatta")).toBeNull();
      await act(() => new Promise((resolve) => setTimeout(resolve, 20)));
      expect(assistantReads()).toBe(6);
    });

    it("transitions chat changes only with a visible tab and step list, and absorbs a skipped transition", async () => {
      const chat = { flow_id: "flow-1", assistant_id: "assistant-chat", session_id: "session-1" };
      state.chat = ok({ ...chat, editing: true });
      state.prompts = {};
      state.flow = ok(makeFlow({ draft_revision: 5, steps }));
      // A browser whose transition is skipped (the tab hidden meanwhile): the
      // change applies, and the transition's promises reject, which the page
      // must take without an unhandled rejection.
      const skipped = () => Promise.reject(new Error("Document hidden"));
      const start = vi.fn((apply: () => void) => {
        apply();
        return { ready: skipped(), finished: skipped(), updateCallbackDone: Promise.resolve() };
      });
      Object.defineProperty(document, "startViewTransition", { value: start, configurable: true });
      const visibility = vi.spyOn(document, "visibilityState", "get");
      try {
        renderPage();
        await waitFor(() => expect(assistantReads()).toBe(2));

        const heading = screen.getByRole("heading", { level: 2, name: "Steg" });
        let listVisible = true;
        Object.defineProperty(heading, "getClientRects", {
          value: () => (listVisible ? [new DOMRect(0, 0, 200, 24)] : [])
        });

        visibility.mockReturnValue("hidden");
        state.flow = ok(
          makeFlow({
            draft_revision: 6,
            steps: [
              makeStep(1, { user_description: "Sammanfatta" }),
              makeStep(2, { user_description: "Skriv brev" })
            ]
          })
        );
        fireEvent.click(await screen.findByRole("button", { name: "Verktyg klart" }));
        await screen.findByRole("article", { name: "Steg 2 Skriv brev" });
        expect(start).not.toHaveBeenCalled();

        visibility.mockReturnValue("visible");
        listVisible = false;
        state.flow = ok(makeFlow({ draft_revision: 7, steps: three }));
        fireEvent.click(await screen.findByRole("button", { name: "Verktyg klart" }));
        const added = await screen.findByRole("article", { name: "Steg 3 Granska" });
        expect(added.hasAttribute("data-highlight")).toBe(true);
        expect(start).not.toHaveBeenCalled();

        listVisible = true;
        state.flow = ok(makeFlow({ draft_revision: 8, steps }));
        fireEvent.click(await screen.findByRole("button", { name: "Verktyg klart" }));
        await waitFor(() => expect(added.isConnected).toBe(false));
        expect(start).toHaveBeenCalledTimes(1);
      } finally {
        visibility.mockRestore();
        delete (document as { startViewTransition?: unknown }).startViewTransition;
      }
    });

    it("are read again after the chat's tools changed the flow", async () => {
      const chat = { flow_id: "flow-1", assistant_id: "assistant-chat", session_id: "session-1" };
      state.chat = ok({ ...chat, editing: true });
      state.prompts = {};
      state.flow = ok(makeFlow({ draft_revision: 5, steps }));
      renderPage();
      await waitFor(() => expect(assistantReads()).toBe(2));

      fireEvent.click(await screen.findByRole("button", { name: "Verktyg klart" }));
      await waitFor(() => expect(assistantReads()).toBe(4));
      await act(() => new Promise((resolve) => setTimeout(resolve, 20)));
      expect(assistantReads()).toBe(4);
    });
  });
});
