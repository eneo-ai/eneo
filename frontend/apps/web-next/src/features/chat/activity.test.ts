import {
  mixedAnswer,
  mixedMessage
} from "../../../../../packages/eneo-js/src/endpoints/mixed-citation.fixture.js";
import { displayMessage, mapSessionMessages } from "@/lib/chat/map-session";
import { describe, expect, it } from "vitest";
import { resolveInrefs } from "@/lib/chat/inref";
import type { EneoUIMessage } from "@/lib/chat/types";
import { currentStep, deriveActivity } from "./activity";
import { ActivityTimings } from "./activity-timings";

type Part = EneoUIMessage["parts"][number];

const knowledge = [
  { id: "group-1", name: "Upphandlingspolicy", kind: "collection" as const },
  { id: "site-1", name: "LOU-vägledning", kind: "website" as const }
];

const doc = (sourceId: string, title: string, origin: { group_id?: string; website_id?: string }) =>
  ({
    type: "source-document",
    sourceId,
    mediaType: "text/plain",
    title,
    providerMetadata: { eneo: { id: sourceId, metadata: { title }, ...origin } }
  }) as Part;

const tool = (id: string, state: string, extra: Record<string, unknown> = {}) =>
  ({
    type: "dynamic-tool",
    toolName: "lou_troskelvarden",
    toolCallId: id,
    state,
    input: { ar: 2026 },
    providerMetadata: { eneo: { server_name: "lou", title: null, purpose: null } },
    ...extra
  }) as Part;

function assistant(parts: Part[], metadata: EneoUIMessage["metadata"] = {}): EneoUIMessage {
  return { id: "a-1", role: "assistant", parts, metadata };
}

describe("deriveActivity", () => {
  it("numbers the same mixed captures in rendered stream and history", () => {
    const [report] = mixedMessage.mcp_tool_references;
    const [handbook] = mixedMessage.references;
    const live = displayMessage(
      assistant([
        {
          type: "data-session",
          data: {
            session_id: "s",
            answer_format: "parts-v1",
            files: [],
            web_search_references: [],
            completion_model: null
          }
        },
        doc(handbook!.id, handbook!.metadata.title, {}),
        { type: "data-mcp-tool-references", data: { mcp_tool_references: [report!] } },
        ...mixedAnswer.parts.map((part): Part =>
          part.type === "text"
            ? part
            : { type: "data-citation", data: { source_id: part.source_id } }
        )
      ])
    );
    const [, saved] = mapSessionMessages([
      {
        ...mixedMessage,
        id: "m",
        question: "?",
        files: [],
        tools: { assistants: [] },
        generated_files: []
      }
    ]);
    for (const message of [live, saved!]) {
      const activity = deriveActivity(message);
      expect(activity.sources.map(({ title }) => title)).toEqual(["Rapporten", "Handboken"]);
      expect(resolveInrefs(mixedMessage.answer, activity.citationIndex)).toBe(
        "Först \uE0001\uE001 sedan \uE0002\uE001 och igen \uE0001\uE001"
      );
    }
  });

  it("orders retrieval, reasoning, tools and the answer as steps with named origins", () => {
    const activity = deriveActivity(
      assistant(
        [
          doc("d1", "Policy.pdf", { group_id: "group-1" }),
          doc("d2", "LOU 19 kap.", { website_id: "site-1" }),
          doc("d3", "Bilaga.pdf", { group_id: "group-1" }),
          { type: "reasoning", text: "Jämför tre kommuner.", state: "done" },
          tool("call-1", "output-available", { output: { status: "succeeded" } }),
          { type: "text", text: "Svaret.", state: "done" }
        ],
        {
          completionModel: { id: "m", name: "claude-haiku-4-5", nickname: "Claude Haiku 4.5" },
          tokens: { completion: 1842 }
        }
      ),
      { knowledge }
    );

    expect(activity.steps.map((step) => step.kind)).toEqual([
      "knowledge",
      "reasoning",
      "tool",
      "answer"
    ]);
    const retrieval = activity.steps[0]!;
    expect(retrieval).toMatchObject({ kind: "knowledge", hits: 3 });
    if (retrieval.kind === "knowledge") {
      expect(retrieval.origins.map((origin) => origin.name)).toEqual([
        "Upphandlingspolicy",
        "LOU-vägledning"
      ]);
    }
    expect(activity.steps.at(-1)).toMatchObject({
      kind: "answer",
      status: "done",
      model: "Claude Haiku 4.5",
      tokens: 1842
    });
    expect(activity.sources.map((source) => [source.title, source.origin])).toEqual([
      ["Policy.pdf", "Upphandlingspolicy"],
      ["LOU 19 kap.", "LOU-vägledning"],
      ["Bilaga.pdf", "Upphandlingspolicy"]
    ]);
    expect(activity.hasActivity).toBe(true);
    expect(activity.errorCount).toBe(0);
  });

  it("has nothing to show for a plain answer", () => {
    const activity = deriveActivity(assistant([{ type: "text", text: "Hej!", state: "done" }]));
    expect(activity.hasActivity).toBe(false);
    expect(activity.sources).toEqual([]);
  });

  it("numbers only cited sources by first use in live and saved answers", () => {
    const first = doc("aaaaaaaa-1111", "kaffe_tips", {});
    const unused = doc("bbbbbbbb-2222", "kaffe_tips", {});
    const third = doc("cccccccc-3333", "kaffe_tips", {});
    const answer =
      'Smak<inref id="aaaaaaaa"/>. Rostning<inref id="cccccccc"/>. Espresso<inref id="aaaaaaaa"/>.';
    const live = deriveActivity(
      assistant([first, unused, third, { type: "text", text: answer, state: "streaming" }]),
      { streaming: true }
    );
    const saved = deriveActivity(
      assistant([first, third, { type: "text", text: answer, state: "done" }])
    );

    expect(live.steps[0]).toMatchObject({ kind: "knowledge", hits: 3 });
    expect(live.sources.map((source) => source.sourceId)).toEqual([
      "aaaaaaaa-1111",
      "cccccccc-3333"
    ]);
    expect(saved.sources.map((source) => source.sourceId)).toEqual(
      live.sources.map((source) => source.sourceId)
    );
    expect(live.sources.map((source) => source.title)).toEqual(["kaffe_tips", "kaffe_tips"]);
    expect(resolveInrefs(answer, live.citationIndex)).toBe(
      "Smak\uE0001\uE001. Rostning\uE0002\uE001. Espresso\uE0001\uE001."
    );
    expect(resolveInrefs(answer, saved.citationIndex)).toBe(
      "Smak\uE0001\uE001. Rostning\uE0002\uE001. Espresso\uE0001\uE001."
    );
  });

  it("keeps distinct MCP excerpts from one document in citation order", () => {
    const blobId = "11111111-1111-1111-1111-111111111111";
    const references = [0, 1, 2].map((chunk) => ({
      id: `${String(chunk + 1).repeat(8)}-aaaa-4aaa-8aaa-aaaaaaaaaaaa`,
      uri: `eneo://info-blob/${blobId}#chunk-${chunk}`,
      mime_type: "text/plain",
      content: `Excerpt ${chunk}`,
      meta: { title: "kaffe_tips", info_blob_id: blobId },
      tool_call_id: "knowledge-call"
    }));
    const answer =
      'Smak<inref id="11111111"/>. Rostning<inref id="33333333"/>. Espresso<inref id="11111111"/>.';
    const live = deriveActivity(
      assistant([
        { type: "data-mcp-tool-references", data: { mcp_tool_references: references } },
        { type: "text", text: answer, state: "streaming" }
      ]),
      { streaming: true }
    );
    const saved = deriveActivity(
      assistant([{ type: "text", text: answer, state: "done" }], {
        mcpToolReferences: [references[0]!, references[2]!]
      })
    );

    for (const activity of [live, saved]) {
      expect(activity.sources).toHaveLength(1);
      const document = activity.sources[0]!;
      expect(
        [document, ...(document.otherPassages ?? [])].map((passage) => passage.mcpSnippet?.uri)
      ).toEqual([references[0]!.uri, references[2]!.uri]);
      expect(resolveInrefs(answer, activity.citationIndex)).toBe(
        "Smak\uE0001\uE001. Rostning\uE0002\uE001. Espresso\uE0001\uE001."
      );
    }
  });

  it("attributes a final citation to the specialist with the matching reference id", () => {
    const id = "a5477f85-0000";
    const source = { id, uri: "https://example.test/it", meta: { title: "IT policy" } };
    const activity = deriveActivity(
      assistant([
        {
          type: "data-consultation",
          id: "c",
          data: {
            id: "c",
            assistant_id: "a",
            ordinal: 1,
            assistant_name: "IT-drift",
            status: "complete",
            question: "Policy?",
            answer: "Yes.",
            references: [source]
          }
        },
        { type: "data-mcp-tool-references", data: { mcp_tool_references: [source] } },
        { type: "text", text: 'Yes.<inref id="a5477f85"/>', state: "done" }
      ])
    );
    expect(activity.sources).toMatchObject([{ sourceId: id, viaSpecialist: "IT-drift" }]);
  });

  it("keeps retrieval hits in the step while the live answer has no citations", () => {
    const first = doc("aaaaaaaa-1111", "kaffe_tips", {});
    const second = doc("bbbbbbbb-2222", "kaffe_tips", {});
    const activity = deriveActivity(
      assistant([
        {
          type: "data-session",
          data: { session_id: "s", completion_model: null, files: [], web_search_references: [] }
        },
        first,
        second,
        { type: "text", text: 'Smak<inref id="bbbbbbbb">', state: "streaming" }
      ]),
      { streaming: true }
    );
    expect(activity.steps[0]).toMatchObject({ kind: "knowledge", hits: 2 });
    expect(activity.sources).toEqual([]);
  });

  it("records approvals from persisted calls and the stream's approval parts", () => {
    const activity = deriveActivity(
      assistant([
        tool("call-1", "output-available", {
          providerMetadata: { eneo: { server_name: "jira", approved: true } }
        }),
        tool("call-2", "output-error", { errorText: "timeout_denied" }),
        {
          type: "data-tool-approval",
          id: "appr-1",
          data: {
            approval_id: "appr-1",
            status: "timeout_denied",
            tools: [{ server_name: "slack", tool_name: "post", tool_call_id: "call-2" }]
          }
        }
      ])
    );
    // Both calls came back to back: one step, the denial sets its status.
    const [step] = activity.steps;
    expect(step).toMatchObject({ kind: "tool", key: "tool-call-1", status: "denied" });
    expect(step?.kind === "tool" && step.calls.map((call) => call.approval)).toEqual([
      "approved",
      "denied"
    ]);
  });

  it("groups calls made in one go and splits them on text or reasoning", () => {
    const activity = deriveActivity(
      assistant([
        tool("call-1", "output-available"),
        tool("call-2", "input-available"),
        tool("call-3", "output-error", { errorText: "TimeoutError" }),
        { type: "text", text: "Mellanliggande.", state: "done" },
        tool("call-4", "output-available"),
        { type: "reasoning", text: "Vidare.", state: "done" },
        tool("call-5", "output-available")
      ]),
      { streaming: true }
    );
    expect(
      activity.steps.map((step) =>
        step.kind === "tool" ? [step.key, step.status, step.calls.length] : step.kind
      )
    ).toEqual([
      ["tool-call-1", "running", 3],
      ["tool-call-4", "done", 1],
      "reasoning",
      ["tool-call-5", "done", 1],
      "answer"
    ]);
    // While replying, the model can still correct the failed call.
    expect(activity.errorCount).toBe(0);
  });

  it("names the running step while streaming and stops unfinished steps afterwards", () => {
    const parts: Part[] = [
      { type: "reasoning", text: "Tänker…", state: "done" },
      tool("call-1", "input-available")
    ];
    const live = deriveActivity(assistant(parts), { streaming: true });
    expect(live.running).toBe(true);
    expect(currentStep(live)).toMatchObject({ kind: "tool", status: "running" });

    const stopped = deriveActivity(assistant(parts));
    expect(stopped.steps.at(-1)).toMatchObject({ kind: "tool", status: "stopped" });
    expect(currentStep(stopped)).toBeNull();
  });

  it("marks a failed call followed by the same tool's success as a previous attempt, across step groups", () => {
    const failed = tool("bad", "output-error", { errorText: "Invalid arguments" });
    const activity = deriveActivity(
      assistant([
        failed,
        { type: "reasoning", text: "Try a smaller input", state: "done" },
        tool("good", "output-available", { output: { status: "succeeded" } })
      ])
    );
    const calls = activity.steps.flatMap((step) => (step.kind === "tool" ? step.calls : []));
    expect(calls.map((call) => call.status)).toEqual(["previous-attempt", "done"]);
    expect(activity.errorCount).toBe(0);
    expect(failed).toMatchObject({ state: "output-error", errorText: "Invalid arguments" });
  });

  it("keeps later and unrelated failures unresolved, and denials distinct", () => {
    const activity = deriveActivity(
      assistant([
        tool("success", "output-available", { output: { status: "succeeded" } }),
        tool("failed", "output-error", { errorText: "Failed" }),
        tool("other", "output-available", {
          toolName: "other_tool",
          output: { status: "succeeded" }
        }),
        tool("denied", "output-error", { errorText: "denied" })
      ])
    );
    expect(activity.errorCount).toBe(1);
    expect(activity.steps[0]).toMatchObject({ status: "error" });
    const live = deriveActivity(
      assistant([tool("failed", "output-error", { errorText: "Failed" })]),
      { streaming: true }
    );
    expect(live.errorCount).toBe(0);
    expect(live.steps[0]).toMatchObject({ status: "previous-attempt" });
  });

  it("counts failed tool calls as errors", () => {
    const activity = deriveActivity(
      assistant([tool("call-1", "output-error", { errorText: "TimeoutError" })])
    );
    expect(activity.errorCount).toBe(1);
  });

  it("lists MCP resources under the tool call that read them", () => {
    const reference = {
      id: "ref-1",
      uri: "eneo://docs/policy",
      content: "…",
      tool_call_id: "call-1",
      meta: { title: "Policy", pageRange: "4, 9" }
    };
    const activity = deriveActivity(
      assistant([
        tool("call-1", "output-available"),
        { type: "data-mcp-tool-references", data: { mcp_tool_references: [reference] } }
      ])
    );
    const step = activity.steps[0]!;
    expect(step.kind === "tool" && step.calls[0]?.references.map((ref) => ref.id)).toEqual([
      "ref-1"
    ]);
    expect(activity.sources[0]).toMatchObject({ title: "Policy", pageRange: "4, 9" });
  });

  it("never labels a section as a page range", () => {
    const reference = {
      id: "ref-2",
      uri: "eneo://docs/policy",
      content: "…",
      tool_call_id: "call-1",
      meta: { title: "Policy", section: "Avsnitt 4" }
    };
    const activity = deriveActivity(
      assistant([
        tool("call-1", "output-available"),
        { type: "data-mcp-tool-references", data: { mcp_tool_references: [reference] } }
      ])
    );
    expect(activity.sources[0]).toMatchObject({ pageRange: null });
    expect(activity.sources[0]?.title).toContain("Avsnitt 4");
  });
});

describe("ActivityTimings", () => {
  it("measures a streamed turn and its steps, and nothing for history", () => {
    const timings = new ActivityTimings();
    const user: EneoUIMessage = { id: "u-1", role: "user", parts: [] };
    let listened = 0;
    timings.subscribe(() => listened++);

    timings.markSent(1_000);
    const thinking = assistant([{ type: "reasoning", text: "…", state: "streaming" }]);
    timings.observe([user, thinking], true, 1_500);
    const thought = assistant([
      { type: "reasoning", text: "…", state: "done" },
      { type: "text", text: "Svar", state: "streaming" }
    ]);
    timings.observe([user, thought], true, 2_700);
    timings.markTokens(120);
    timings.observe([user, thought], false, 4_000);

    expect(timings.durations("a-1")).toEqual({
      totalMs: 3_000,
      stepMs: { "reasoning-0": 1_200, answer: 1_300 },
      tokens: 120,
      finishedAt: new Date(4_000).toISOString()
    });
    expect(timings.durations("history-1")).toBeNull();
    expect(listened).toBeGreaterThan(0);
  });
});
