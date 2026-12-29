import { modelDisplayName } from "@/lib/models/model-display-name";
import type { Schema } from "@/lib/api/models";
import { citedSourceIndices } from "@/lib/chat/inref";
import { asString, hostOf } from "@/lib/chat/metadata";
import type { EneoUIMessage, KnowledgeOrigin, StatedContext } from "@/lib/chat/types";
import {
  mcpReferencesFromParts,
  mergeSources,
  sessionDataFromParts,
  type SourceChip
} from "./message-parts";
import { eneoToolMetadata, isSkillCall, type AttachedFile } from "./tool-presentation";

/**
 * The activity of one assistant turn, derived from its message parts: the
 * ordered steps (reasoning, knowledge retrieval, tool calls, skills, writing
 * the answer), the numbered sources and a summary for the activity pill.
 * Pure data; the pill and the Aktivitet panel render it. Durations are not
 * part of the message data: they come from client measurements
 * (activity-timings.ts) and are only shown when known.
 */

type Part = EneoUIMessage["parts"][number];
export type ToolPart = Extract<Part, { type: "dynamic-tool" }>;
type McpReference = Schema<"McpToolReferencePublic">;

/** `stopped`: the turn ended (stopped or failed) before the step finished. */
export type StepStatus =
  "waiting" | "running" | "done" | "error" | "denied" | "stopped" | "previous-attempt";

export type ActivityStep =
  | { kind: "reasoning"; key: string; status: StepStatus; text: string }
  | {
      kind: "knowledge";
      key: string;
      status: StepStatus;
      /**
       * Number of retrieved documents. Null when only the cited ones are known:
       * for an answer that was opened again, and for one whose assistant
       * searches while it answers, as with specialists.
       */
      hits: number | null;
      /** The knowledge the hits came from (only what we can name). */
      origins: KnowledgeOrigin[];
    }
  | {
      kind: "tool";
      key: string;
      status: StepStatus;
      /**
       * The calls made in one go: the model's parallel calls, and calls that
       * followed each other without any text or reasoning between them. A
       * lone call is a step of one.
       */
      calls: ToolCall[];
    }
  | { kind: "skill"; key: string; status: StepStatus; part: ToolPart }
  | {
      kind: "answer";
      key: string;
      status: StepStatus;
      model: string | null;
      tokens: number | null;
    };

export type ToolCall = {
  part: ToolPart;
  status: StepStatus;
  /** Approval record for tools that needed approval; null when none was needed. */
  approval: "approved" | "denied" | null;
  /** MCP resources this call read (documents with page ranges, pages). */
  references: McpReference[];
};

export type ActivitySource = SourceChip & {
  /** Where the source lives: the knowledge's name or the web host. */
  origin: string | null;
  /** The pages it was cited from, when the reference says ("4, 9"). */
  pageRange: string | null;
};

export type Activity = {
  /**
   * What the turn told the model about the present (date, time, zone), or
   * null for a turn that stated nothing or predates the record. Not a step,
   * since the assistant did nothing to get it, so it is not counted.
   */
  context: StatedContext | null;
  steps: ActivityStep[];
  sources: ActivitySource[];
  /** The files attached to the turn, so a read of one can be named. */
  files: AttachedFile[];
  /** True when there is something worth opening the panel for. */
  hasActivity: boolean;
  running: boolean;
  errorCount: number;
};

function eneoMetadata(value: unknown): Record<string, unknown> {
  if (!value || typeof value !== "object" || !("eneo" in value)) return {};
  const eneo = (value as { eneo?: unknown }).eneo;
  return eneo && typeof eneo === "object" ? (eneo as Record<string, unknown>) : {};
}

function toolStatus(part: ToolPart): StepStatus {
  switch (part.state) {
    case "input-streaming":
    case "approval-requested":
      return "waiting";
    case "input-available":
    case "approval-responded":
      return "running";
    case "output-available":
      return "done";
    case "output-denied":
      return "denied";
    case "output-error":
      return part.errorText === "denied" || part.errorText === "timeout_denied"
        ? "denied"
        : "error";
    default:
      return "waiting";
  }
}

/** The status of a group of calls: whatever is still going on, else the worst outcome. */
const STATUS_PRIORITY: readonly StepStatus[] = [
  "running",
  "waiting",
  "error",
  "denied",
  "stopped",
  "done",
  "previous-attempt"
];

export function toolGroupStatus(calls: readonly { status: StepStatus }[]): StepStatus {
  for (const status of STATUS_PRIORITY) {
    if (calls.some((call) => call.status === status)) return status;
  }
  return "done";
}

/** The same server/tool may retry with different arguments, even across step groups. */
function previousToolAttempts(parts: Part[], streaming: boolean): Set<string> {
  const succeeded = new Set<string>();
  const previous = new Set<string>();
  for (let index = parts.length - 1; index >= 0; index--) {
    const part = parts[index]!;
    if (part.type !== "dynamic-tool" || isSkillCall(part)) continue;
    const metadata = eneoToolMetadata(part);
    if (metadata.approved === false) continue;
    const key = JSON.stringify([metadata.server_name ?? "", part.toolName]);
    const output =
      part.output && typeof part.output === "object"
        ? (part.output as Record<string, unknown>)
        : null;
    const result = metadata.result_status ?? output?.status;
    if (part.state === "output-available" && (result === "succeeded" || result === "completed")) {
      succeeded.add(key);
    } else if (toolStatus(part) === "error" && (streaming || succeeded.has(key))) {
      previous.add(part.toolCallId);
    }
  }
  return previous;
}

/** Approval decisions from the stream's approval parts and persisted tool calls. */
function approvals(parts: Part[]): Map<string, "approved" | "denied"> {
  const decisions = new Map<string, "approved" | "denied">();
  for (const part of parts) {
    if (part.type !== "data-tool-approval") continue;
    for (const tool of part.data.tools) {
      if (!tool.tool_call_id) continue;
      if (part.data.status === "timeout_denied" || tool.approved === false) {
        decisions.set(tool.tool_call_id, "denied");
      } else if (tool.approved === true) {
        decisions.set(tool.tool_call_id, "approved");
      }
    }
  }
  return decisions;
}

function toolApproval(
  part: ToolPart,
  decisions: Map<string, "approved" | "denied">
): "approved" | "denied" | null {
  const persisted = eneoToolMetadata(part).approved;
  if (persisted === true) return "approved";
  if (persisted === false) return "denied";
  return decisions.get(part.toolCallId) ?? null;
}

/** The partner's knowledge by the id its documents carry. */
function originsByDocumentId(knowledge: KnowledgeOrigin[]): Map<string, KnowledgeOrigin> {
  return new Map(
    knowledge.flatMap((origin) => (origin.itemIds ?? [origin.id]).map((id) => [id, origin]))
  );
}

/** The knowledge a document was found in, or null when the partner no longer has it. */
function sourceDocumentOrigin(
  part: Extract<Part, { type: "source-document" }>,
  byId: Map<string, KnowledgeOrigin>
): KnowledgeOrigin | null {
  const eneo = eneoMetadata(part.providerMetadata);
  const id = eneo.group_id ?? eneo.website_id ?? eneo.integration_knowledge_id;
  return byId.get(asString(id) ?? "") ?? null;
}

/** Whether the answer came with this visit's stream; otherwise it was opened again. */
function isStreamed(parts: Part[]): boolean {
  return sessionDataFromParts(parts) !== null;
}

function knowledgeStep(
  parts: Part[],
  knowledge: KnowledgeOrigin[]
): Extract<ActivityStep, { kind: "knowledge" }> | null {
  const documents = parts.filter(
    (part): part is Extract<Part, { type: "source-document" }> => part.type === "source-document"
  );
  if (documents.length === 0) return null;
  const byId = originsByDocumentId(knowledge);
  const origins: KnowledgeOrigin[] = [];
  for (const document of documents) {
    const origin = sourceDocumentOrigin(document, byId);
    if (origin && !origins.includes(origin)) origins.push(origin);
  }
  // What a search before the answer found is sent before the answer's first text.
  const answer = parts.findIndex((part) => part.type === "text");
  const found = documents.filter((part) => answer === -1 || parts.indexOf(part) < answer);
  const hits = isStreamed(parts) && found.length > 0 ? found.length : null;
  return { kind: "knowledge", key: "knowledge", status: "done", hits, origins };
}

/** From a live answer's session data, else what was saved with the answer. */
function statedContext(message: EneoUIMessage): StatedContext | null {
  for (const part of message.parts) {
    if (part.type === "data-session") return part.data.stated_context ?? null;
  }
  return message.metadata?.statedContext ?? null;
}

/** The model that wrote an answer: its nickname, else a readable form of its name. */
export function modelName(message: EneoUIMessage): string | null {
  const fromMetadata = message.metadata?.completionModel;
  if (fromMetadata) {
    return (
      modelDisplayName({
        nickname: asString(fromMetadata.nickname),
        name: asString(fromMetadata.name) ?? ""
      }) || null
    );
  }
  const session = message.parts.find((part) => part.type === "data-session");
  if (session?.type === "data-session" && session.data.completion_model) {
    const model = session.data.completion_model;
    return (
      modelDisplayName({ nickname: asString(model.nickname), name: asString(model.name) ?? "" }) ||
      null
    );
  }
  return null;
}

/** The sources of a message, numbered in citation order, with where they come from. */
function activitySources(
  message: EneoUIMessage,
  knowledge: KnowledgeOrigin[],
  answerText: string,
  streaming: boolean
): ActivitySource[] {
  const mcpReferences = mcpReferencesFromParts(message.parts, message.metadata?.mcpToolReferences);
  const chips = mergeSources(message.parts, message.metadata?.webSearchReferences, mcpReferences);
  const citedIndices = citedSourceIndices(
    answerText,
    chips.map((chip) => chip.sourceId)
  );
  // The stream includes every retrieved source; history stores only cited ones.
  // Number both views by first citation. An answer that is being written shows
  // what was retrieved until it cites something. Once it is finished, a
  // retrieved source that it never cites is not one of its sources.
  const uncited = streaming || !isStreamed(message.parts) ? chips : [];
  const visibleChips =
    citedIndices.length > 0 ? citedIndices.map((index) => chips[index]!) : uncited;
  const byId = originsByDocumentId(knowledge);
  const documents = new Map(
    message.parts
      .filter(
        (part): part is Extract<Part, { type: "source-document" }> =>
          part.type === "source-document"
      )
      .map((part) => [part.sourceId, sourceDocumentOrigin(part, byId)?.name])
  );
  return visibleChips.map((chip) => {
    // A file imported on its own gives the knowledge its name: say where it is instead.
    const name = documents.get(chip.sourceId);
    const knowledgeName = name === chip.title ? null : name;
    // A section is already part of an MCP source's title.
    const snippet = chip.mcpSnippet;
    return {
      ...chip,
      origin: knowledgeName ?? hostOf(chip.url) ?? hostOf(snippet?.uri) ?? null,
      pageRange: snippet?.pageRange ?? null
    };
  });
}

/**
 * Derives the activity for an assistant message. `streaming` marks the turn
 * that is still being generated (its last step is running).
 */
/**
 * The files attached across a conversation, from every turn's session data:
 * a later turn reads a file an earlier one attached, so naming it needs all
 * of them.
 */
export function conversationFiles(messages: readonly EneoUIMessage[]): AttachedFile[] {
  const files = new Map<string, AttachedFile>();
  const add = (file: { id: string; name: string }) =>
    files.set(file.id, { id: file.id, name: file.name });
  for (const message of messages) {
    // History keeps a question's files on the user message; a live turn
    // lists them in the answer's session data.
    for (const file of message.metadata?.files ?? []) add(file);
    for (const part of message.parts) {
      if (part.type === "data-session") part.data.files.forEach(add);
    }
  }
  return [...files.values()];
}

export function deriveActivity(
  message: EneoUIMessage,
  {
    streaming = false,
    knowledge = [],
    tokens = null,
    files: knownFiles = []
  }: {
    streaming?: boolean;
    knowledge?: KnowledgeOrigin[];
    tokens?: number | null;
    /** Files attached earlier in the conversation (`conversationFiles`). */
    files?: AttachedFile[];
  } = {}
): Activity {
  const parts = message.parts;
  const decisions = approvals(parts);
  const previousAttempts = previousToolAttempts(parts, streaming);
  const mcpReferences = mcpReferencesFromParts(parts, message.metadata?.mcpToolReferences);
  const steps: ActivityStep[] = [];

  const knowledgeRetrieval = knowledgeStep(parts, knowledge);
  if (knowledgeRetrieval) steps.push(knowledgeRetrieval);

  let reasoningIndex = 0;
  // Tool calls join the open group until text, reasoning or a skill comes
  // between: the group's key is its first call's, so it stays stable while
  // later calls arrive.
  let group: Extract<ActivityStep, { kind: "tool" }> | null = null;
  for (const part of parts) {
    if (part.type === "reasoning") {
      if (!part.text.trim() && part.state !== "streaming") continue;
      group = null;
      steps.push({
        kind: "reasoning",
        key: `reasoning-${reasoningIndex++}`,
        status: part.state === "streaming" ? "running" : "done",
        text: part.text
      });
    } else if (part.type === "text") {
      if (part.text.trim()) group = null;
    } else if (part.type === "dynamic-tool") {
      if (isSkillCall(part)) {
        group = null;
        steps.push({
          kind: "skill",
          key: `skill-${part.toolCallId}`,
          status: toolStatus(part),
          part
        });
      } else {
        const call: ToolCall = {
          part,
          status: previousAttempts.has(part.toolCallId) ? "previous-attempt" : toolStatus(part),
          approval: toolApproval(part, decisions),
          references: mcpReferences.filter(
            (reference) =>
              reference.tool_call_id === part.toolCallId &&
              !(reference.mime_type ?? "").startsWith("image/")
          )
        };
        if (!group) {
          group = { kind: "tool", key: `tool-${part.toolCallId}`, status: call.status, calls: [] };
          steps.push(group);
        }
        group.calls.push(call);
        group.status = toolGroupStatus(group.calls);
      }
    }
  }

  const text = parts
    .filter((part) => part.type === "text")
    .map((part) => part.text)
    .join("");
  const lastPart = parts.at(-1);
  const writing = streaming && lastPart?.type === "text";
  const answerTokens = tokens ?? message.metadata?.tokens?.completion ?? null;
  if (text.trim() || writing) {
    steps.push({
      kind: "answer",
      key: "answer",
      status: writing ? "running" : streaming ? "waiting" : "done",
      model: modelName(message),
      tokens: answerTokens && answerTokens > 0 ? answerTokens : null
    });
  }

  // A finished turn has no running steps: whatever did not complete was cut off.
  if (!streaming) {
    const cutOff = (status: StepStatus) =>
      status === "running" || status === "waiting" ? "stopped" : status;
    for (const step of steps) {
      step.status = cutOff(step.status);
      if (step.kind === "tool") for (const call of step.calls) call.status = cutOff(call.status);
    }
  }

  const sources = activitySources(message, knowledge, text, streaming);
  const files = [
    ...knownFiles,
    ...conversationFiles([message]).filter((file) => !knownFiles.some((k) => k.id === file.id))
  ];
  const meaningfulSteps = steps.filter((step) => step.kind !== "answer");
  const errorCount = steps.reduce(
    (count, step) =>
      count +
      (step.kind === "tool"
        ? step.calls.filter((call) => call.status === "error").length
        : Number(step.status === "error")),
    0
  );
  return {
    context: statedContext(message),
    steps,
    sources,
    files,
    hasActivity: meaningfulSteps.length > 0 || sources.length > 0,
    running: streaming,
    errorCount
  };
}

/** The step to name in the live pill while a turn streams: the last unfinished one. */
export function currentStep(activity: Activity): ActivityStep | null {
  if (!activity.running) return null;
  for (let index = activity.steps.length - 1; index >= 0; index--) {
    const step = activity.steps[index]!;
    if (step.status === "running" || step.status === "waiting") return step;
  }
  return activity.steps.at(-1) ?? null;
}
