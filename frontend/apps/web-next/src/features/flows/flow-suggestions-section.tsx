import { Button } from "@astryxdesign/core/Button";
import { List } from "@astryxdesign/core/List";
import { Heading, Text } from "@astryxdesign/core/Text";
import { useQuery } from "@tanstack/react-query";
import {
  ChevronDown,
  ChevronRight,
  EyeOff,
  History,
  Lightbulb,
  ListChecks,
  Undo2
} from "lucide-react";
import { useTranslations } from "use-intl";
import { useCallback, useId, useState, type ReactNode } from "react";
import { ConfirmDialogControlled } from "@/components/composites/confirm-dialog";
import { useFocusRescue } from "@/lib/focus-rescue";
import { useFocusHandoff } from "./use-focus-handoff";
import { ReferenceText } from "./chat/reference-text";
import type { FlowPublic, FlowStep } from "./flows-api";
import { stepLabel } from "./flow-labels";
import {
  SuggestionRow,
  useSuggestionDismissal,
  useSuggestionFix,
  type SuggestionActions,
  type SuggestionDismissal,
  type SuggestionFix
} from "./flow-suggestion-item";
import {
  flowSuggestionsQueryOptions,
  inSuggestionOrder,
  isPatchable,
  measuredBasisText,
  suggestionsMatchDraft,
  suggestionsOnPage,
  suggestionText,
  type DismissedSuggestion,
  type FlowSuggestion,
  type FlowSuggestionRuns,
  type SuggestionText,
  type ShownSuggestion
} from "./flow-suggestions";

type ListActions = Pick<
  SuggestionActions,
  "onAskChat" | "onRemoveStep" | "fixBlockedBy" | "onDismiss" | "onRestore" | "dismissBusy"
> & {
  /** Fixes the suggestions by fingerprint (see `useSuggestionFix`). */
  onFix?: (fingerprints: string[]) => void;
  fixPending?: boolean;
};

/** The suggestions summary at the top of the step list, which "Före publicering" brings into view. */
export const SUGGESTIONS_SUMMARY_ID = "flow-suggestions-summary";

/**
 * Brings the suggestions summary into view and puts focus on it, for the
 * count in "Före publicering". False when it is not on the page.
 */
export function showSuggestionsSummary(): boolean {
  const summary = document.getElementById(SUGGESTIONS_SUMMARY_ID);
  if (!summary) return false;
  const reduced = window.matchMedia?.("(prefers-reduced-motion: reduce)").matches ?? false;
  summary.scrollIntoView({ block: "start", behavior: reduced ? "auto" : "smooth" });
  summary.focus({ preventScroll: true });
  return true;
}

/**
 * Which disclosures are open, by key (a step's list by `step:<id>`, a row
 * by its fingerprint). Held by the component that outlives the cards, so a
 * refetch or a fix that re-renders a card keeps what the person opened.
 */
export type OpenKeys = {
  isOpen: (key: string) => boolean;
  setOpen: (key: string, open: boolean) => void;
};

export function useOpenKeys(openByDefault = false): OpenKeys {
  const [chosen, setChosen] = useState<ReadonlyMap<string, boolean>>(new Map());
  const isOpen = useCallback(
    (key: string) => chosen.get(key) ?? openByDefault,
    [chosen, openByDefault]
  );
  const setOpen = useCallback(
    (key: string, open: boolean) => setChosen((current) => new Map(current).set(key, open)),
    []
  );
  return { isOpen, setOpen };
}

/**
 * Suggestions behind one quiet disclosure (the APG accordion pattern: a
 * heading holding the button): "3 förslag · 2 kan åtgärdas" with a
 * chevron, and open, a compact list with dividers, in the core's order
 * (`inSuggestionOrder`). Nothing is rendered while there are none.
 */
export function SuggestionSection({
  items,
  steps,
  headingLevel,
  openKey,
  open,
  rows,
  summary,
  note,
  icon,
  buttonId: givenButtonId,
  onAskChat,
  onFix,
  fixPending,
  fixBlockedBy,
  onRemoveStep,
  onDismiss,
  onRestore,
  dismissBusy
}: ListActions & {
  items: readonly { suggestion: FlowSuggestion; step: FlowStep | null }[];
  steps: readonly FlowStep[];
  headingLevel: 3 | 4;
  /** This section's key in `open`. */
  openKey: string;
  open: OpenKeys;
  /** The rows' own disclosures, by fingerprint. */
  rows: OpenKeys;
  /** What the button says instead of "3 förslag" (the run form's, the dismissed ones'). */
  summary?: string;
  /** Shown above the rows (why "Åtgärda direkt" waits). */
  note?: ReactNode;
  /** The button's icon instead of the light bulb. */
  icon?: ReactNode;
  /** The button's id, for a caller that puts focus on it. */
  buttonId?: string;
}) {
  const t = useTranslations();
  const ownButtonId = useId();
  const buttonId = givenButtonId ?? ownButtonId;
  const panelId = useId();
  const handoff = useFocusHandoff(!onFix, () => document.getElementById(buttonId));
  if (items.length === 0) return null;
  const isOpen = open.isOpen(openKey);
  const fixable = items.filter(({ suggestion }) => isPatchable(suggestion)).length;
  const count = summary ?? t("flow_suggestions_count", { count: items.length });
  const fixableText = fixable > 0 ? t("flow_suggestions_fixable", { count: fixable }) : null;

  return (
    <div className="flex flex-col gap-1">
      <Heading level={headingLevel} className="m-0 text-sm font-normal">
        <Button
          id={buttonId}
          label={
            fixableText
              ? t("flow_suggestions_count_fixable", { count, fixable: fixableText })
              : count
          }
          aria-expanded={isOpen}
          aria-controls={panelId}
          variant="ghost"
          size="sm"
          icon={icon ?? <Lightbulb aria-hidden="true" className="size-4" />}
          endContent={
            isOpen ? (
              <ChevronDown aria-hidden="true" className="size-4" />
            ) : (
              <ChevronRight aria-hidden="true" className="size-4" />
            )
          }
          onClick={() => open.setOpen(openKey, !isOpen)}
          className="-ml-2 h-auto min-h-7 pointer-coarse:min-h-11"
        >
          <span className="flex flex-wrap gap-x-2 text-start whitespace-normal">
            {count}
            {fixableText ? (
              <span className="text-ax-text-secondary font-normal">{fixableText}</span>
            ) : null}
          </span>
        </Button>
      </Heading>
      <div id={panelId} hidden={!isOpen} className="flex flex-col gap-1" {...handoff}>
        {note}
        <List hasDividers density="compact" edge="flush">
          {inSuggestionOrder(items).map(({ suggestion, step }) => (
            <SuggestionRow
              key={suggestion.fingerprint}
              suggestion={suggestion}
              step={step}
              steps={steps}
              isOpen={rows.isOpen(suggestion.fingerprint)}
              onOpenChange={(next) => rows.setOpen(suggestion.fingerprint, next)}
              onAskChat={onAskChat}
              onFix={onFix ? (item) => onFix([item.fingerprint]) : undefined}
              fixPending={fixPending}
              fixBlockedBy={fixBlockedBy}
              onRemoveStep={onRemoveStep}
              onDismiss={onDismiss}
              onRestore={onRestore}
              dismissBusy={dismissBusy}
            />
          ))}
        </List>
      </div>
    </div>
  );
}

/**
 * A step card's suggestions, below the card's facts and its divider,
 * collapsed until the person opens them.
 */
export function StepCardSuggestions({
  stepId,
  items,
  steps,
  open,
  rows,
  ...actions
}: ListActions & {
  stepId: string;
  items: readonly ShownSuggestion[];
  steps: readonly FlowStep[];
  open: OpenKeys;
  rows: OpenKeys;
}) {
  if (items.length === 0) return null;
  return (
    <div className="border-ax-border border-t pt-2">
      <SuggestionSection
        items={items}
        steps={steps}
        headingLevel={4}
        openKey={`step:${stepId}`}
        open={open}
        rows={rows}
        {...actions}
      />
    </div>
  );
}

/**
 * The top of the step list while the core has suggestions: how many there
 * are, the review button for those with a patch (after a confirmation that
 * lists them step by step), and the suggestions about the run form, which
 * no step card can hold. For an editor, "Visa ignorerade (2)" lists the
 * suggestions an editor of the flow dismissed, each with "Visa igen"; the
 * page holds that choice for the visit. Nothing is rendered while there are
 * none, dismissed or not. "Före publicering" brings it into view and puts
 * focus on it (`showSuggestionsSummary`).
 */
export function SuggestionsSummary({
  flowId,
  draftRevision,
  shown,
  formItems,
  dismissed = [],
  steps,
  fix,
  dismissal,
  onAskChat,
  rescueTarget
}: {
  flowId: string;
  draftRevision: number;
  /** The suggestions on the step cards. */
  shown: readonly ShownSuggestion[];
  /** The suggestions about the run form (an unused field). */
  formItems: readonly FlowSuggestion[];
  /** The suggestions an editor of the flow dismissed. */
  dismissed?: readonly DismissedSuggestion[];
  steps: readonly FlowStep[];
  fix?: SuggestionFix;
  /** "Ignorera" and "Visa ignorerade"; absent, neither is offered. */
  dismissal?: SuggestionDismissal;
  onAskChat?: (text: string) => void;
  /** Where focus goes once fixed or dismissed suggestions have left the page. */
  rescueTarget: () => HTMLElement | null;
}) {
  const t = useTranslations();
  const dismissedButtonId = useId();
  const [review, setReview] = useState<
    | {
        flowId: string;
        draftRevision: number;
        fingerprints: string[];
      }
    | "changed"
    | null
  >(null);
  const rescue = useFocusRescue();
  const runFix = useSuggestionFix(fix, rescueTarget);
  const forForm = useSuggestionDismissal(dismissal, rescueTarget);
  // A restored suggestion leaves the dismissed list: focus stays on its
  // button, or on the step list's heading once the last one has gone.
  const forDismissed = useSuggestionDismissal(
    dismissal,
    () => document.getElementById(dismissedButtonId) ?? rescueTarget()
  );
  // The run form's suggestions start collapsed, and stay as the person left them.
  const open = useOpenKeys(false);
  const rows = useOpenKeys(false);
  const count = shown.length + formItems.length;
  const listedDismissed = dismissal ? dismissed : [];
  const patchable = [
    ...shown.filter(({ suggestion }) => isPatchable(suggestion)),
    ...formItems.filter(isPatchable).map((suggestion) => ({ suggestion, step: null }))
  ];
  const canFix = !!runFix && patchable.length > 0;
  const handoff = useFocusHandoff(!canFix, rescueTarget);
  if (count === 0 && listedDismissed.length === 0 && !review) return null;
  const fingerprints = patchable.map(({ suggestion }) => suggestion.fingerprint);
  // A refetch must never turn a confirmation into consent to a different edit.
  const stale = review === "changed";
  const reviewCount = review && !stale ? review.fingerprints.length : 0;
  if (
    review !== null &&
    !stale &&
    (!runFix ||
      review.flowId !== flowId ||
      review.draftRevision !== draftRevision ||
      review.fingerprints.length !== fingerprints.length ||
      review.fingerprints.some((id, index) => id !== fingerprints[index]))
  ) {
    // Even if the original list comes back, Back must not become Fix under the pointer.
    setReview("changed");
  }
  function closeReview() {
    if (stale) rescue(rescueTarget);
    setReview(null);
  }
  // What the review button changes, by step in run order, the run form last.
  const byStep = new Map<string, { step: FlowStep | null; items: SuggestionText[] }>();
  for (const { suggestion, step } of patchable) {
    const key = step?.id ?? "";
    const group = byStep.get(key) ?? { step, items: [] };
    group.items.push(suggestionText(suggestion, t, step ?? undefined, steps));
    byStep.set(key, group);
  }
  const groups = [...byStep.values()].sort(
    (left, right) =>
      (left.step?.step_order ?? Number.MAX_SAFE_INTEGER) -
      (right.step?.step_order ?? Number.MAX_SAFE_INTEGER)
  );

  // "Visa ignorerade" opens and closes with the page's choice for the visit.
  const dismissedOpen: OpenKeys = {
    isOpen: () => dismissal?.showDismissed ?? false,
    setOpen: (_key, next) => dismissal?.onShowDismissed(next)
  };
  const showingDismissed = dismissal?.showDismissed ?? false;

  return (
    <>
      <div
        id={SUGGESTIONS_SUMMARY_ID}
        tabIndex={-1}
        className="focus-visible:outline-ring rounded-ax-container focus-visible:outline-2 focus-visible:outline-offset-2"
      >
        {/* A quiet line, not a box: the cards hold the suggestions and "Före publicering" counts them. */}
        <div className="flex flex-col gap-2">
          <div className="flex flex-wrap items-center justify-between gap-x-4 gap-y-2">
            <div className="flex min-w-0 flex-[1_1_20rem] flex-col gap-0.5">
              <Text type="label" as="p" display="block" className="m-0">
                {count > 0
                  ? t("flow_suggestions_summary", { count })
                  : t("flow_suggestions_summary_all_dismissed", { count: listedDismissed.length })}
              </Text>
              <Text type="supporting" size="sm" as="p" display="block" className="m-0">
                {count > 0
                  ? t("flow_suggestions_summary_description")
                  : t("flow_suggestions_summary_all_dismissed_description")}
              </Text>
            </div>
            {canFix ? (
              <Button
                {...handoff}
                label={t("flow_suggestions_fix_all", { count: patchable.length })}
                size="sm"
                icon={<ListChecks aria-hidden="true" className="size-4" />}
                isLoading={fix?.pending}
                isInterruptible
                onClick={() => {
                  if (!fix?.pending) setReview({ flowId, draftRevision, fingerprints });
                }}
              />
            ) : null}
          </div>
          {formItems.length > 0 || listedDismissed.length > 0 ? (
            <div className="flex flex-col gap-2">
              <SuggestionSection
                items={formItems.map((suggestion) => ({ suggestion, step: null }))}
                steps={steps}
                headingLevel={3}
                openKey="form"
                open={open}
                rows={rows}
                summary={t("flow_suggestions_form_count", { count: formItems.length })}
                onAskChat={onAskChat}
                onFix={runFix}
                fixPending={fix?.pending}
                onDismiss={forForm?.dismiss}
                dismissBusy={dismissal?.busy}
              />
              <SuggestionSection
                items={listedDismissed}
                steps={steps}
                headingLevel={3}
                openKey="dismissed"
                open={dismissedOpen}
                rows={rows}
                buttonId={dismissedButtonId}
                icon={<EyeOff aria-hidden="true" className="size-4" />}
                summary={
                  showingDismissed
                    ? t("flow_suggestions_dismissed_hide", { count: listedDismissed.length })
                    : t("flow_suggestions_dismissed_show", { count: listedDismissed.length })
                }
                note={
                  <Text type="supporting" size="sm" as="p" display="block" className="m-0">
                    {t("flow_suggestions_dismissed_note")}
                  </Text>
                }
                onRestore={forDismissed?.restore}
                dismissBusy={dismissal?.busy}
              />
            </div>
          ) : null}
        </div>
      </div>
      <ConfirmDialogControlled
        open={review !== null}
        onOpenChange={(open) => {
          if (!open) closeReview();
        }}
        title={
          stale
            ? t("flow_suggestions_changed")
            : t("flow_suggestions_fix_all_title", { count: reviewCount })
        }
        description={
          stale
            ? t(canFix ? "flow_suggestions_review_again" : "flow_suggestions_nothing_to_review")
            : t("flow_suggestions_fix_all_description", { count: reviewCount })
        }
        confirmLabel={stale ? null : t("flow_suggestions_fix_all_confirm")}
        variant="default"
        pending={!stale && fix?.pending}
        onConfirm={() => {
          closeReview();
          if (review && !stale) runFix?.(review.fingerprints);
        }}
      >
        {stale ? (
          <span role="alert" className="sr-only">
            {t("flow_suggestions_changed")}
          </span>
        ) : (
          <>
            <ul className="m-0 flex list-none flex-col gap-3 p-0">
              {groups.map(({ step, items }) => (
                <li key={step?.id ?? "form"} className="flex flex-col gap-1">
                  <span className="text-ax-text text-sm font-semibold">
                    {step ? stepLabel(step, t) : t("flow_suggestions_fix_all_form")}
                  </span>
                  <ul className="text-ax-text m-0 flex list-disc flex-col gap-1 pl-5 text-sm leading-7">
                    {items.map(({ title, preview }, index) => (
                      <li key={index}>
                        <ReferenceText text={title} interactive={false} />
                        {preview ? (
                          <p className="m-0">
                            <ReferenceText text={preview} interactive={false} />
                          </p>
                        ) : null}
                      </li>
                    ))}
                  </ul>
                </li>
              ))}
            </ul>
            {groups.some(({ items }) => items.some(({ preview }) => preview)) ? (
              <Text type="supporting" as="p" size="sm" display="block" className="m-0 leading-6">
                {t("flow_suggestion_duplicate_check")}
              </Text>
            ) : null}
          </>
        )}
      </ConfirmDialogControlled>
    </>
  );
}

/**
 * Measuring the suggestions over the latest runs, for someone who may view
 * flow traces. The page holds the choice for the visit; a measured read
 * writes an audit entry on the flow, so it is made only when the person
 * asks and for each new draft revision while the choice holds.
 */
export type SuggestionMeasure = {
  /** The runs the answers on screen are measured over; 0 for the definition alone. */
  runs: number;
  /** "Räkna med de senaste körningarna": the page reads and says what the answer is based on. */
  onMeasure: () => void;
  /** Back to the answers from the definition alone. */
  onPlain: () => void;
};

/**
 * Below the summary: what the suggestions are based on, the definition
 * ("Förslagen bygger på hur flödet är byggt.", with "Räkna med de senaste
 * körningarna") or, once measured, the runs ("Baserat på 8 körningar.", with
 * the way back). The page offers it only to a flow that has runs. It is one
 * button whose label changes in place, so focus stays on it; while the
 * first measured answer loads it shows that it is busy and ignores another
 * press.
 */
export function SuggestionsMeasure({
  measure,
  runs,
  found,
  failed
}: {
  measure: SuggestionMeasure;
  /** What the answer on screen measured; null or absent for one from the definition alone. */
  runs: FlowSuggestionRuns | null | undefined;
  /** How many suggestions the answer on screen gives. */
  found: number;
  /** The measured read failed (the list says why and offers to try again). */
  failed: boolean;
}) {
  const t = useTranslations();
  const measured = measure.runs > 0;
  const answered = measured && runs != null;
  const pending = measured && !answered && !failed;
  const backToPlain = measured && !pending;

  return (
    <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
      {/* What the suggestions are based on: the definition, or the runs counted. */}
      <Text type="supporting" size="sm" as="p" display="block" className="m-0 leading-6">
        {answered ? measuredBasisText(runs, found, t) : t("flow_suggestions_runs_context")}
      </Text>
      <Button
        label={backToPlain ? t("flow_suggestions_runs_plain") : t("flow_suggestions_runs_measure")}
        size="sm"
        icon={
          backToPlain ? (
            <Undo2 aria-hidden="true" className="size-4" />
          ) : (
            <History aria-hidden="true" className="size-4" />
          )
        }
        isLoading={pending}
        isInterruptible
        onClick={() => {
          if (pending) return;
          if (backToPlain) measure.onPlain();
          else measure.onMeasure();
        }}
      />
    </div>
  );
}

/**
 * The open step's suggestions at the top of the step editor: the step
 * card's section, open from the start, without the dismissed ones. It reads
 * the same query as the step list, measured while the list's are. Nothing
 * is rendered while the step has none, or while they load or fail (the step
 * list says so).
 */
export function StepSuggestions({
  flow,
  stepId,
  runs = 0,
  onAskChat,
  fix,
  dismissal,
  fixBlocked = false,
  rescueTarget
}: {
  flow: FlowPublic;
  stepId: string;
  /** The runs the step list's answers are measured over (`SuggestionMeasure`); 0 for none. */
  runs?: number;
  onAskChat?: (text: string) => void;
  fix?: SuggestionFix;
  /** "Ignorera"; absent, it is not offered. */
  dismissal?: SuggestionDismissal;
  /**
   * The editor has unsaved changes: a fix would be made on the saved draft
   * beneath them, so "Åtgärda direkt" waits, and says why, until they are saved or
   * undone.
   */
  fixBlocked?: boolean;
  /** Where focus goes once a fixed or dismissed suggestion has left the editor. */
  rescueTarget: () => HTMLElement | null;
}) {
  const t = useTranslations();
  const blockedId = useId();
  const query = useQuery(flowSuggestionsQueryOptions(flow.id, flow.draft_revision, runs));
  const current = suggestionsMatchDraft(query.data, flow.id, flow.draft_revision);
  const runFix = useSuggestionFix(current ? fix : undefined, rescueTarget);
  const dismiss = useSuggestionDismissal(dismissal, rescueTarget);
  // The person opened the step on purpose: its suggestions start open.
  const open = useOpenKeys(true);
  const rows = useOpenKeys(false);
  const shown = suggestionsOnPage(query.data?.items, flow.steps).shown.filter(
    ({ step }) => step.id === stepId
  );
  const blocked =
    runFix !== undefined && fixBlocked && shown.some(({ suggestion }) => isPatchable(suggestion));

  return (
    <SuggestionSection
      items={shown}
      steps={flow.steps}
      headingLevel={3}
      openKey={`step:${stepId}`}
      open={open}
      rows={rows}
      note={
        blocked ? (
          <Text id={blockedId} type="supporting" size="sm" as="p" display="block" className="m-0">
            {t("flow_suggestions_fix_blocked_unsaved")}
          </Text>
        ) : null
      }
      onAskChat={onAskChat}
      onFix={runFix}
      fixPending={fix?.pending}
      fixBlockedBy={blocked ? blockedId : undefined}
      onDismiss={dismiss?.dismiss}
      dismissBusy={dismissal?.busy}
    />
  );
}
