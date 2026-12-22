import { Banner } from "@astryxdesign/core/Banner";
import { Button } from "@astryxdesign/core/Button";
import { CheckboxInput } from "@astryxdesign/core/CheckboxInput";
import { Divider } from "@astryxdesign/core/Divider";
import { useAnnounce } from "@astryxdesign/core/hooks";
import { Heading } from "@astryxdesign/core/Heading";
import { Text } from "@astryxdesign/core/Text";
import { TextArea } from "@astryxdesign/core/TextArea";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Volume2 } from "lucide-react";
import { useTranslations } from "use-intl";
import { useEffect, useId, useLayoutEffect, useMemo, useRef, useState } from "react";
import { flushSync } from "react-dom";
import { TextInput } from "@/components/astryx/text-input";
import { ClientTime } from "@/components/composites/client-time";
import { DockedActions } from "@/components/shell/docked-actions";
import { EneoApiError, isFinalError } from "@/lib/api/errors";
import { isFocusLost } from "@/lib/focus-rescue";
import { useCopy } from "@/lib/hooks/use-copy";
import { usePhoneScreen } from "@/lib/hooks/use-media-match";
import { useFocusHandoff } from "../use-focus-handoff";
import { CitationSummary } from "./run-citations";
import { focusFirstControl } from "./run-form-fields";
import { copyText } from "./run-copy";
import { JsonValue } from "./run-json";
import { ReviewTranscript } from "./run-transcript";
import type { TranscriptTarget } from "./transcript";
import type { SpeakerListen } from "./transcript-lines";
import type { TranscriptDraftHandle } from "./transcript-review-draft";
import { speakerText } from "./transcript-speakers";
import { isStaleRefusal, refusalText } from "./run-messages";
import {
  changedFields,
  draftChanged,
  editedValueOf,
  REJECT_REASON_MAX_LENGTH,
  rejectReasonProblem,
  reviewOptions,
  type DraftField,
  type DraftSpeaker,
  type EditedValue,
  type ReviewDraft
} from "./review-draft";
import {
  type ReviewAction,
  type WorkingReview,
  reconcileReview,
  reviewNotice,
  submitReview,
  UnconfirmedApproval,
  workingReview
} from "./review-action";
import { recordRunRefusal } from "./use-shown-read";
import { ReviewHistory } from "./review-history";
import { ReviewCopies, type ReviewCopy } from "./review-copies";
import {
  ChangedMarker,
  draftProblemText,
  StructuredReviewEditor
} from "./review-structured-editor";
import { isReviewObject, isReviewValue } from "./review-structured";
import { rememberReview, runKeys, type ReviewCheckpoint } from "./runs-api";

/** Keep incomplete JSON and even invalid numbers available to copy. */
function draftText(draft: ReviewDraft): string {
  if (draft.kind === "text" || draft.kind === "json") return draft.text;
  if (draft.kind === "structured") return draft.jsonText ?? copyText(draft.value);
  const edited = editedValueOf(draft);
  if (edited.ok) return copyText(edited.value);
  if (draft.kind === "fields") {
    return copyText(Object.fromEntries(draft.fields.map(({ name, value }) => [name, value])));
  }
  return "";
}

type Problem = { field: string | null; message: string };

/** The id of a structured field's wrapper, for moving focus to its problem. */
function fieldAnchor(baseId: string, name: string) {
  return `${baseId}-field-${name.replace(/[^A-Za-z0-9_-]/g, "_")}`;
}

/**
 * A flat JSON output field by field. A field that differs from `original`
 * (the step's own output, before any review changed it) is marked, with its
 * previous value behind a disclosure, and "Visa original" shows that output
 * read-only, as the contract form does. A problem at a field brings the
 * fields back.
 */
function FieldsEditor({
  baseId,
  fields,
  original,
  problem,
  onChange
}: {
  baseId: string;
  fields: DraftField[];
  original: unknown;
  problem: Problem | null;
  onChange: (fields: DraftField[]) => void;
}) {
  const t = useTranslations();
  const [showOriginal, setShowOriginal] = useState(false);
  const before = isReviewValue(original) && isReviewObject(original) ? original : null;
  const changed = before ? changedFields(fields, before) : null;
  const viewingOriginal = before !== null && showOriginal && !problem?.field;
  const set = (name: string, value: string) =>
    onChange(fields.map((field) => (field.name === name ? { ...field, value } : field)));
  return (
    <div className="flex flex-col gap-3">
      {before ? (
        <div>
          <Button
            label={
              viewingOriginal
                ? t("flow_run_review_back_to_edit")
                : t("flow_run_review_show_original")
            }
            size="sm"
            onClick={() => setShowOriginal(!viewingOriginal)}
          />
        </div>
      ) : null}
      {viewingOriginal ? (
        <>
          <p className="text-ax-text-secondary text-sm">{t("flow_run_review_original_help")}</p>
          <JsonValue value={before} />
        </>
      ) : (
        fields.map((field) => {
          const message = problem?.field === field.name ? problem.message : null;
          const status = message ? ({ type: "error", message } as const) : undefined;
          return (
            <div
              key={field.name}
              id={fieldAnchor(baseId, field.name)}
              className="flex flex-col gap-1"
            >
              {field.kind === "boolean" ? (
                <CheckboxInput
                  label={field.name}
                  value={field.value === "true"}
                  onChange={(on) => set(field.name, on ? "true" : "false")}
                />
              ) : field.kind === "string" && field.value.length > 80 ? (
                <TextArea
                  label={field.name}
                  value={field.value}
                  onChange={(value) => set(field.name, value)}
                  rows={4}
                  status={status}
                  width="100%"
                />
              ) : (
                <TextInput
                  label={field.name}
                  value={field.value}
                  onChange={(value) => set(field.name, value)}
                  description={
                    field.kind === "number" ? t("flow_runs_review_number_hint") : undefined
                  }
                  status={status}
                  width="100%"
                />
              )}
              {changed?.has(field.name) ? <ChangedMarker original={before?.[field.name]} /> : null}
            </div>
          );
        })
      )}
    </div>
  );
}

/**
 * A name per speaker, each beside a button that plays the speaker through the
 * transcript's player (`onListen`, absent without a transcript), with why the
 * step proposed the name under its label.
 */
function SpeakersEditor({
  baseId,
  speakers,
  onChange,
  onListen
}: {
  baseId: string;
  speakers: DraftSpeaker[];
  onChange: (speakers: DraftSpeaker[]) => void;
  onListen: ((label: string) => void) | null;
}) {
  const t = useTranslations();
  return (
    <div id={`${baseId}-editor`} className="flex max-w-prose flex-col gap-3">
      <p className="text-ax-text-secondary max-w-prose text-sm">
        {t("flow_runs_review_speakers_hint")}
      </p>
      {speakers.map((speaker) => {
        const evidence =
          typeof speaker.rest.evidence === "string" ? speaker.rest.evidence.trim() : "";
        return (
          <div key={speaker.label} className="flex items-end gap-2">
            <TextInput
              label={t("flow_runs_review_speaker_name", {
                label: speakerText(speaker.label, {}, t)
              })}
              description={
                evidence ? t("flow_runs_review_speaker_evidence", { evidence }) : undefined
              }
              value={speaker.name}
              onChange={(name) =>
                onChange(
                  speakers.map((item) => (item.label === speaker.label ? { ...item, name } : item))
                )
              }
              containerClassName="min-w-0 flex-1"
            />
            {onListen ? (
              <Button
                label={t("flow_transcript_sample_listen", {
                  name: speakerText(speaker.label, { [speaker.label]: speaker.name }, t)
                })}
                icon={<Volume2 aria-hidden="true" />}
                onClick={() => onListen(speaker.label)}
              >
                {t("flow_runs_review_speaker_listen")}
              </Button>
            ) : null}
          </div>
        );
      })}
    </div>
  );
}

/**
 * The row of decision buttons. A reviewer reads a long draft and the decision
 * must not wait at its end: on a phone it is docked at the bottom, under the
 * thumb; wider, it sticks to the bottom of the view while the review scrolls.
 */
function DecisionBar({ children }: { children: React.ReactNode }) {
  const t = useTranslations();
  const phone = usePhoneScreen();
  return phone ? (
    <DockedActions label={t("flow_runs_review_actions")}>{children}</DockedActions>
  ) : (
    <div
      role="group"
      aria-label={t("flow_runs_review_actions")}
      className="border-ax-border bg-ax-card sticky bottom-0 z-10 -mx-4 flex flex-wrap gap-2 border-t px-4 py-3"
    >
      {children}
    </div>
  );
}

/**
 * A run paused for review at one step: what the step produced, a deadline,
 * and the reviewer's choices. In edit mode the output can be corrected (a
 * text as text, a flat JSON object field by field, other JSON as JSON
 * text). A correction is saved separately before approval and continuation.
 * Rejecting needs a reason and cancels the run. After the
 * deadline nothing can be decided; an approval made in time can still be
 * resumed. Refusals show where they belong, and a checkpoint someone else
 * changed is read again.
 */
type ReviewProps = {
  mayReview: boolean;
  transcript?: TranscriptTarget | null;
  now: number;
  onExpired: () => void;
  onStale: (message: string) => void;
};

type PanelState = {
  working: WorkingReview | null;
  copies: readonly ReviewCopy[];
  refusedId?: string;
};

export function ReviewPanel({
  checkpoint,
  headingRef,
  ...props
}: ReviewProps & {
  checkpoint: ReviewCheckpoint | null | undefined;
  headingRef?: React.RefObject<HTMLHeadingElement | null>;
}) {
  const t = useTranslations();
  const [state, setState] = useState<PanelState>({ working: null, copies: [] });
  const { working, copies, refusedId } = state;
  const titleRef = useRef<HTMLHeadingElement>(null);
  const handoff = useFocusHandoff(
    checkpoint?.id ?? "",
    () => titleRef.current ?? headingRef?.current
  );
  const refused = refusedId !== undefined && refusedId === checkpoint?.id;
  const mayReview = props.mayReview && !refused;

  function remember(previous: readonly ReviewCopy[], review: WorkingReview): readonly ReviewCopy[] {
    const text = draftChanged(review.draft, review.base) ? draftText(review.draft) : "";
    const reason = review.reason.trim() ? review.reason : "";
    if (!text && !reason) return previous;
    const same = previous.filter((copy) => copy.id === review.base.id);
    const entry: ReviewCopy = {
      id: review.base.id,
      version: same.length + 1,
      order: review.base.step_order,
      attempt: review.base.attempt_no,
      label: review.base.step_label?.trim(),
      text:
        text && reason
          ? text + "\n\n" + t("flow_runs_review_reject_reason") + "\n" + reason
          : text || reason
    };
    return same.some((copy) => copy.text === entry.text) ? previous : [...previous, entry];
  }

  const { working: next, recover } = reconcileReview(working, checkpoint, mayReview, props.now);
  const moved = refusedId && checkpoint !== undefined && !refused;
  if (next !== working || moved || (copies.length && !props.mayReview)) {
    const retained = moved ? copies.filter((copy) => copy.id !== refusedId) : copies;
    setState({
      working: next,
      copies: !props.mayReview ? [] : recover ? remember(retained, recover) : retained,
      refusedId: moved ? undefined : refusedId
    });
  }

  function setWorking(update: React.SetStateAction<WorkingReview>) {
    setState((prior) => {
      const current = prior.working;
      if (!current || current.base.id !== working?.base.id) return prior;
      return { ...prior, working: typeof update === "function" ? update(current) : update };
    });
  }

  function onRefused() {
    // By the time the write fails its editor may already be a local copy.
    // A read of the next checkpoint cannot confirm access to that copy.
    const id = working?.base.id;
    setState((prior) => {
      if (prior.working && prior.working.base.id === id) {
        return { working: null, refusedId: id, copies: remember(prior.copies, prior.working) };
      }
      return { ...prior, copies: prior.copies.filter((copy) => copy.id !== id) };
    });
  }

  const visible = refusedId && !refused ? copies.filter((copy) => copy.id !== refusedId) : copies;
  return (
    <>
      <ReviewCopies copies={visible} headingRef={headingRef} />
      {working && checkpoint && (
        <ReviewEditor
          key={working.base.id}
          titleRef={titleRef}
          handoff={handoff}
          {...props}
          mayReview={mayReview}
          hasCopies={visible.length > 0}
          onRefused={onRefused}
          working={working}
          setWorking={setWorking}
        />
      )}
    </>
  );
}

function ReviewEditor({
  titleRef,
  handoff,
  hasCopies,
  working,
  setWorking,
  onRefused,
  mayReview,
  now,
  onExpired,
  onStale,
  transcript = null
}: ReviewProps & {
  titleRef: React.RefObject<HTMLHeadingElement | null>;
  handoff: ReturnType<typeof useFocusHandoff>;
  hasCopies: boolean;
  working: WorkingReview;
  setWorking: React.Dispatch<React.SetStateAction<WorkingReview>>;
  onRefused: () => void;
}) {
  const t = useTranslations();
  const announce = useAnnounce();
  const queryClient = useQueryClient();
  const baseId = useId();
  const headingId = `${baseId}-heading`;
  const summaryRef = useRef<HTMLDivElement>(null);
  const { copy } = useCopy();
  const { base: checkpoint, draft, conflict, reason } = working;
  function setDraft(next: ReviewDraft) {
    setWorking((current) => ({ ...current, draft: next }));
    setProblem(null);
    setUnconfirmedRevision(null);
  }
  const [unconfirmedRevision, setUnconfirmedRevision] = useState<number | null>(null);
  const [problem, setProblem] = useState<Problem | null>(null);
  const [rejecting, setRejecting] = useState(false);
  const rejectButton = useRef<HTMLButtonElement>(null);
  const [reasonProblem, setReasonProblem] = useState<string | null>(null);
  // The transcript holds approval while one of its edits is not saved.
  const [transcriptUnsaved, setTranscriptUnsaved] = useState(false);
  /** Why approval is held, said below the buttons; null while it is not. */
  const [approvalHeld, setApprovalHeld] = useState<string | null>(null);
  // The transcript's corrections are a draft that saves itself: approval sends it first.
  const transcriptDraft = useRef<TranscriptDraftHandle>(null);
  /** Plays a speaker through the transcript's player, from the speaker's name. */
  const listen = useRef<SpeakerListen>(null);
  // The names as typed show in the transcript at once (a name its corrections give wins).
  const typedNames = useMemo(
    () =>
      draft.kind === "speakers"
        ? Object.fromEntries(
            draft.speakers.flatMap((speaker): [string, string][] => {
              const name = speaker.name.trim();
              return name ? [[speaker.label, name]] : [];
            })
          )
        : undefined,
    [draft]
  );

  function holdApproval() {
    // To the draft's "save again", else to the edit not saved yet.
    const transcriptBox = document.getElementById(`${baseId}-transcript`);
    const retry = transcriptBox?.querySelector<HTMLElement>('[id^="transcript-draft-retry-"]');
    const message = retry
      ? t("flow_transcript_review_draft_unsaved")
      : t("flow_transcript_review_unsaved");
    flushSync(() => setApprovalHeld(message));
    announce(message);
    (retry ?? transcriptBox?.querySelector<HTMLElement>("textarea"))?.focus();
  }

  const latest = conflict ?? checkpoint;
  const options = reviewOptions(latest, mayReview, now);
  const changed = draftChanged(draft, checkpoint);
  const canDecide = options.canDecide && !conflict;
  const [seen, setSeen] = useState(checkpoint.revision);
  if (seen !== checkpoint.revision || (!options.canDecide && rejecting)) {
    setSeen(checkpoint.revision);
    setProblem(null);
    setRejecting(false);
    setReasonProblem(null);
  }
  // Only the revision and edits actually seen at the click may be approved.
  const reviewable = useRef<WorkingReview | null>(null);
  useLayoutEffect(() => {
    reviewable.current = canDecide && !transcriptUnsaved ? working : null;
    return () => {
      reviewable.current = null;
    };
  }, [canDecide, transcriptUnsaved, working]);
  const couldDecide = useRef(canDecide);
  useEffect(() => {
    if (couldDecide.current && !canDecide && isFocusLost()) summaryRef.current?.focus();
    couldDecide.current = canDecide;
  }, [canDecide]);
  const runKey = runKeys.run(checkpoint.flow_id, checkpoint.flow_run_id);
  const title = checkpoint.step_label?.trim()
    ? t("flow_runs_review_heading", { order: checkpoint.step_order, label: checkpoint.step_label })
    : t("flow_runs_review_heading_unnamed", { order: checkpoint.step_order });

  function showProblem(next: Problem) {
    flushSync(() => setProblem(next));
    if (draft.kind === "structured") {
      const editor = document.getElementById(`${baseId}-editor`);
      const invalid = editor?.querySelector<HTMLElement>('input[aria-invalid="true"]');
      const target =
        invalid && invalid.checkVisibility?.() !== false
          ? invalid
          : editor?.querySelector<HTMLElement>("p[tabindex]");
      if (target) {
        target.focus();
        return;
      }
    }
    if (next.field && focusFirstControl(fieldAnchor(baseId, next.field))) return;
    if (!next.field && draft.kind !== "file" && focusFirstControl(`${baseId}-editor`)) return;
    summaryRef.current?.focus();
  }

  function refused(error: unknown) {
    if (error instanceof EneoApiError && isFinalError(error)) {
      const reviews = runKeys.reviews(checkpoint.flow_id, checkpoint.flow_run_id);
      if (error.status === 401) {
        recordRunRefusal(queryClient, reviews, error);
      } else {
        // A denied write is not evidence of read access. Withdraw every
        // cached version and wait for a fresh read before offering a copy.
        onRefused();
      }
      void queryClient.resetQueries({ queryKey: reviews });
      void queryClient.invalidateQueries({
        queryKey: runKeys.progress(checkpoint.flow_id, checkpoint.flow_run_id)
      });
      return;
    }
    if (isStaleRefusal(error)) {
      // Read again; the panel then shows the checkpoint as it is now.
      onStale(refusalText(error, t));
      void queryClient.invalidateQueries({ queryKey: runKey });
      return;
    }
    // A contract violation names the output field it is about.
    const named = error instanceof EneoApiError ? error.context?.payload_field : undefined;
    const field = typeof named === "string" ? named : null;
    showProblem({
      field:
        draft.kind === "fields" && field && draft.fields.some((item) => item.name === field)
          ? field
          : null,
      message: refusalText(error, t)
    });
  }

  /**
   * The reviewer's correction as the edit endpoint takes it: null when there
   * is none, false when it cannot be sent (the problem is shown at its field).
   */
  function correction(): EditedValue | null | false {
    if (!changed) return null;
    const edited = editedValueOf(draft);
    if (edited.ok) return edited.value;
    showProblem({ field: edited.problem.field, message: draftProblemText(edited.problem, t) });
    return false;
  }

  function saved(previous: WorkingReview, next: ReviewCheckpoint) {
    rememberReview(queryClient, next);
    setWorking((current) => {
      if (current.base.revision > next.revision) return current;
      // Rejection submits the reason alone. A correction, or a later edit to
      // the reason, still needs to be recovered when this checkpoint closes.
      const rejected = next.state === "rejected";
      const keepReason =
        next.state === "edited" || (rejected && current.reason !== previous.reason);
      const updated = workingReview(next, keepReason ? current.reason : "");
      if (rejected || current.draft !== previous.draft) {
        updated.draft = current.draft;
      }
      if (current.conflict && current.conflict.revision > next.revision) {
        updated.conflict = current.conflict;
      }
      return updated;
    });
    setProblem(null);
    setUnconfirmedRevision(null);
  }

  const decision = useMutation({
    mutationFn: async ({
      action,
      displayed,
      transcript
    }: {
      action: ReviewAction;
      displayed: WorkingReview;
      transcript: TranscriptDraftHandle | null;
    }) => {
      // Recheck the transcript after both the flush and the checkpoint save.
      // A new correction can already be queued or even saved by then.
      const current = () => {
        if (transcriptDraft.current !== transcript || (transcript && !transcript.isSaved())) {
          return null;
        }
        return reviewable.current;
      };
      if (action.kind === "approve" || action.kind === "approveOnly") {
        if (reviewable.current !== displayed || transcriptDraft.current !== transcript) return null;
        if (transcript && !(await transcript.flush())) {
          holdApproval();
          return;
        }
        if (current() !== displayed) return null;
      }
      return submitReview(displayed, action, (next) => saved(displayed, next), current);
    },
    onSuccess: (next, { action, displayed }) => {
      if (next === undefined) return;
      if (next === "expired") {
        onExpired();
      } else if (next === null) {
        // The displayed revision changed while the decision was being prepared.
        onStale(t("flow_runs_review_check_again"));
      } else {
        saved(displayed, next);
        if (action.kind === "reject") {
          void queryClient.invalidateQueries({ queryKey: runKeys.list(checkpoint.flow_id) });
        }
        announce(t(reviewNotice[action.kind]));
      }
      void queryClient.invalidateQueries({ queryKey: runKey });
    },
    onError: (error) => {
      if (error instanceof UnconfirmedApproval) {
        setUnconfirmedRevision(error.revision);
        void queryClient.invalidateQueries({ queryKey: runKey });
        return;
      }
      const code = error instanceof EneoApiError ? error.reason : null;
      if (
        code === "flow_review_reject_reason_required" ||
        code === "flow_review_reject_reason_too_long"
      ) {
        flushSync(() => setReasonProblem(refusalText(error, t)));
        focusFirstControl(`${baseId}-reason`);
        return;
      }
      refused(error);
    }
  });

  const closed = checkpoint.state === "resumed" || checkpoint.state === "rejected";
  const pending = decision.isPending ? decision.variables.action.kind : null;
  function submit(action: ReviewAction) {
    if (pending) return;
    // The click sees the latest editor state, even before mutation options have refreshed.
    if ((action.kind === "approve" || action.kind === "approveOnly") && transcriptUnsaved) {
      holdApproval();
      return;
    }
    decision.mutate({ action, displayed: working, transcript: transcriptDraft.current });
  }
  const editorStatus =
    problem && !problem.field ? ({ type: "error", message: problem.message } as const) : undefined;

  return (
    <section
      {...handoff}
      aria-labelledby={headingId}
      // Whatever scrolls into view (a focused field, a played line) stops above the decision bar.
      className="border-ax-border bg-ax-card rounded-ax-element flex flex-col gap-4 border p-4 [&_*]:scroll-mb-24"
    >
      <div className="flex flex-col gap-1">
        <h2
          id={headingId}
          ref={titleRef}
          tabIndex={-1}
          className="text-ax-text focus-visible:outline-ring rounded-ax-inner text-lg font-semibold break-words focus-visible:outline-2 focus-visible:outline-offset-2"
        >
          {title}
        </h2>
        {checkpoint.expires_at && !closed && !options.canResume ? (
          <p className="text-ax-text-secondary text-sm">
            {options.expired
              ? t("flow_runs_review_deadline_passed")
              : t("flow_runs_review_deadline")}{" "}
            <ClientTime value={checkpoint.expires_at} format="date_time" />
          </p>
        ) : null}
      </div>

      <div
        ref={summaryRef}
        tabIndex={-1}
        className="focus-visible:outline-ring rounded-ax-inner focus-visible:outline-2 focus-visible:outline-offset-2"
      >
        {conflict ? (
          <Banner
            role="alert"
            status="warning"
            title={t("flow_runs_review_conflict_title")}
            description={t(
              changed ? "flow_runs_review_conflict_description" : "flow_runs_review_version_changed"
            )}
            collapsible={false}
          >
            <div className="flex flex-wrap gap-2">
              {changed && (
                <Button
                  label={t("flow_runs_review_copy_draft")}
                  onClick={() => void copy(draftText(draft))}
                />
              )}
              <Button
                label={t("flow_runs_review_load_saved")}
                onClick={() => {
                  flushSync(() => setWorking(workingReview(latest, reason)));
                  if (!focusFirstControl(`${baseId}-editor`)) summaryRef.current?.focus();
                }}
              />
            </div>
          </Banner>
        ) : closed ? (
          <Banner
            status="info"
            title={t(
              checkpoint.state === "resumed"
                ? "flow_runs_review_approved"
                : "flow_runs_review_rejected"
            )}
            collapsible={false}
          />
        ) : options.expired && !options.canResume ? (
          <Banner
            status="warning"
            title={t("flow_runs_review_expired_title")}
            description={t("flow_runs_review_expired")}
            collapsible={false}
          />
        ) : !mayReview ? (
          <Banner
            status="info"
            title={t("flow_runs_review_waiting_title")}
            description={t("flow_runs_review_not_allowed")}
            collapsible={false}
          />
        ) : null}
        {unconfirmedRevision === checkpoint.revision && canDecide ? (
          <Banner
            role="alert"
            status="warning"
            title={t("flow_runs_review_approval_unconfirmed")}
            collapsible={false}
          />
        ) : null}
        {problem && (draft.kind === "file" || !options.canEdit) ? (
          <Banner
            role="alert"
            status="error"
            title={t("flow_runs_review_not_done")}
            description={problem.message}
            collapsible={false}
          />
        ) : null}
      </div>

      <CitationSummary
        summary={checkpoint.citation_summary}
        heading={t("flow_run_extras_review_citations")}
      />

      {conflict ? (
        <p className="text-ax-text text-sm break-words whitespace-pre-wrap">{draftText(draft)}</p>
      ) : draft.kind === "file" ? (
        <p className="text-ax-text text-sm">{t("flow_runs_review_file")}</p>
      ) : !options.canEdit ? (
        draft.kind === "text" ? (
          <p className="text-ax-text text-sm break-words whitespace-pre-wrap">{draft.text}</p>
        ) : (
          <JsonValue value={checkpoint.current_payload_json?.structured ?? null} />
        )
      ) : draft.kind === "text" ? (
        <div id={`${baseId}-editor`}>
          <TextArea
            label={t("flow_runs_review_output")}
            description={t("flow_runs_review_output_hint")}
            value={draft.text}
            onChange={(text) => setDraft({ kind: "text", text })}
            rows={10}
            status={editorStatus}
            width="100%"
          />
        </div>
      ) : draft.kind === "speakers" ? (
        <SpeakersEditor
          baseId={baseId}
          speakers={draft.speakers}
          onChange={(speakers) => setDraft({ ...draft, speakers })}
          onListen={
            transcript && !transcript.filesRemovedAt ? (label) => listen.current?.play(label) : null
          }
        />
      ) : draft.kind === "fields" ? (
        <FieldsEditor
          baseId={baseId}
          fields={draft.fields}
          original={checkpoint.original_payload_json?.structured}
          problem={problem}
          onChange={(fields) => setDraft({ kind: "fields", fields })}
        />
      ) : draft.kind === "structured" ? (
        <StructuredReviewEditor
          id={`${baseId}-editor`}
          draft={draft}
          original={checkpoint.original_payload_json?.structured}
          problem={problem?.field === null ? problem.message : null}
          onChange={setDraft}
        />
      ) : (
        <div id={`${baseId}-editor`}>
          <TextArea
            label={t("flow_runs_review_output_json")}
            description={t("flow_runs_review_output_json_hint")}
            value={draft.text}
            onChange={(text) => setDraft({ kind: "json", text })}
            rows={12}
            status={editorStatus}
            width="100%"
          />
        </div>
      )}
      {options.canEdit &&
      problem?.field === null &&
      (draft.kind === "fields" || draft.kind === "speakers") ? (
        <p className="text-ax-error text-sm">{problem.message}</p>
      ) : null}

      {transcript ? (
        <div id={`${baseId}-transcript`} className="flex flex-col gap-2 [&>p]:max-w-prose">
          <Heading level={3}>{t("flow_transcript_review_heading")}</Heading>
          <Text type="supporting" as="p">
            {options.canDecide
              ? t("flow_transcript_review_hint")
              : t("flow_transcript_review_read")}
          </Text>
          <ReviewTranscript
            flowId={checkpoint.flow_id}
            runId={checkpoint.flow_run_id}
            target={transcript}
            mayEdit={options.canDecide}
            onUnsavedChange={setTranscriptUnsaved}
            draftRef={transcriptDraft}
            proposedNames={typedNames}
            listenRef={transcript.filesRemovedAt ? undefined : listen}
          />
        </div>
      ) : null}

      {canDecide && rejecting ? (
        <div id={`${baseId}-reason`} className="flex flex-col gap-2">
          <TextArea
            label={t("flow_runs_review_reject_reason")}
            description={t(
              changed ? "flow_runs_review_reject_unsaved" : "flow_runs_review_reject_reason_hint"
            )}
            value={reason}
            onChange={(next) => {
              setWorking((current) => ({ ...current, reason: next }));
              setReasonProblem(null);
            }}
            rows={3}
            maxLength={REJECT_REASON_MAX_LENGTH}
            status={reasonProblem ? { type: "error", message: reasonProblem } : undefined}
            isRequired
            width="100%"
          />
          <div className="flex flex-wrap gap-2">
            <Button
              label={t("flow_runs_review_reject_confirm")}
              variant="destructive"
              isLoading={pending === "reject"}
              isInterruptible
              onClick={() => {
                if (pending) return;
                const reasonRefusal = rejectReasonProblem(reason);
                if (reasonRefusal) {
                  flushSync(() =>
                    setReasonProblem(
                      reasonRefusal === "required"
                        ? t("flow_runs_review_reject_reason_required")
                        : t("flow_runs_review_reject_reason_too_long", {
                            max: REJECT_REASON_MAX_LENGTH
                          })
                    )
                  );
                  focusFirstControl(`${baseId}-reason`);
                  return;
                }
                submit({ kind: "reject", reason: reason.trim() });
              }}
            />
            <Button
              label={t("flow_runs_review_reject_back")}
              onClick={() => {
                if (pending) return;
                flushSync(() => {
                  setRejecting(false);
                  setReasonProblem(null);
                });
                // Back to the decision, on the button that led away from it.
                rejectButton.current?.focus();
              }}
            />
          </div>
        </div>
      ) : null}

      {canDecide && !rejecting && approvalHeld && transcriptUnsaved ? (
        <p className="text-ax-error m-0 text-sm">{approvalHeld}</p>
      ) : null}
      {canDecide && !rejecting ? (
        <DecisionBar>
          <Button
            label={
              hasCopies
                ? t(
                    changed
                      ? "flow_runs_review_save_approve_step"
                      : "flow_runs_review_approve_step",
                    { order: checkpoint.step_order }
                  )
                : t(changed ? "flow_runs_review_approve_changed" : "flow_runs_review_approve")
            }
            variant="primary"
            isLoading={pending === "approve"}
            isInterruptible
            onClick={() => {
              if (pending) return;
              const value = correction();
              if (value !== false) submit({ kind: "approve", value });
            }}
          />
          {changed ? null : (
            <Button
              label={t("flow_run_extras_review_approve_only")}
              isLoading={pending === "approveOnly"}
              isInterruptible
              onClick={() => submit({ kind: "approveOnly" })}
            />
          )}
          {changed ? (
            <Button
              label={t("flow_runs_review_save")}
              isLoading={pending === "save"}
              isInterruptible
              onClick={() => {
                if (pending) return;
                const value = correction();
                if (value !== false && value !== null) submit({ kind: "save", value });
              }}
            />
          ) : null}
          {/* Set apart from the approvals, so a slip of the thumb does not reject. */}
          <div className="ms-1 flex gap-3">
            <Divider orientation="vertical" />
            <Button
              ref={rejectButton}
              label={t("flow_runs_review_reject")}
              variant="destructive"
              width="100%"
              onClick={() => {
                if (pending) return;
                flushSync(() => setRejecting(true));
                focusFirstControl(`${baseId}-reason`);
              }}
            />
          </div>
        </DecisionBar>
      ) : null}
      {options.canResume ? (
        <div className="flex flex-col gap-2">
          <p className="text-ax-text text-sm">{t("flow_runs_review_approved_waiting")}</p>
          <div>
            <Button
              label={t("flow_runs_review_resume")}
              variant="primary"
              isLoading={pending === "resume"}
              isInterruptible
              onClick={() => submit({ kind: "resume" })}
            />
          </div>
        </div>
      ) : null}
      {checkpoint.revision > 1 ? <ReviewHistory checkpoint={checkpoint} /> : null}
    </section>
  );
}
