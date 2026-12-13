import type { ToolCallRecord } from "@/features/chat/side-panel/message-tool-calls";
import type { FlowPublic } from "../editor/step-types";

/** The loopback server the flow chat's tools run on (the backend's `FLOWS_SERVER_NAME`). */
export const FLOWS_SERVER_NAME = "flows";

/** A call on Eneo's own flows server; an external server an admin named "flows" does not count. */
export function isFlowsToolCall(call: Pick<ToolCallRecord, "serverName" | "isInternal">): boolean {
  return call.serverName === FLOWS_SERVER_NAME && call.isInternal !== false;
}

/** The end of the answer always refreshes the flow, even after a read-only turn. */
export function shouldRefreshFlowAfterTool(
  call: ToolCallRecord,
  flow: Pick<FlowPublic, "id" | "draft_revision">
): boolean {
  if (!isFlowsToolCall(call) || call.toolName === "sketch_flow") return false;
  // Skip only a confirmed read of this exact draft. Writes, errors and
  // missing or different revisions still need an immediate refresh.
  const currentRead =
    call.isInternal === true &&
    call.state === "output-available" &&
    call.resultStatus === "succeeded" &&
    call.toolName.startsWith("read_") &&
    call.structuredContent?.flow_id === flow.id &&
    call.structuredContent.draft_revision === flow.draft_revision;
  return !currentRead;
}
