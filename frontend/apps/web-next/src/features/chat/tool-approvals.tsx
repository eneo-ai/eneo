import { useAnnounce } from "@astryxdesign/core/hooks";
import { BottomSheet } from "@astryxdesign/core/BottomSheet";
import { Button } from "@astryxdesign/core/Button";
import { Collapsible } from "@/components/astryx/collapsible";
import { IconButton } from "@astryxdesign/core/IconButton";
import { MetadataList, MetadataListItem } from "@astryxdesign/core/MetadataList";
import { useMutation } from "@tanstack/react-query";
import { ChevronRight, ShieldAlert, X } from "lucide-react";
import { useTranslations } from "use-intl";
import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useId,
  useMemo,
  useRef,
  useState
} from "react";
import { browserApi } from "@/lib/api/browser";
import { unwrap } from "@/lib/api/errors";
import { toastApiError } from "@/lib/api/toast";
import type { EneoUIMessage, ToolApprovalData, ToolCallInfo } from "@/lib/chat/types";
import {
  approvalLabel,
  humanizeToolName,
  isFlowRun,
  isFlowPublication,
  publicationRevision,
  readableArguments
} from "./tool-presentation";

/** Both root and delegated tools use the same approval endpoint and decision UI. */
export function approvalForPart(
  part: EneoUIMessage["parts"][number]
): ToolApprovalData | undefined {
  if (part.type === "data-tool-approval") return part.data;
  if (part.type !== "data-consultation") return;
  const { status, approval_id, awaiting_tool_call_ids, tool_calls } = part.data;
  if (status !== "awaiting_approval" || !approval_id) return;
  const awaiting = new Set(awaiting_tool_call_ids);
  const tools = (tool_calls ?? []).filter(
    (step) =>
      step.tool_call_id &&
      awaiting.has(step.tool_call_id) &&
      !step.is_internal &&
      step.approved == null &&
      (step.result_status == null ||
        step.result_status === "pending" ||
        step.result_status === "awaiting_approval")
  );
  if (tools.length)
    return {
      approval_id,
      status: "pending",
      tools: tools.map(({ tool_call_id, server_name, tool_name, title, arguments: args }) => ({
        tool_call_id,
        server_name,
        tool_name,
        title,
        arguments: args
      }))
    };
}

export type ToolDecision = "approved" | "denied";
type Translate = ReturnType<typeof useTranslations>;
type DecisionItem = { tool_call_id: string; approved: boolean };

/** A decision's key: a provider may reuse a call id in a later turn, an approval id is new each time. */
const decisionKey = (approvalId: string, toolCallId: string) => `${approvalId}:${toolCallId}`;

type ApprovalHold = { message: string; action?: { label: string; onClick: () => void } };
export type PublicationCheck = (revision: number) => ApprovalHold | undefined;

export type ToolApprovals = {
  publication?: { id: string; check: PublicationCheck };
  /** Decisions sent from here, by approval and call: they win while the stream catches up. */
  decisions: Record<string, ToolDecision>;
  /** The control whose decision is being sent; it stays busy and enabled. */
  running: string | null;
  /** Sends decisions for one approval; ignored while another is being sent. */
  decide: (approvalId: string, control: string, items: DecisionItem[]) => void;
  /** The approval the phone's decision bar is asking about: its card only records. */
  barApprovalId?: string | null;
  /** Readable references alongside the full arguments supplied by the assistant. */
  approvalDetails?: (tool: ToolCallInfo) => React.ReactNode;
};

/**
 * The decisions on tool calls: one owner for a chat view, so the card in the
 * transcript and the phone's decision bar (decision 26) read and make the same
 * ones. The backend takes a partial set and tracks the rest; the open stream
 * continues as decisions arrive.
 */
export function useToolApprovalState(): ToolApprovals {
  const t = useTranslations();
  const [decisions, setDecisions] = useState<Record<string, ToolDecision>>({});
  const [running, setRunning] = useState<string | null>(null);
  const submit = useMutation({
    mutationFn: ({ approvalId, items }: { approvalId: string; items: DecisionItem[] }) =>
      unwrap(
        browserApi.POST("/api/v1/conversations/approve-tools/", {
          params: { query: { approval_id: approvalId } },
          body: items
        })
      ),
    onSuccess: (_, { approvalId, items }) =>
      setDecisions((previous) => {
        const next = { ...previous };
        for (const item of items) {
          next[decisionKey(approvalId, item.tool_call_id)] = item.approved ? "approved" : "denied";
        }
        return next;
      }),
    onError: (error) => toastApiError(error, t),
    onSettled: () => setRunning(null)
  });
  const busy = running !== null || submit.isPending;
  const { mutate } = submit;
  return useMemo(
    () => ({
      decisions,
      running,
      decide: (approvalId, control, items) => {
        if (busy) return;
        setRunning(control);
        mutate({ approvalId, items });
      }
    }),
    [decisions, running, busy, mutate]
  );
}

/** The chat view's decisions; see `useToolApprovalState`. */
export const ToolApprovalsContext = createContext<ToolApprovals | null>(null);

/** The decisions of the chat view around, or the card's own outside one (a saved conversation elsewhere). */
export function useToolApprovals(): ToolApprovals {
  const own = useToolApprovalState();
  return useContext(ToolApprovalsContext) ?? own;
}

/**
 * How a tool's call stands: decided here (wins while its request is in
 * flight), decided in the stream (another tab), or still open.
 */
export function toolDecision(
  tool: ToolCallInfo,
  data: ToolApprovalData,
  decisions: Record<string, ToolDecision>
): ToolDecision | undefined {
  const local = tool.tool_call_id
    ? decisions[decisionKey(data.approval_id, tool.tool_call_id)]
    : undefined;
  if (local) return local;
  if (data.status === "pending" || data.status === "timeout_denied") return undefined;
  return tool.approved ? "approved" : "denied";
}

/** The calls of an approval still waiting for a decision. */
export function pendingTools(
  data: ToolApprovalData,
  decisions: Record<string, ToolDecision>
): ToolCallInfo[] {
  if (data.status === "timeout_denied") return [];
  return data.tools.filter((tool) => tool.tool_call_id && !toolDecision(tool, data, decisions));
}

/**
 * What a tool is called for people: what one of Eneo's own calls will do,
 * else its title, else its server and id.
 */
export function toolLabel(tool: ToolCallInfo, t: Translate): string {
  return approvalLabel(tool, t) ?? (tool.title?.trim() || `${tool.server_name}/${tool.tool_name}`);
}

/**
 * Whether a call is named by what it will do ("Publicera flödet"). Such a
 * name reads as itself, so the sentences around it take their action form
 * ("Godkänn: Publicera flödet"). Technical identifiers stay collapsed.
 */
export function namesAction(tool: ToolCallInfo, t: Translate): boolean {
  return approvalLabel(tool, t) !== null;
}

function approvalSummary(tool: ToolCallInfo, t: Translate) {
  const args = tool.arguments;
  if (!args) return null;
  const revision = publicationRevision(tool);
  if (revision !== null) return t("flows_publish_revision", { revision });
  if (isFlowRun(tool) && typeof args.expected_flow_version === "number") {
    return t("flows_chat_review_run_input", { version: args.expected_flow_version });
  }
  return namesAction(tool, t) ? null : readableArguments(args);
}

function runArgumentOrder(key: string) {
  if (key === "inputs") return 0;
  if (key === "step_inputs") return 1;
  if (key === "expected_flow_version") return 2;
  return 3;
}

function argumentValue(value: unknown, plainTextInput: boolean) {
  if (
    plainTextInput &&
    value &&
    typeof value === "object" &&
    "text" in value &&
    typeof value.text === "string" &&
    value.text.trim() &&
    Object.keys(value).length === 1
  ) {
    return <span className="wrap-anywhere whitespace-pre-wrap">{value.text}</span>;
  }
  return (
    <span className="font-mono text-[13px] wrap-anywhere whitespace-pre-wrap">
      {typeof value === "string" ? value : JSON.stringify(value, null, 2)}
    </span>
  );
}

/** Present the inputs first, keeping every argument in the disclosure. */
export function ToolArguments({ tool, review = false }: { tool: ToolCallInfo; review?: boolean }) {
  const t = useTranslations();
  const approvals = useContext(ToolApprovalsContext);
  const args = tool.arguments ?? {};
  const entries = Object.entries(args);
  if (entries.length === 0) return null;
  const summary = approvalSummary(tool, t);
  if (summary && isFlowPublication(tool) && entries.length === 1)
    return <p className="text-ax-text-secondary m-0 text-sm">{summary}</p>;
  const run = isFlowRun(tool);
  if (run) entries.sort(([a], [b]) => runArgumentOrder(a) - runArgumentOrder(b));
  function argumentLabel(key: string) {
    if (isFlowPublication(tool) && key === "expected_revision")
      return t("flows_publish_revision_label");
    if (run) {
      if (key === "inputs") return t("flows_chat_run_inputs");
      if (key === "step_inputs") return t("flows_chat_run_step_inputs");
      if (key === "expected_flow_version") return t("flow_runs_column_version");
      if (key === "idempotency_key") return t("flows_chat_run_request_id");
    }
    return humanizeToolName(key);
  }
  return (
    <div className="flex min-w-0 flex-col gap-1">
      {summary && (
        // Three lines at most: every argument, in full, is behind "Visa alla argument".
        <p className="text-ax-text-secondary line-clamp-3 text-[13px] wrap-anywhere">{summary}</p>
      )}
      <Collapsible
        defaultIsOpen={review && run}
        trigger={
          <span className="flex min-h-6 items-center text-[13px] font-medium pointer-coarse:min-h-11">
            {t(run ? "flows_chat_run_details" : "chat_tool_all_arguments")}
          </span>
        }
      >
        {approvals?.approvalDetails?.(tool)}
        <MetadataList label={{ position: "top" }}>
          {entries.map(([key, value]) => (
            <MetadataListItem key={key} label={argumentLabel(key)}>
              {argumentValue(value, run && key === "inputs")}
            </MetadataListItem>
          ))}
        </MetadataList>
      </Collapsible>
    </div>
  );
}

/** A positive publication decision can outlive the other calls in a batch. Keep it
 * until last and require a live workspace even for a card restored from history. */
function publicationHold(
  data: ToolApprovalData,
  state: ToolApprovals,
  t: Translate
): ApprovalHold | undefined {
  const pending = pendingTools(data, state.decisions);
  const tool = pending.find(isFlowPublication);
  if (!tool) return;
  if (pending.length > 1) {
    return {
      message: t(
        pending.filter(isFlowPublication).length > 1
          ? "flows_publish_conflict"
          : "flows_publish_remaining"
      )
    };
  }
  const revision = publicationRevision(tool);
  if (revision === null || state.publication?.id !== data.approval_id) {
    return { message: t("flows_publish_unavailable") };
  }
  return state.publication.check(revision);
}

/** Shared by the transcript, the phone bar and its review sheet. */
export function DecisionPair({
  data,
  tools,
  control,
  state,
  compact = false,
  closeReview
}: {
  data: ToolApprovalData;
  tools: ToolCallInfo[];
  control: string;
  state: ToolApprovals;
  compact?: boolean;
  closeReview?: () => void;
}) {
  const t = useTranslations();
  const announce = useAnnounce();
  const reason = useRef<HTMLParagraphElement>(null);
  // A concurrent save can remove the focused action while the request is still open.
  const publicationAction = useCallback((button: HTMLButtonElement | null) => {
    if (!button) return;
    return () => {
      if (document.activeElement === button) reason.current?.focus();
    };
  }, []);
  const one = tools[0];
  if (!one) return null;
  const many = tools.length > 1;
  const publication = tools.some(isFlowPublication);
  const block = !many && publication ? publicationHold(data, state, t) : undefined;
  const send = (approved: boolean) => {
    if (approved && publication) {
      // The form or query cache may have changed since the buttons rendered.
      const current = publicationHold(data, state, t);
      if (current) {
        announce(current.message);
        return;
      }
      if (many) return;
    }
    state.decide(
      data.approval_id,
      `${control}:${approved ? "accept" : "deny"}`,
      tools.map((tool) => ({ tool_call_id: tool.tool_call_id ?? "", approved }))
    );
  };
  const action = namesAction(one, t);
  const name = toolLabel(one, t);
  const accept = many
    ? t("tool_accept_all", { count: tools.length })
    : publication
      ? name
      : t(action ? "chat_tool_accept_action" : "chat_tool_accept_named", { tool: name });
  const deny = many
    ? t("tool_deny_all")
    : t(action ? "chat_tool_deny_action" : "chat_tool_deny_named", { tool: name });
  const button = {
    size: compact ? ("sm" as const) : ("md" as const),
    width: compact ? undefined : ("100%" as const)
  };
  const next = block?.action;
  return (
    <div className="flex min-w-0 flex-col">
      {!many && publication && (
        <p
          ref={reason}
          role="status"
          tabIndex={-1}
          className="text-ax-text focus-visible:outline-ring m-0 mb-2 text-sm wrap-anywhere empty:mb-0 focus-visible:outline-2 focus-visible:outline-offset-2"
        >
          {block?.message}
        </p>
      )}
      <div
        className={
          compact
            ? "flex flex-wrap justify-end gap-2"
            : many
              ? "grid grid-cols-[repeat(auto-fit,minmax(min(100%,9.5rem),1fr))] gap-2"
              : "grid grid-cols-[repeat(auto-fit,minmax(min(100%,7.25rem),1fr))] gap-2"
        }
      >
        <Button
          {...button}
          variant="secondary"
          label={deny}
          isLoading={state.running === `${control}:deny`}
          isInterruptible
          onClick={() => send(false)}
        >
          {many ? deny : t("tool_deny")}
        </Button>
        {next ? (
          <Button
            {...button}
            variant="primary"
            label={next.label}
            onClick={() => {
              closeReview?.();
              next.onClick();
            }}
          />
        ) : !block && !(many && publication) ? (
          <Button
            {...button}
            ref={publication ? publicationAction : undefined}
            variant="primary"
            label={accept}
            isLoading={state.running === `${control}:accept`}
            isInterruptible
            onClick={() => send(true)}
          >
            {many ? accept : publication ? t("publish") : t("tool_accept")}
          </Button>
        ) : null}
      </div>
    </div>
  );
}

/**
 * Decision 26: on a phone, while calls wait, the composer's place holds the
 * decision, in thumb reach however far the conversation scrolls: who wants to
 * use what, the arguments in up to two lines, "Granska" for all of them, and
 * the pair. It takes the focus when it takes the composer's place; the
 * waiting is announced by the view (useAnnounce). Toasts rise above it while
 * it has the focus (toast-lift.ts).
 */
export function ToolDecisionBar({
  data,
  assistantName
}: {
  data: ToolApprovalData;
  assistantName: string;
}) {
  const t = useTranslations();
  const headingId = useId();
  const sheetHeadingId = useId();
  const state = useToolApprovals();
  const pending = pendingTools(data, state.decisions);
  const [reviewing, setReviewing] = useState(false);
  const ref = useRef<HTMLElement>(null);
  // Safari does not focus a tapped button: closing the sheet comes back here.
  const reviewButton = useRef<HTMLButtonElement>(null);
  useEffect(() => {
    // The composer it replaces had the focus, or nothing has: take it.
    if (document.activeElement === document.body) ref.current?.focus();
  }, []);

  const one = pending[0];
  if (!one) return null;
  const many = pending.length > 1;
  const publishing = pending.some(isFlowPublication);
  const reviewFirst = many && (publishing || pending.some(isFlowRun));
  const showReview = !publishing || many || Object.keys(one.arguments ?? {}).length > 1;
  const action = !many && namesAction(one, t);
  const summary = !many ? approvalSummary(one, t) : publishing ? t("flows_publish_review") : null;
  const subject = many ? t("chat_tool_count", { count: pending.length }) : toolLabel(one, t);
  return (
    <>
      <section
        ref={ref}
        tabIndex={-1}
        aria-labelledby={headingId}
        data-clear-of-toasts=""
        className="bg-ax-surface border-ax-border-strong rounded-ax-page focus-visible:outline-ring flex flex-col gap-3 border p-3 focus-visible:outline-2 focus-visible:outline-offset-2"
      >
        <div className="flex items-start gap-2.5 px-1">
          <ShieldAlert aria-hidden="true" className="text-ax-warning mt-0.5 size-4 shrink-0" />
          <div className="flex min-w-0 flex-1 flex-col gap-0.5">
            <h2 id={headingId} className="text-[15px] leading-5 font-semibold text-pretty">
              {!many && publishing
                ? t("flows_publish_draft")
                : many
                  ? t("chat_tool_wants_many", { assistant: assistantName, count: pending.length })
                  : t(action ? "chat_tool_wants_action" : "chat_tool_wants", {
                      assistant: assistantName,
                      tool: subject
                    })}
            </h2>
            {summary && (
              // Two lines at most, so the pair stays in reach; Granska has it all.
              <p className="text-ax-text-secondary line-clamp-2 text-[13px] wrap-anywhere">
                {summary}
              </p>
            )}
            {showReview && (
              <div className={reviewFirst ? "mt-2" : "-ms-3"}>
                <Button
                  ref={reviewButton}
                  variant={reviewFirst ? "primary" : "ghost"}
                  width={reviewFirst ? "100%" : undefined}
                  label={t(action ? "chat_tool_review_action" : "chat_tool_review_named", {
                    tool: subject
                  })}
                  aria-haspopup="dialog"
                  endContent={<ChevronRight aria-hidden="true" className="size-4" />}
                  onClick={() => setReviewing(true)}
                >
                  {t("chat_tool_review")}
                </Button>
              </div>
            )}
          </div>
        </div>
        {!reviewFirst && <DecisionPair state={state} data={data} tools={pending} control="bar" />}
      </section>
      {/* A modal of its own, beside the bar rather than inside its region. */}
      <BottomSheet
        isOpen={reviewing}
        onOpenChange={setReviewing}
        label={subject}
        height="hug"
        finalFocusRef={showReview ? reviewButton : ref}
        padding={0}
      >
        {/* pt clears the sheet's grab handle. */}
        <div className="flex flex-col gap-3 px-4 pt-5 pb-4">
          <div className="flex items-center justify-between gap-2">
            <h2
              id={sheetHeadingId}
              className="min-w-0 text-[17px] leading-snug font-semibold wrap-anywhere"
            >
              {subject}
            </h2>
            <IconButton
              label={t("close")}
              icon={<X className="size-5" />}
              variant="ghost"
              onClick={() => setReviewing(false)}
            />
          </div>
          {pending.map((tool) => (
            <section key={tool.tool_call_id} className="flex flex-col gap-2">
              {many && <h3 className="text-[15px] font-semibold">{toolLabel(tool, t)}</h3>}
              {tool.title?.trim() && !namesAction(tool, t) && (
                <span className="text-ax-text-secondary font-mono text-[13px] wrap-anywhere">
                  {tool.server_name}/{tool.tool_name}
                </span>
              )}
              <ToolArguments tool={tool} review={!many} />
              {many && publishing && (
                <DecisionPair
                  state={state}
                  data={data}
                  tools={[tool]}
                  control={`sheet:${tool.tool_call_id}`}
                />
              )}
            </section>
          ))}
          <DecisionPair
            state={state}
            data={data}
            tools={pending}
            control="sheet"
            closeReview={() => setReviewing(false)}
          />
        </div>
      </BottomSheet>
    </>
  );
}
