import { Badge } from "@astryxdesign/core/Badge";
import { Button } from "@astryxdesign/core/Button";
import { DropdownMenu } from "@astryxdesign/core/DropdownMenu";
import { Heading } from "@astryxdesign/core/Heading";
import { IconButton } from "@astryxdesign/core/IconButton";
import { MetadataList, MetadataListItem } from "@astryxdesign/core/MetadataList";
import { Token } from "@astryxdesign/core/Token";
import { ArrowDown, ArrowUp, Ellipsis, Plus, Workflow } from "lucide-react";
import { useQueries, useQuery } from "@tanstack/react-query";
import { useTranslations } from "use-intl";
import { Fragment, useId, useRef, useState } from "react";
import { Banner } from "@astryxdesign/core/Banner";
import { FlowDiagramButton } from "./flow-diagram-dialog";
import { Collapsible } from "@/components/astryx/collapsible";
import { ConfirmDialogControlled } from "@/components/composites/confirm-dialog";
import { EmptyState } from "@/components/composites/empty-state";
import { blockingError, ListError } from "@/components/composites/query-state";
import { flowAssistantQueryOptions } from "./editor/editor-api";
import {
  readDeliverable,
  readRuntimeInput,
  readsOneFileAtATime,
  runResultHost
} from "./editor/step-configs";
import { useFocusHandoff } from "./use-focus-handoff";
import { stepUsesModel } from "./editor/step-rules";
import { flowDiagram, type DiagramResourceCounts } from "./flow-diagram";
import { flowDeliverables, type RunDeliverables } from "./flow-deliverables";
import type { FlowPublic, FlowStep } from "./flows-api";
import type { StepChange } from "./flow-changes";
import {
  outputTypeLabel,
  producesLabel,
  readLabel,
  runtimeInputLabel,
  stepInputLabels,
  stepLabel
} from "./flow-labels";
import { useFlowReadLabel } from "./flow-read-layout";
import { senderReads, stepName, stepReaders, stepReads, type StepPrompts } from "./flow-steps";
import {
  useSuggestionDismissal,
  useSuggestionFix,
  type SuggestionDismissal,
  type SuggestionFix
} from "./flow-suggestion-item";
import {
  StepCardSuggestions,
  SuggestionsMeasure,
  SuggestionsSummary,
  type OpenKeys,
  type SuggestionMeasure,
  useOpenKeys
} from "./flow-suggestions-section";
import {
  flowSuggestionsQueryOptions,
  suggestionsByStep,
  suggestionsMatchDraft,
  suggestionsOnPage,
  type FlowSuggestion,
  type ShownSuggestion
} from "./flow-suggestions";

function RunFileFields({
  steps,
  onOpen
}: {
  steps: readonly FlowStep[];
  onOpen: StepActions["onOpen"];
}) {
  const t = useTranslations();
  const fields = steps.flatMap((step) => {
    const field = readRuntimeInput(step.input_config);
    return field.enabled ? [{ step, field }] : [];
  });
  if (!fields.length) return null;
  return (
    <Collapsible
      defaultIsOpen={false}
      chevronPosition="start"
      trigger={t("flows_file_fields", { count: fields.length })}
    >
      <div className="flex flex-col gap-2 pt-2">
        <p className="text-ax-text-secondary m-0 text-sm">
          {t("flow_step_editor_uploads_max_files_hint")}
        </p>
        <ul className="divide-ax-border m-0 list-none divide-y p-0">
          {fields.map(({ step, field }) => {
            const details = [
              runtimeInputLabel(field.inputFormat, t),
              t(field.required ? "flows_file_required" : "flows_file_optional"),
              field.maxFiles
                ? t("flow_runs_input_max_files", { count: field.maxFiles })
                : t("flow_step_editor_uploads_max_files_none"),
              field.executionMode === "per_source" ? t("flow_step_editor_documents_separate") : null
            ].filter(Boolean);
            const label = stepLabel(step, t);
            const fieldName = field.label.trim();
            const distinctName = fieldName && fieldName !== stepName(step);
            return (
              <li key={step.step_order} className="flex items-center justify-between gap-3 py-3">
                <div className="flex min-w-0 flex-col gap-1 text-sm wrap-anywhere">
                  <span className="font-medium">{distinctName ? fieldName : label}</span>
                  {distinctName && <span>{label}</span>}
                  <span className="text-ax-text-secondary">{details.join(" · ")}</span>
                </div>
                <Button
                  size="sm"
                  label={t("flows_file_field_open")}
                  aria-label={t("flows_file_field_open_named", { order: step.step_order })}
                  onClick={() => onOpen(step)}
                />
              </li>
            );
          })}
        </ul>
      </div>
    </Collapsible>
  );
}

/** The id of a step's control, so focus can be put back on it after the list re-renders. */
export function stepControlId(stepId: string, control: "open" | "up" | "down"): string {
  return `flow-step-${stepId}-${control}`;
}

export function stepCardId(stepId: string): string {
  return `flow-step-${stepId}`;
}

/**
 * Brings a step's card into view and marks it for a moment, for a pill in
 * the chat that names the step. Focus stays where it is. False when the
 * card is not on the page (the step list is on another tab on a phone).
 */
export function showStepCard(stepId: string): boolean {
  const card = document.getElementById(stepCardId(stepId));
  if (!card) return false;
  const reduced = window.matchMedia?.("(prefers-reduced-motion: reduce)").matches ?? false;
  card.scrollIntoView({ block: "center", behavior: reduced ? "auto" : "smooth" });
  card.setAttribute("data-highlight", "");
  window.setTimeout(() => card.removeAttribute("data-highlight"), 1800);
  return true;
}

type StepActions = {
  onOpen: (step: FlowStep) => void;
  onMove: (step: FlowStep, delta: -1 | 1) => void;
  /** Resolves once the removal is saved or refused. */
  onRemove: (step: FlowStep) => Promise<unknown>;
  /** Opens the add dialog for a place (1-based), or for the end of the draft the add is made on. */
  onAdd: (position: number | "end") => void;
};

/** The shortcut that adds a step naming the speakers after the step that transcribes. */
export type SpeakerStepOffer = { stepId: string; pending: boolean; onAccept: () => void };

function StepCard({
  step,
  steps,
  run,
  prompts,
  index,
  canEdit,
  suggestions,
  speakerOffer,
  change,
  label: labelColumn,
  actions
}: {
  step: FlowStep;
  steps: readonly FlowStep[];
  /** The run's deliverables and the step that sends them, as publishing will choose. */
  run: RunDeliverables<FlowStep>;
  prompts: StepPrompts;
  index: number;
  canEdit: boolean;
  /** The core's suggestions about this step, with what they offer. */
  suggestions: {
    items: readonly ShownSuggestion[];
    /** Which of the cards' disclosures are open, held by the list. */
    open: OpenKeys;
    rows: OpenKeys;
    onAskChat?: (text: string) => void;
    onFix?: (fingerprints: string[]) => void;
    fixPending?: boolean;
    onDismiss?: (suggestion: FlowSuggestion) => void;
    dismissBusy?: string | null;
  };
  speakerOffer: SpeakerStepOffer | null;
  /** A temporary marker for the change since the previous revision. */
  change: StepChange | null;
  /** The read views' label column, as wide as the list allows. */
  label: ReturnType<typeof useFlowReadLabel>;
  actions: StepActions & { onAskRemove: (step: FlowStep) => void };
}) {
  const t = useTranslations();
  const titleId = useId();
  const id = step.id ?? "";
  // A refresh can remove the disclosure as well as the fix inside it.
  const handoff = useFocusHandoff(suggestions.items.length === 0, () =>
    document.getElementById(stepControlId(id, "open"))
  );
  const label = stepLabel(step, t);
  const sends = run.sender === step;
  // The step that sends reads only what its headers name: what it sends is its own row.
  const reads = sends ? senderReads(step, steps) : stepReads(step, steps, prompts);
  const review = step.review_policy?.mode;
  // Files the run asks for, which "Tar emot" says beside the type (they may be required).
  // A file type already names them, so there it adds only whether they are required.
  const delivered = run.deliverables.includes(step);
  const host = sends ? runResultHost(step) : null;
  // Plain text like the rows below it; a read of a step that is gone says so
  // in words, and in the error colour.
  const readsRow = (
    <MetadataListItem label={t("flows_step_reads")}>
      {reads.map((read, position) => (
        <Fragment key={read.kind === "step" ? `step-${read.order}` : read.kind}>
          {position > 0 ? ", " : null}
          <span
            className={read.kind === "step" && read.step === null ? "text-ax-error" : undefined}
          >
            {readLabel(read, t)}
          </span>
        </Fragment>
      ))}
    </MetadataListItem>
  );

  return (
    <article
      {...handoff}
      id={stepCardId(id)}
      aria-labelledby={titleId}
      data-highlight={change ? "" : undefined}
      // Named for the view transition that moves, shows and hides the cards
      // when the chat's tools change the flow.
      style={id ? { viewTransitionName: `flow-step-${id}` } : undefined}
      className="border-ax-border bg-ax-card rounded-ax-container data-[highlight]:border-ax-accent flex flex-col gap-3 border p-4 transition-colors"
    >
      <div className="flex flex-wrap items-start gap-x-3 gap-y-2">
        <div className="flex min-w-0 flex-[1_1_14rem] flex-col gap-1">
          <Heading level={3} id={titleId} weight="semibold" wordBreak="break-word">
            <span className="text-ax-text-secondary block text-sm font-medium">
              {t("flows_step_label_unnamed", { order: step.step_order })}
            </span>
            <span className="text-base">{stepName(step) ?? t("flows_step_unnamed")}</span>
          </Heading>
          {review || change || delivered ? (
            <span className="flex flex-wrap gap-1.5">
              {delivered ? (
                <Token size="sm" color="green" label={t("flows_step_deliverable")} />
              ) : null}
              {review ? (
                <Badge
                  variant="warning"
                  label={review === "edit" ? t("flows_review_edit") : t("flows_review_view")}
                />
              ) : null}
              {change ? (
                <Token
                  size="sm"
                  color="blue"
                  label={t(`flows_step_change_${change}`)}
                  className="motion-safe:animate-in motion-safe:fade-in"
                />
              ) : null}
            </span>
          ) : null}
        </div>
        <div className="flex flex-wrap items-center gap-1">
          <Button
            id={stepControlId(id, "open")}
            label={canEdit ? t("flows_step_open_edit") : t("flows_step_open_view")}
            aria-label={
              canEdit
                ? t("flows_step_open_edit_named", { step: label })
                : t("flows_step_open_view_named", { step: label })
            }
            size="sm"
            onClick={() => actions.onOpen(step)}
          />
          {canEdit ? (
            <>
              <IconButton
                id={stepControlId(id, "up")}
                label={t("flows_step_move_up", { step: label })}
                icon={<ArrowUp aria-hidden="true" />}
                variant="ghost"
                size="sm"
                isDisabled={index === 0}
                onClick={() => actions.onMove(step, -1)}
              />
              <IconButton
                id={stepControlId(id, "down")}
                label={t("flows_step_move_down", { step: label })}
                icon={<ArrowDown aria-hidden="true" />}
                variant="ghost"
                size="sm"
                isDisabled={index === steps.length - 1}
                onClick={() => actions.onMove(step, 1)}
              />
              <DropdownMenu
                placement="below"
                alignment="end"
                hasChevron={false}
                button={{
                  label: t("flows_step_more", { step: label }),
                  variant: "ghost",
                  size: "sm",
                  icon: <Ellipsis aria-hidden="true" />,
                  isIconOnly: true
                }}
                items={[
                  {
                    id: "before",
                    label: t("flows_step_add_before"),
                    onClick: () => actions.onAdd(step.step_order)
                  },
                  // A step that sends must stay last: the core refuses any step after it.
                  ...(step.output_mode === "http_post"
                    ? []
                    : [
                        {
                          id: "after",
                          label: t("flows_step_add_after"),
                          onClick: () => actions.onAdd(step.step_order + 1)
                        }
                      ]),
                  { type: "divider" as const },
                  {
                    id: "remove",
                    label: t("flows_step_remove"),
                    variant: "destructive",
                    onClick: () => actions.onAskRemove(step)
                  }
                ]}
              />
            </>
          ) : null}
        </div>
      </div>
      {sends ? (
        // What it sends and to whom are its own rows; what its headers read
        // comes first when there is any.
        <MetadataList label={labelColumn}>
          {reads.length > 0 ? readsRow : null}
          <MetadataListItem label={t("flows_step_sends")}>
            {run.deliverables.length > 0 ? (
              run.deliverables
                .map((sent) =>
                  t("flows_step_sends_item", {
                    name:
                      readDeliverable(sent.output_config)?.label ||
                      stepName(sent) ||
                      t("flows_step_unnamed"),
                    type: outputTypeLabel(sent.output_type, t)
                  })
                )
                .join(", ")
            ) : (
              <span className="text-ax-error">{t("flows_step_sends_nothing")}</span>
            )}
          </MetadataListItem>
          <MetadataListItem label={t("flow_step_editor_run_result_receiver_title")}>
            {host ?? <span className="text-ax-error">{t("flows_step_receiver_missing")}</span>}
          </MetadataListItem>
        </MetadataList>
      ) : (
        <MetadataList label={labelColumn}>
          {readsRow}
          <MetadataListItem label={t("flows_step_takes")}>
            {stepInputLabels(step, t).input}
            {readsOneFileAtATime(step.input_config)
              ? ` · ${t("flow_step_editor_uploads_per_file")}`
              : null}
          </MetadataListItem>
          <MetadataListItem label={t("flows_step_produces")}>
            {producesLabel(step, t)}
          </MetadataListItem>
        </MetadataList>
      )}
      <StepCardSuggestions
        stepId={id}
        items={suggestions.items}
        open={suggestions.open}
        rows={suggestions.rows}
        steps={steps}
        onAskChat={suggestions.onAskChat}
        onFix={suggestions.onFix}
        fixPending={suggestions.fixPending}
        onRemoveStep={canEdit ? actions.onAskRemove : undefined}
        onDismiss={suggestions.onDismiss}
        dismissBusy={suggestions.dismissBusy}
      />
      {speakerOffer && speakerOffer.stepId === step.id ? (
        <Banner
          status="info"
          title={t("flows_speaker_offer_title")}
          description={t("flows_speaker_offer_description")}
          collapsible={false}
          endContent={
            <Button
              label={t("flows_add_step")}
              aria-label={t("flows_speaker_offer_add", { step: label })}
              size="sm"
              isLoading={speakerOffer.pending}
              isInterruptible
              onClick={() => {
                if (!speakerOffer.pending) speakerOffer.onAccept();
              }}
            />
          }
        />
      ) : null}
    </article>
  );
}

/**
 * The prompts and resource counts of the flow's AI steps. Only editors
 * may subscribe, even to cached assistants.
 */
function useStepPrompts(
  flowId: string,
  steps: readonly FlowStep[],
  enabled: boolean,
  revision: number
) {
  const assistantIds = new Set<string>();
  if (enabled) {
    for (const step of steps) {
      if (stepUsesModel(step)) assistantIds.add(step.assistant_id);
    }
  }
  const assistants = useQueries({
    queries: Array.from(assistantIds, (id) => flowAssistantQueryOptions(flowId, id, revision))
  });
  const prompts = new Map<string, string>();
  const resourcesByAssistant = new Map<string, DiagramResourceCounts>();
  for (const { data } of assistants) {
    if (data?.readForRevision !== revision) continue;
    prompts.set(data.id, data.prompt?.text ?? "");
    resourcesByAssistant.set(data.id, {
      collections: data.groups?.length ?? 0,
      sites: data.websites?.length ?? 0,
      integrations: data.integration_knowledge_list?.length ?? 0,
      files: data.attachments?.length ?? 0
    });
  }
  return {
    prompts,
    resourcesByAssistant,
    // A cached read that failed to refresh can also leave the diagram incomplete.
    failed: assistants.filter((query) => query.isError || blockingError(query)),
    pending: assistants.filter(
      (query) => query.isPending || query.data?.readForRevision !== revision
    ),
    refreshing: assistants.some((query) => query.fetchStatus !== "idle")
  };
}

/**
 * The flow's steps in run order, each with what it reads (its material and
 * its prompt), what it takes and what it produces. Editors open a step, move it up or down with buttons
 * (there is no drag), add a step before or after it and remove it after a
 * confirmation that names the steps that read it. After the step that
 * transcribes, `speakerOffer` offers the step that names the speakers.
 *
 * For editors, the core's suggestions sit on the cards of the steps they are
 * about, with a summary above the list (the review button for those a patch
 * fixes) that also holds the ones about the run form and, under "Visa
 * ignorerade", the dismissed ones. "Åtgärda direkt" and the review button are offered
 * while `suggestionFix` is given; "Ignorera" and "Visa ignorerade" while
 * `dismissal` is; "Fråga assistenten" while `onAskChat` is (the chat is on
 * the page); "Räkna med de senaste körningarna" while `measure` is (the
 * person may view traces).
 */
export function FlowStepList({
  flowId,
  definitionFailure,
  definitionRefreshing = false,
  metadataJson,
  draftRevision,
  steps,
  canEdit,
  mayEdit,
  headingRef,
  speakerOffer = null,
  changes = null,
  onAskChat,
  suggestionFix: availableFix,
  dismissal,
  measure,
  ...actions
}: StepActions & {
  flowId: string;
  definitionFailure?: { error: unknown; run: () => void; busy: boolean };
  definitionRefreshing?: boolean;
  metadataJson?: FlowPublic["metadata_json"];
  /** The draft revision on screen, which keys the suggestions. */
  draftRevision: number;
  steps: readonly FlowStep[];
  canEdit: boolean;
  /** The caller may edit the flow, published or not: only then are the prompts read. */
  mayEdit: boolean;
  headingRef: React.Ref<HTMLHeadingElement>;
  speakerOffer?: SpeakerStepOffer | null;
  /** The steps added, changed or moved since the previous revision, by id. */
  changes?: ReadonlyMap<string, StepChange> | null;
  /** Puts a prepared request about a suggestion in the flow chat's composer. */
  onAskChat?: (text: string) => void;
  /** Makes suggestions' patches; absent, no "Åtgärda direkt" is offered. */
  suggestionFix?: SuggestionFix;
  /** Dismisses suggestions and takes dismissals back; absent, neither is offered. */
  dismissal?: SuggestionDismissal;
  /** Measures the suggestions over the latest runs; absent, it is not offered. */
  measure?: SuggestionMeasure;
}) {
  const t = useTranslations();
  const headingId = useId();
  const [removing, setRemoving] = useState<FlowStep | null>(null);
  const [removePending, setRemovePending] = useState(false);
  const { prompts, resourcesByAssistant, failed, pending, refreshing } = useStepPrompts(
    flowId,
    steps,
    mayEdit,
    draftRevision
  );
  const run = flowDeliverables(steps);
  const suggestions = useQuery({
    ...flowSuggestionsQueryOptions(flowId, draftRevision, measure?.runs ?? 0),
    enabled: canEdit
  });
  const suggestionFix = suggestionsMatchDraft(suggestions.data, flowId, draftRevision)
    ? availableFix
    : undefined;
  // Dismissed suggestions count nowhere; "Visa ignorerade" lists them.
  const onPage = suggestionsOnPage(canEdit ? suggestions.data?.items : [], steps);
  const { shown, form: formItems } = onPage;
  // Held here, so a card re-rendered by a refetch or a fix keeps what was open.
  const openSections = useOpenKeys(false);
  const openRows = useOpenKeys(false);
  const byStep = suggestionsByStep(shown);
  // A fixed or dismissed suggestion leaves its card; focus stays on the card's step.
  const cardStepId = useRef<string | null>(null);
  const cardStep = () =>
    cardStepId.current ? document.getElementById(stepControlId(cardStepId.current, "open")) : null;
  const fixOnCard = useSuggestionFix(suggestionFix, cardStep);
  const dismissOnCard = useSuggestionDismissal(dismissal, cardStep);
  const listHeading = () => document.getElementById(headingId);
  const canShowDiagram = mayEdit && steps.length > 0;
  const diagramHandoff = useFocusHandoff(!canShowDiagram, listHeading);
  // Measured on the section, which is there with or without steps.
  const listRef = useRef<HTMLElement>(null);
  const labelColumn = useFlowReadLabel(listRef);
  const readers = removing ? stepReaders(removing, steps, prompts) : [];
  // A step another step reads would be refused: the dialog leads to the reader instead.
  const reader = readers[0] ?? null;

  const addButton = (
    <Button
      label={t("flows_add_step")}
      icon={<Plus aria-hidden="true" />}
      size="sm"
      // The end of the draft the add is made on, which may be read again before
      // it saves: a last step that sends stays last there.
      onClick={() => actions.onAdd("end")}
    />
  );

  return (
    <section ref={listRef} aria-labelledby={headingId} className="flex flex-col gap-3">
      <div className="flex flex-wrap items-center gap-2">
        <Heading
          level={2}
          id={headingId}
          ref={headingRef}
          tabIndex={-1}
          weight="semibold"
          className="focus-visible:outline-ring rounded-ax-inner text-lg focus-visible:outline-2 focus-visible:outline-offset-2"
        >
          {t("flows_steps_heading")}
        </Heading>
        {canShowDiagram ? (
          <div
            {...diagramHandoff}
            className="flex w-max max-w-full grow flex-wrap items-center justify-between gap-2"
          >
            <FlowDiagramButton
              read={() =>
                flowDiagram(steps, prompts, t, draftRevision, metadataJson, resourcesByAssistant)
              }
              names={() =>
                new Map(steps.map((step) => [`s${step.step_order}`, stepName(step) ?? ""]))
              }
              loading={pending.length > 0}
              paused={pending.some((query) => query.isPaused)}
              verify={prompts.size ? { flowId, revision: draftRevision } : undefined}
              failure={
                definitionFailure ? (
                  <ListError
                    title={t("flow_step_editor_reload_failed")}
                    error={definitionFailure.error}
                    isRetrying={definitionFailure.busy}
                    onRetry={definitionFailure.run}
                  />
                ) : failed.length > 0 ? (
                  <ListError
                    title={t("flow_step_editor_assistant_failed")}
                    error={failed[0]!.error}
                    isRetrying={failed.some((query) => query.isFetching)}
                    onRetry={() => {
                      for (const query of failed) void query.refetch({ cancelRefetch: false });
                    }}
                  />
                ) : null
              }
              refreshing={definitionRefreshing || refreshing}
            />
            {canEdit ? addButton : null}
          </div>
        ) : null}
      </div>
      {mayEdit && <RunFileFields steps={steps} onOpen={actions.onOpen} />}
      {suggestions.isError ? (
        <ListError
          error={suggestions.error}
          title={
            measure && measure.runs > 0
              ? t("flow_suggestions_runs_error_title")
              : t("flow_suggestions_error_title")
          }
          isRetrying={suggestions.isFetching}
          onRetry={() => void suggestions.refetch()}
        />
      ) : (
        <SuggestionsSummary
          flowId={flowId}
          draftRevision={draftRevision}
          shown={shown}
          formItems={formItems}
          dismissed={onPage.dismissed}
          steps={steps}
          fix={suggestionFix}
          dismissal={dismissal}
          onAskChat={onAskChat}
          rescueTarget={listHeading}
        />
      )}
      {/* Its own place in the list, so its button keeps focus whatever the summary shows. */}
      {canEdit && measure && steps.length > 0 ? (
        <SuggestionsMeasure
          measure={measure}
          runs={suggestions.data?.runs}
          found={shown.length + formItems.length}
          failed={suggestions.isError}
        />
      ) : null}
      {steps.length === 0 ? (
        <EmptyState
          icon={<Workflow />}
          hue="purple"
          headingLevel={3}
          isCompact
          title={t("flows_steps_empty_title")}
          description={
            canEdit ? t("flows_steps_empty_description") : t("flows_steps_empty_read_only")
          }
          actions={canEdit ? addButton : undefined}
        />
      ) : (
        <ol className="flex flex-col gap-2">
          {steps.map((step, index) => (
            <li key={step.id ?? step.step_order}>
              <StepCard
                step={step}
                steps={steps}
                run={run}
                prompts={prompts}
                index={index}
                canEdit={canEdit}
                suggestions={{
                  items: (step.id && byStep.get(step.id)) || [],
                  open: openSections,
                  rows: openRows,
                  onAskChat,
                  onFix: fixOnCard
                    ? (fingerprints) => {
                        cardStepId.current = step.id ?? null;
                        fixOnCard(fingerprints);
                      }
                    : undefined,
                  fixPending: suggestionFix?.pending,
                  onDismiss: dismissOnCard
                    ? (suggestion) => {
                        cardStepId.current = step.id ?? null;
                        dismissOnCard.dismiss(suggestion);
                      }
                    : undefined,
                  dismissBusy: dismissal?.busy
                }}
                speakerOffer={speakerOffer}
                change={(step.id && changes?.get(step.id)) || null}
                label={labelColumn}
                actions={{ ...actions, onAskRemove: setRemoving }}
              />
            </li>
          ))}
        </ol>
      )}
      <ConfirmDialogControlled
        open={removing !== null}
        onOpenChange={(open) => {
          if (!open) setRemoving(null);
        }}
        title={t("flows_remove_step_title")}
        description={
          removing === null
            ? ""
            : readers.length > 0
              ? t("flows_remove_step_read_by", {
                  step: stepLabel(removing, t),
                  readers: readers.map((reader) => stepLabel(reader, t)).join(", ")
                })
              : t("flows_remove_step_description", { step: stepLabel(removing, t) })
        }
        confirmLabel={
          reader
            ? t("flow_editor_tools_check_open_step_named", { step: stepLabel(reader, t) })
            : t("flows_step_remove")
        }
        variant={reader ? "default" : "destructive"}
        pending={removePending}
        onConfirm={() => {
          if (!removing) return;
          if (reader) {
            setRemoving(null);
            actions.onOpen(reader);
            return;
          }
          setRemovePending(true);
          // The dialog stays until the core has answered; a refusal is shown
          // above the definition.
          void actions.onRemove(removing).finally(() => {
            setRemovePending(false);
            setRemoving(null);
          });
        }}
      />
    </section>
  );
}
