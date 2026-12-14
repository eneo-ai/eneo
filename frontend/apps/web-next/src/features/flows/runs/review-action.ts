import { EneoApiError } from "@/lib/api/errors";
import { sameJson } from "../editor/step-types";
import {
  type EditedValue,
  type ReviewDraft,
  reviewDraftOf,
  draftChanged,
  editedValueOf,
  reviewExpired,
  reviewOptions
} from "./review-draft";
import { approveOnly } from "./review-extras-api";
import {
  approveAndContinue,
  editReview,
  rejectReview,
  resumeReview,
  type ReviewCheckpoint
} from "./runs-api";

export type WorkingReview = {
  base: ReviewCheckpoint;
  draft: ReviewDraft;
  reason: string;
  conflict: ReviewCheckpoint | null;
};

export function workingReview(base: ReviewCheckpoint, reason = ""): WorkingReview {
  return { base, draft: reviewDraftOf(base), reason, conflict: null };
}

function containsValue(checkpoint: ReviewCheckpoint, value: EditedValue): boolean {
  const payload = checkpoint.current_payload_json;
  return sameJson(checkpoint.output_type === "text" ? payload?.text : payload?.structured, value);
}

/** Keep an edit bound to the version the reviewer saw. A refresh can race a
 * successful save, a lost response, or a decision taken from another tab. */
export function reconcileReview(
  current: WorkingReview | null,
  incoming: ReviewCheckpoint | null | undefined,
  mayReview: boolean,
  now: number
): { working: WorkingReview | null; recover?: WorkingReview } {
  // A new progress key can still resolve to the very same checkpoint.
  if (incoming === undefined) return { working: mayReview ? current : null };
  if (!current) return { working: incoming && workingReview(incoming) };
  const { base, draft, reason, conflict } = current;
  const known = conflict ?? base;
  const same = incoming?.id === known.id;
  const latest = same && incoming.revision <= known.revision ? known : incoming;
  const open = latest && reviewOptions(latest, mayReview, now).canDecide;
  if (latest === known && open) return { working: current };

  const changed = draftChanged(draft, base);
  if (!changed && !reason && latest === base && !conflict) return { working: current };
  if (!mayReview) return { working: latest && workingReview(latest) };

  const edited = changed && editedValueOf(draft);
  const saved = same && latest && edited && edited.ok && containsValue(latest, edited.value);
  if (same && latest && open) {
    // Background refresh must not replace the material under an approval button.
    if (!saved && (changed || !sameJson(latest.current_payload_json, base.current_payload_json))) {
      return { working: { ...current, conflict: latest } };
    }
    return { working: workingReview(latest, reason) };
  }
  return {
    working: latest && workingReview(latest),
    recover: (changed && !saved) || reason.trim() ? current : undefined
  };
}

export type ReviewAction =
  | { kind: "save"; value: EditedValue }
  | { kind: "approve"; value: EditedValue | null }
  | { kind: "approveOnly" }
  | { kind: "reject"; reason: string }
  | { kind: "resume" };

export const reviewNotice = {
  save: "flow_runs_review_saved",
  approve: "flow_runs_review_approved",
  approveOnly: "flow_run_extras_review_approved_only",
  reject: "flow_runs_review_rejected",
  resume: "flow_runs_review_resumed"
} as const;

/** The correction committed but the reply to its approval is missing. */
export class UnconfirmedApproval extends Error {
  readonly revision: number;

  constructor(revision: number, cause: unknown) {
    super("Approval response unavailable", { cause });
    this.revision = revision;
  }
}

/** A refresh can display the committed edit before the edit request returns. */
function stillReviewingEdit(
  displayed: WorkingReview,
  reviewable: WorkingReview | null,
  saved: ReviewCheckpoint
): boolean {
  if (!reviewable) return false;
  if (reviewable === displayed) return true;
  const { base, draft, reason } = reviewable;
  return (
    base.id === saved.id &&
    base.revision === saved.revision &&
    base.state === saved.state &&
    base.output_type === saved.output_type &&
    sameJson(base.current_payload_json, saved.current_payload_json) &&
    reason === displayed.reason &&
    !draftChanged(draft, base) &&
    !reviewExpired(base, Date.now())
  );
}

/** A decision is bound to the displayed revision, including across a transcript flush.
 * A combined action can only approve the direct response to its own edit. */
export async function submitReview(
  displayed: WorkingReview,
  action: ReviewAction,
  saved: (checkpoint: ReviewCheckpoint) => void,
  reviewable: () => WorkingReview | null
): Promise<ReviewCheckpoint | "expired" | null> {
  const checkpoint = displayed.base;
  // A background tab can resume after the deadline before its timer fires.
  if (action.kind !== "resume" && reviewExpired(checkpoint, Date.now())) return "expired";
  switch (action.kind) {
    case "resume":
      return (
        await resumeReview(checkpoint, `review-resume:${checkpoint.id}:${checkpoint.revision}`)
      ).checkpoint;
    case "reject":
      return rejectReview(checkpoint, action.reason);
    case "approveOnly":
      return approveOnly(checkpoint);
    case "save":
      return editReview(checkpoint, action.value);
    case "approve": {
      const current =
        action.value === null ? checkpoint : await editReview(checkpoint, action.value);
      if (action.value !== null) {
        const matches =
          current.id === checkpoint.id &&
          current.revision === checkpoint.revision + 1 &&
          current.state === "edited" &&
          containsValue(current, action.value);
        const proceed = matches && stillReviewingEdit(displayed, reviewable(), current);
        if (current.id === checkpoint.id) saved(current);
        if (matches && reviewExpired(current, Date.now())) return "expired";
        if (!proceed) return null;
      }
      try {
        return (
          await approveAndContinue(current, `review-approve:${current.id}:${current.revision}`)
        ).checkpoint;
      } catch (error) {
        if (action.value !== null && (!(error instanceof EneoApiError) || error.status >= 500)) {
          throw new UnconfirmedApproval(current.revision, error);
        }
        throw error;
      }
    }
  }
}
