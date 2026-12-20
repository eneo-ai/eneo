import { Banner } from "@astryxdesign/core/Banner";
import { Button } from "@astryxdesign/core/Button";
import { useAnnounce } from "@astryxdesign/core/hooks";
import { IconButton } from "@astryxdesign/core/IconButton";
import { Heading, Text } from "@astryxdesign/core/Text";
import { Token } from "@astryxdesign/core/Token";
import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { DropdownMenu } from "@astryxdesign/core/DropdownMenu";
import { ArrowLeft, Check, ChevronLeft, ChevronRight } from "lucide-react";
import { useTranslations } from "use-intl";
import { Suspense, useCallback, useEffect, useId, useRef, useState } from "react";
import { flushSync } from "react-dom";
import { TextInput } from "@/components/astryx/text-input";
import { LeaveConfirmation } from "@/components/composites/leave-confirmation";
import { ListError } from "@/components/composites/query-state";
import { LoadingState } from "@/components/composites/loading-state";
import { StatusLabel } from "@/components/composites/status-label";
import { SuccessMark } from "@/components/composites/success-mark";
import { SpaceProvider, useSpace } from "@/features/spaces/use-space";
import { useSecretMutation } from "@/lib/api/use-secret-mutation";
import { useFocusRescue } from "@/lib/focus-rescue";
import { usePhoneScreen } from "@/lib/hooks/use-media-match";
import { stepName } from "../flow-steps";
import type { SuggestionDismissal, SuggestionFix } from "../flow-suggestion-item";
import { StepSuggestions } from "../flow-suggestions-section";
import { flowKeys, storeFlow } from "../flows-api";
import {
  classificationPreviewQueryOptions,
  flowAssistantQueryOptions,
  getFlow,
  refreshFlowAssistant,
  updateFlowEditor
} from "./editor-api";
import { AddStepDialog } from "./add-step-dialog";
import { Anchor, focusAnchor, problemStatus, TemplateScope } from "./editor-fields";
import { RecordUploadProvider, useEditorUploads } from "./editor-uploads";
import {
  describeSaveError,
  FIELD_ANCHORS,
  httpAnchor,
  isStaleRevision,
  type FieldAnchor,
  type FieldProblems
} from "./field-problems";
import { StepAdvancedSection, parseContract, type ContractDrafts } from "./step-advanced-section";
import { StepAiSection } from "./step-ai-section";
import {
  contentTypeHeaderPart,
  DELIVERABLE_FILE_NAME_MAX,
  DELIVERABLE_LABEL_MAX,
  documentContract,
  httpUrlProblemKey,
  perSourceProblem,
  readDeliverable,
  readHttpConfig,
  readRuntimeInput,
  readsOneFileAtATime,
  readTextProcessingMode,
  readToolConfig,
  sendsRunResult,
  stepCanBeDeliverable,
  withoutDocumentSources,
  withRuntimeInput,
  withTidyDeliverable
} from "./step-configs";
import { StepControlSection } from "./step-control-section";
import { StepDeliverySection } from "./step-delivery-section";
import {
  assistantChanges,
  buildEditorUpdate,
  classificationPreviewRequest,
  draftAssistant,
  draftStep,
  findStep,
  isLastStep,
  promptDescriptionOf,
  stepChanges,
  type AssistantEdits,
  type StepEdits
} from "./step-draft";
import { StepInputSection } from "./step-input-section";
import { stepNameTaken } from "./step-kinds";
import { stepLabel } from "./step-labels";
import { StepOutputSection } from "./step-output-section";
import { StepReadOnly } from "./step-read-only";
import { openStepButtonId, sendsHeadingId, StepRunResultSections } from "./step-run-result-section";
import { StepRequestPreviewButton } from "./step-request-preview";
import { optionalUploadAdvice, stepUsesModel } from "./step-rules";
import {
  assistantConfigOf,
  EDITABLE_STEP_FIELDS,
  sameJson,
  sameStepField,
  stepConfigOf,
  type AssistantConfig,
  type EditableStepField,
  type FlowAssistant,
  type FlowPublic,
  type StepConfig
} from "./step-types";
import { variableGroups } from "./step-variables";
import { useDebouncedValue } from "./use-debounced-value";

// Only this exact draft object can be undone by changing the reading mode.
// Saved contracts and hand edits always have their own identity.
const NEW_DOCUMENT_CONTRACT = documentContract();

type EditorProps = {
  flow: FlowPublic;
  stepId: string;
  readOnly: boolean;
  onSaved: (flow: FlowPublic) => void;
  onCancel: () => void;
  /**
   * Puts a prepared request about one of the step's suggestions in the flow
   * chat's composer; absent while the chat is not available.
   */
  onAskChat?: (text: string) => void;
  /** Makes a suggestion's patch; absent, no "Åtgärda" is offered. */
  suggestionFix?: SuggestionFix;
  /** Dismisses one of the step's suggestions ("Ignorera"); absent, it is not offered. */
  suggestionDismissal?: SuggestionDismissal;
  /**
   * The runs the page's suggestions are measured over ("Räkna med de
   * senaste körningarna"); 0 or absent for the definition alone.
   */
  suggestionRuns?: number;
  /** The steps before and after this one, for "Föregående steg" and "Nästa steg". */
  navigation?: StepNavigation;
  /**
   * A field to focus once the form is on the page ("Anslut tjänst" opens a
   * connection field). Each new request moves focus again, so the page can
   * point at a field of the step already open.
   */
  anchorRequest?: { anchor: FieldAnchor } | null;
  /** Told true while the step has edits that are not saved, and false once it has none. */
  onUnsavedChange?: (unsaved: boolean) => void;
  /**
   * Told the flow the core answered when a step was added from the editor
   * ("Lägg till steg före utskicket"); absent, no step is offered to add.
   */
  onStepAdded?: (flow: FlowPublic) => void;
};

/** Where the editor's top bar can go besides back to the list. */
export type StepNavigation = {
  /** 1-based, and the number of steps. */
  position: number;
  count: number;
  previous: { id: string; name: string } | null;
  next: { id: string; name: string } | null;
  /** Every step of the flow, in order, for the bar's step menu. */
  steps: readonly StepMenuEntry[];
  /** Opens that step instead (the page writes it to the address). */
  onGo: (stepId: string) => void;
};

/** One row of the bar's step menu. */
export type StepMenuEntry = {
  id: string;
  /** "Steg 2: Skriv svar". */
  label: string;
  /** What the step gives ("Text, bearbetas med AI"). */
  kind: string;
  /** The core's suggestions about the step, shown as a count. */
  suggestions: number;
};

/**
 * The configuration of one flow step and its step assistant: what it reads,
 * what it does, what it hands on, who reviews it and the classification its
 * result carries. Save sends one revision-fenced editor PATCH with only the
 * fields that changed; a draft that moved on elsewhere (`stale_revision`)
 * keeps the edits and offers to put them on the latest version. The core's
 * suggestions about the step show at the top. Read-only shows the same
 * settings as text.
 */
export function FlowStepEditor({ navigation, ...props }: EditorProps): React.JSX.Element {
  const t = useTranslations();
  const phone = usePhoneScreen();
  const menuButton = useRef<HTMLButtonElement>(null);
  const rescue = useFocusRescue();
  // On rotation the step menu takes over both arrows' job.
  const watchArrows = useCallback(
    (group: HTMLSpanElement | null) => {
      if (!group) return;
      return () => {
        if (group.contains(document.activeElement)) rescue(() => menuButton.current);
      };
    },
    [rescue]
  );
  const current = navigation?.steps[navigation.position - 1];
  // The menu's own label says "Steg 2: …" as well: "Steg 2 av 5" takes the bare name.
  const openStep = findStep(props.flow, props.stepId);
  const openStepName = openStep ? stepName(openStep) : null;
  return (
    <div className="flex min-h-0 flex-1 flex-col">
      {/* The way back, the step menu and the neighbouring steps: a bar that
          stays put unless both bars would cover the fields at high zoom. */}
      <nav
        aria-label={t("flow_step_editor_navigation")}
        className="bg-ax-surface border-ax-border max-lg:short:static phone:justify-between phone:group-has-[[data-phone-page-bar]]/shell:top-14 z-10 flex flex-none flex-wrap items-center gap-x-2 gap-y-1 border-b px-3 py-2 max-lg:sticky max-lg:top-0"
      >
        <Button
          label={t("flow_step_editor_all_steps")}
          variant="ghost"
          size="sm"
          icon={<ArrowLeft aria-hidden="true" className="size-4" />}
          onClick={props.onCancel}
        />
        {navigation && navigation.count > 1 ? (
          <>
            {!phone ? <span aria-hidden="true" className="bg-ax-border-strong h-5 w-px" /> : null}
            <DropdownMenu
              placement="below"
              alignment={phone ? "end" : "start"}
              menuWidth={320}
              presentation="adaptive"
              button={{
                ref: menuButton,
                label:
                  !phone && openStepName
                    ? t("flow_step_editor_position_named", {
                        position: navigation.position,
                        count: navigation.count,
                        step: openStepName
                      })
                    : t("flow_step_editor_position", {
                        position: navigation.position,
                        count: navigation.count
                      }),
                variant: phone ? "secondary" : "ghost",
                size: "sm"
              }}
              items={navigation.steps.map((step) => ({
                id: step.id,
                label: step.label,
                description: step.kind,
                icon: step === current ? <Check aria-hidden="true" /> : undefined,
                endContent:
                  step === current ? (
                    <Text type="supporting" size="sm">
                      {t("flow_step_editor_menu_current")}
                    </Text>
                  ) : step.suggestions > 0 ? (
                    <Token
                      label={t("flow_step_editor_menu_suggestions", { count: step.suggestions })}
                      size="sm"
                      color="yellow"
                    />
                  ) : undefined,
                onClick: () => {
                  if (step !== current) navigation.onGo(step.id);
                }
              }))}
            />
            {!phone ? (
              <span ref={watchArrows} className="ms-auto flex flex-none items-center gap-x-2">
                <IconButton
                  label={
                    navigation.previous
                      ? t("flow_step_editor_previous_named", { step: navigation.previous.name })
                      : t("flow_step_editor_previous")
                  }
                  icon={<ChevronLeft aria-hidden="true" />}
                  variant="ghost"
                  size="sm"
                  isDisabled={!navigation.previous}
                  onClick={() => {
                    const target = navigation.previous;
                    if (target) navigation.onGo(target.id);
                  }}
                />
                <IconButton
                  label={
                    navigation.next
                      ? t("flow_step_editor_next_named", { step: navigation.next.name })
                      : t("flow_step_editor_next")
                  }
                  icon={<ChevronRight aria-hidden="true" />}
                  variant="ghost"
                  size="sm"
                  isDisabled={!navigation.next}
                  onClick={() => {
                    const target = navigation.next;
                    if (target) navigation.onGo(target.id);
                  }}
                />
              </span>
            ) : null}
          </>
        ) : null}
      </nav>
      {/* The knowledge picker and the model list read the flow's space. */}
      <SpaceProvider routeId={props.flow.space_id}>
        <Suspense
          fallback={
            <div className="px-6 py-5">
              <LoadingState label={t("flow_step_editor_loading")} rows={6} />
            </div>
          }
        >
          <StepEditorSession
            key={`${props.flow.id}:${props.stepId}`}
            {...props}
            onGoStep={navigation?.onGo}
          />
        </Suspense>
      </SpaceProvider>
    </div>
  );
}

/** The fields of the step a change of `field` may have fixed. */
function anchorsOf(field: string): FieldAnchor[] {
  return FIELD_ANCHORS.filter((anchor) => anchor === field || anchor.startsWith(`${field}.`));
}

const ASSISTANT_ANCHORS: Record<keyof AssistantConfig, FieldAnchor> = {
  prompt: "prompt",
  completion_model_id: "completion_model",
  completion_model_kwargs: "completion_model_kwargs",
  groups: "knowledge",
  websites: "knowledge",
  integration_knowledge_list: "knowledge",
  attachments: "attachments"
};

/** The editor's label of each field a newer version can change under an edit. */
const FIELD_LABELS: Record<EditableStepField | keyof AssistantConfig, string> = {
  user_description: "flow_step_name",
  input_source: "flow_step_editor_input_source",
  input_type: "flow_step_input_type",
  input_contract: "flows_change_field_input_contract",
  input_bindings: "flow_step_editor_underlag_title",
  input_config: "flow_step_editor_input_title",
  output_mode: "flow_step_output_mode",
  output_type: "flow_step_output_type",
  output_contract: "flow_step_output_contract",
  output_config: "flow_step_editor_output_title",
  output_classification_override: "flow_step_security_classification",
  review_policy: "flow_step_review_policy",
  timeout_seconds: "flow_step_editor_timeout",
  prompt: "flow_step_editor_instruction",
  completion_model_id: "flow_step_editor_model",
  completion_model_kwargs: "flows_change_field_assistant_completion_model_kwargs",
  groups: "knowledge",
  websites: "knowledge",
  integration_knowledge_list: "knowledge",
  attachments: "flow_step_editor_attachments"
};

/**
 * The edited fields a newer version changed too: the saved value moved away
 * from the one the edit started from, and the edit is not that new value.
 */
function conflictsOf<T extends object>(
  bases: Partial<T>,
  edits: Partial<T>,
  saved: T
): (keyof T)[] {
  return (Object.keys(bases) as (keyof T)[]).filter(
    (field) =>
      field in edits &&
      !sameJson(bases[field], saved[field]) &&
      !sameJson(edits[field], saved[field])
  );
}

type Session = {
  flow: FlowPublic;
  saved: StepConfig;
  draft: StepConfig;
  stepOrder: number;
  assistantId: string;
  dirty: boolean;
};

function StepEditorSession({
  flow: propFlow,
  stepId,
  readOnly,
  onSaved,
  onCancel,
  onAskChat,
  suggestionFix,
  suggestionDismissal,
  suggestionRuns = 0,
  anchorRequest = null,
  onUnsavedChange,
  onStepAdded,
  onGoStep
}: Omit<EditorProps, "navigation"> & { onGoStep?: (stepId: string) => void }) {
  const t = useTranslations();
  const announce = useAnnounce();
  const queryClient = useQueryClient();
  const { space } = useSpace();
  const formId = useId();
  const headingId = useId();
  const summaryRef = useRef<HTMLDivElement>(null);

  // The newest flow this editor has seen: the host's, or one it read or saved.
  const [received, setReceived] = useState<FlowPublic | null>(null);
  const latest =
    received && received.draft_revision >= propFlow.draft_revision ? received : propFlow;
  // The revision the edits were made against, held while they change something.
  const [pinned, setPinned] = useState<FlowPublic | null>(null);
  const [stepEdits, setStepEdits] = useState<StepEdits>({});
  const [assistantEdits, setAssistantEdits] = useState<AssistantEdits>({});
  const [contractDrafts, setContractDrafts] = useState<ContractDrafts>({});
  const [hasDocumentSuggestion, setHasDocumentSuggestion] = useState(false);
  const [serverProblems, setServerProblems] = useState<FieldProblems>({});
  const [formProblems, setFormProblems] = useState<string[]>([]);
  const [checked, setChecked] = useState(false);
  const [stale, setStale] = useState(false);
  // How many saves have landed here: the save bar says so until the next edit.
  const [savedCount, setSavedCount] = useState(0);
  // The saved value each edited field started from, to tell when a newer
  // version (the chat, another tab) changed the same field.
  const [stepBases, setStepBases] = useState<StepEdits>({});
  const [assistantBases, setAssistantBases] = useState<AssistantEdits>({});
  // "Lägg till steg före utskicket" opened from here.
  const [adding, setAdding] = useState(false);
  // The form kept mounted across this editor's own add: the revision it
  // moved to, and the key the form had before it.
  const [held, setHeld] = useState<{ revision: number; key: number } | null>(null);
  // The step added from here. Focus goes to it once the dialog has closed and
  // given focus back (its effect runs before this one, the parent's).
  const focusAfterAdd = useRef<string | null>(null);
  useEffect(() => {
    const added = focusAfterAdd.current;
    if (adding || added === null) return;
    focusAfterAdd.current = null;
    (
      document.getElementById(openStepButtonId(formId, added)) ??
      document.getElementById(sendsHeadingId(formId))
    )?.focus();
  }, [adding, formId]);

  const latestStep = findStep(latest, stepId);
  // Files uploaded in this edit go again when it ends without saving them.
  const uploads = useEditorUploads(propFlow, latestStep?.assistant_id ?? "");
  const assistantQuery = useQuery({
    ...flowAssistantQueryOptions(latest.id, latestStep?.assistant_id ?? "", latest.draft_revision),
    enabled: latestStep !== null,
    // The form edits what is saved now, not what the step list read earlier.
    refetchOnMount: "always"
  });
  const savedAssistant: FlowAssistant | null = assistantQuery.data ?? null;
  const assistantSaved = savedAssistant ? assistantConfigOf(savedAssistant) : null;
  const assistantDraft = assistantSaved ? draftAssistant(assistantSaved, assistantEdits) : null;
  const assistantUpdate =
    assistantSaved && assistantDraft
      ? assistantChanges(assistantSaved, assistantDraft, {
          promptDescription: promptDescriptionOf(savedAssistant),
          models: space.completion_models
        })
      : null;
  const invalidContract = Object.values(contractDrafts).some(
    (text) => text !== undefined && parseContract(text) === undefined
  );

  function sessionOf(flow: FlowPublic): Session | null {
    const step = findStep(flow, stepId);
    if (!step) return null;
    const saved = stepConfigOf(step);
    const draft = draftStep(saved, stepEdits);
    return {
      flow,
      saved,
      draft,
      stepOrder: step.step_order,
      assistantId: step.assistant_id,
      dirty:
        stepChanges(saved, draft) !== null ||
        assistantUpdate !== null ||
        (!assistantSaved && Object.keys(assistantEdits).length > 0) ||
        invalidContract
    };
  }

  const pinnedSession = pinned ? sessionOf(pinned) : null;
  const session = pinnedSession?.dirty ? pinnedSession : sessionOf(latest);
  // A requested field gets focus once the form is there: the page opened
  // the step to configure it (a connection the chat pointed at).
  const formReady = session !== null;
  // A field can still be loading (the Word templates are fetched): it is
  // tried each frame for about two seconds.
  useEffect(() => {
    if (!anchorRequest || !formReady) return;
    let tries = 0;
    let frame = 0;
    const attempt = () => {
      if (focusAnchor(formId, anchorRequest.anchor) || ++tries > 120) return;
      frame = requestAnimationFrame(attempt);
    };
    frame = requestAnimationFrame(attempt);
    return () => cancelAnimationFrame(frame);
  }, [anchorRequest, formReady, formId]);
  const newerElsewhere =
    session !== null && session.dirty && session.flow.draft_revision < latest.draft_revision;
  const dirty = session?.dirty ?? false;
  const effectiveReadOnly = readOnly || latest.published_version != null;
  // A save reported before the step was published says nothing once it is editable again.
  const [savedMode, setSavedMode] = useState(effectiveReadOnly);
  if (savedMode !== effectiveReadOnly) {
    setSavedMode(effectiveReadOnly);
    setSavedCount(0);
  }
  // The page publishes only what is saved, so it holds Publicera back while
  // this is true; leaving the step (or saving it) says false again.
  const unsaved = dirty && !effectiveReadOnly;
  useEffect(() => {
    if (!unsaved) return;
    onUnsavedChange?.(true);
    return () => onUnsavedChange?.(false);
  }, [unsaved, onUnsavedChange]);
  const stepPatch = session ? stepChanges(session.saved, session.draft) : null;
  const previewJson = JSON.stringify(
    session && assistantDraft && assistantSaved
      ? classificationPreviewRequest({
          flow: session.flow,
          stepId,
          draft: session.draft,
          assistantId: session.assistantId,
          assistant: assistantDraft,
          savedAssistant: assistantSaved
        })
      : null
  );
  const debouncedPreview = useDebouncedValue(previewJson, 400);
  const previewRequest = JSON.parse(debouncedPreview) as
    Parameters<typeof classificationPreviewQueryOptions>[1] | null;
  const preview = useQuery({
    ...classificationPreviewQueryOptions(latest.id, previewRequest ?? {}),
    enabled: previewRequest !== null && !effectiveReadOnly,
    placeholderData: keepPreviousData
  });
  const classification =
    preview.data?.steps.find((item) => item.step_id === stepId) ??
    preview.data?.steps.find((item) => item.step_order === session?.stepOrder) ??
    null;

  // The session's draft can hold a credential typed in the form, so it is
  // never the mutation's variables (React Query keeps those in its cache).
  const save = useSecretMutation({
    mutationKey: flowKeys.draftWrite(propFlow.id),
    mutationFn: async (current: Session) => {
      const update = buildEditorUpdate({
        flow: current.flow,
        stepId,
        stepPatch: stepChanges(current.saved, current.draft),
        assistantId: current.assistantId,
        assistantUpdate,
        draft: current.draft
      });
      const updated = await updateFlowEditor(current.flow.id, update);
      if (update.assistants?.length) {
        await refreshFlowAssistant(queryClient, updated, current.assistantId);
      }
      return updated;
    },
    onSuccess: (updated) => {
      uploads.keepSaved(updated);
      setReceived(updated);
      setPinned(null);
      setHeld(null);
      setStepEdits({});
      setAssistantEdits({});
      setContractDrafts({});
      setHasDocumentSuggestion(false);
      setStepBases({});
      setAssistantBases({});
      setServerProblems({});
      setFormProblems([]);
      setChecked(false);
      setStale(false);
      setSavedCount((count) => count + 1);
      announce(t("flow_step_editor_saved"));
      onSaved(updated);
    },
    onError: (error, current) => {
      if (isStaleRevision(error)) {
        flushSync(() => setStale(true));
        summaryRef.current?.focus();
        return;
      }
      const problem = describeSaveError(
        error,
        { stepId, stepOrder: current.stepOrder, config: current.draft },
        t
      );
      const message =
        problem.otherStepOrder !== null
          ? t("flow_step_editor_other_step_problem", {
              step: stepLabel(
                problem.otherStepOrder,
                current.flow.steps.find((item) => item.step_order === problem.otherStepOrder)
                  ?.user_description,
                t
              ),
              message: problem.message
            })
          : problem.message;
      if (problem.anchor) {
        const anchor = problem.anchor;
        flushSync(() => {
          setServerProblems({ [anchor]: message });
          setFormProblems([]);
        });
        if (!focusAnchor(formId, anchor)) summaryRef.current?.focus();
      } else {
        flushSync(() => {
          setServerProblems({});
          setFormProblems([message]);
        });
        summaryRef.current?.focus();
      }
    }
  });

  const reload = useMutation({
    mutationFn: async () => {
      const fresh = await getFlow(latest.id);
      const step = findStep(fresh, stepId);
      if (step) await refreshFlowAssistant(queryClient, fresh, step.assistant_id);
      return fresh;
    },
    onSuccess: (fresh) => {
      // The page takes it as it takes a save, so the form and the page are on one version again.
      storeFlow(queryClient, fresh);
      setReceived(fresh);
      setPinned(fresh);
      setHeld(null);
      setStale(false);
      setServerProblems({});
      setFormProblems([]);
      announce(t("flow_step_editor_reloaded"));
    }
  });

  // --- Loading and missing states -------------------------------------------------

  // A published step is read from the newest flow, which may no longer hold it.
  if (!session || (effectiveReadOnly && !latestStep)) {
    return (
      <div className="flex flex-col gap-4 px-6 py-5">
        <Banner
          role="alert"
          status="warning"
          title={t("flow_step_editor_step_missing")}
          collapsible={false}
        />
        <div>
          <Button label={t("close")} onClick={onCancel} />
        </div>
      </div>
    );
  }
  if (assistantQuery.isPending) {
    return (
      <div className="px-6 py-5">
        <LoadingState label={t("flow_step_editor_loading")} rows={6} />
      </div>
    );
  }
  if (assistantQuery.isError || !assistantDraft || !savedAssistant) {
    return (
      <div className="px-6 py-5">
        <ListError
          error={assistantQuery.error}
          onRetry={() => void assistantQuery.refetch()}
          title={t("flow_step_editor_assistant_failed")}
        />
      </div>
    );
  }

  const { draft, stepOrder, flow } = session;
  const untouchedSuggestion =
    hasDocumentSuggestion &&
    contractDrafts.output_contract === undefined &&
    sameJson(draft.output_contract, NEW_DOCUMENT_CONTRACT);
  const canToggleDocumentContract =
    untouchedSuggestion ||
    (draft.output_contract === null && !contractDrafts.output_contract?.trim());
  // A single-call schema can have fields with the same names as the reader's.
  const cleanedContract =
    readsOneFileAtATime(session.saved.input_config) || hasDocumentSuggestion
      ? withoutDocumentSources(draft)
      : null;
  const sourceNotice =
    cleanedContract &&
    (contractDrafts.output_contract === undefined ||
      parseContract(contractDrafts.output_contract) !== undefined);

  function toggleDocumentContract(perSource: boolean) {
    setHasDocumentSuggestion(perSource);
    setContractDrafts((drafts) => ({ ...drafts, output_contract: undefined }));
    changeStep({
      ...draft,
      output_contract: perSource ? NEW_DOCUMENT_CONTRACT : null,
      input_config: withRuntimeInput(draft.input_config, draft.input_type, {
        executionMode: perSource ? "per_source" : "single_call"
      })
    });
    if (perSource) announce(t("flow_step_editor_documents_created"));
  }
  const usesModel = stepUsesModel(draft);
  // The step that sends the run's result reads nothing and calls no model:
  // it shows what is sent and to whom.
  const sendsResult = sendsRunResult(draft);
  // An add before the step that sends moves it and every later step down one
  // place. The core renumbers what is saved, not edits waiting here, so any
  // edit holding a reference waits for a save first. Every reference the core
  // reads opens with `{{`, and JSON keeps braces as they are, so this needs no
  // reference grammar; it also holds back references that would not move.
  // Edits put back to what is saved leave `stepEdits`.
  const addBlocked = sendsResult && JSON.stringify(stepEdits).includes("{{");
  const isLast = isLastStep(flow, { step_order: stepOrder });
  const currentStep = { ...draft, step_order: stepOrder };
  const groups = variableGroups({ flow, stepOrder, currentStep });
  // Only the AI instruction runs once per section, so only it reads the section's number.
  const promptGroups = variableGroups({
    flow,
    stepOrder,
    currentStep,
    sectionVariables: readTextProcessingMode(draft.input_config) === "process_each_section"
  });
  const wholeValueGroups = variableGroups({
    flow,
    stepOrder,
    currentStep,
    wholeValue: true
  });

  // --- Edits ------------------------------------------------------------------------

  function pin() {
    if (!pinned || !pinnedSession?.dirty) setPinned(flow);
  }

  // Remounted per saved revision, so local states (a secret being replaced)
  // start over after a save or a reload; this editor's own add keeps them.
  const formKey = held?.revision === flow.draft_revision ? held.key : flow.draft_revision;

  /**
   * A step added from here, right before this step. The edits move onto the flow the
   * core answered only when the add was fenced on the revision they sit on
   * and left this step as saved: the next save is then fenced on the new
   * revision and sends only the edits. Any other newer revision (another
   * tab, the chat) keeps the banner and its conflict check.
   */
  function stepAdded(updated: FlowPublic, sentRevision: number, addedStepId: string | null) {
    const before = findStep(flow, stepId);
    const after = findStep(updated, stepId);
    const own =
      sentRevision === flow.draft_revision &&
      before !== null &&
      after !== null &&
      EDITABLE_STEP_FIELDS.every((field) =>
        sameStepField(field, stepConfigOf(before)[field], stepConfigOf(after)[field])
      );
    setReceived(updated);
    if (own) {
      setPinned(updated);
      setHeld({ revision: updated.draft_revision, key: formKey });
    }
    focusAfterAdd.current = addedStepId ?? "";
    onStepAdded?.(updated);
  }

  function changeStep(next: StepConfig) {
    if (!session) return;
    pin();
    const current = session.draft;
    // Disabling uploads or replacing their source also withdraws an untouched suggestion.
    if (
      untouchedSuggestion &&
      !readRuntimeInput(next.input_config).enabled &&
      sameJson(current.output_contract, next.output_contract)
    ) {
      setHasDocumentSuggestion(false);
      next = {
        ...next,
        output_contract: null,
        input_config: withRuntimeInput(next.input_config, next.input_type, {
          executionMode: "single_call"
        })
      };
    }
    const changed = EDITABLE_STEP_FIELDS.filter((field) => !sameJson(current[field], next[field]));
    if (changed.length === 0) return;
    const saved = session.saved;
    // A field changed back to its saved value is no edit: the form follows a
    // newer version of it again, and a save leaves it out.
    const reverted = new Set(
      changed.filter((field) => sameStepField(field, saved[field], next[field]))
    );
    // Deleting text before a paste does not withdraw a suggestion.
    if (next.output_contract && reverted.has("output_contract")) setHasDocumentSuggestion(false);
    const edited = changed.filter((field) => !reverted.has(field));
    const withoutReverted = (values: StepEdits) =>
      Object.fromEntries(
        Object.entries(values).filter(([field]) => !reverted.has(field as keyof StepConfig))
      ) as StepEdits;
    setStepBases((bases) =>
      withoutReverted({
        ...Object.fromEntries(edited.map((field) => [field, saved[field]])),
        ...bases
      })
    );
    setStepEdits((edits) =>
      withoutReverted({
        ...edits,
        ...Object.fromEntries(edited.map((field) => [field, next[field]]))
      })
    );
    setServerProblems((problems) => {
      const cleared = new Set(changed.flatMap(anchorsOf));
      return Object.fromEntries(
        Object.entries(problems).filter(([anchor]) => !cleared.has(anchor as FieldAnchor))
      );
    });
  }

  function changeAssistant(change: Partial<AssistantConfig>) {
    pin();
    const saved = assistantSaved;
    if (saved) {
      setAssistantBases((bases) => ({
        ...Object.fromEntries(
          (Object.keys(change) as (keyof AssistantConfig)[]).map((field) => [field, saved[field]])
        ),
        ...bases
      }));
    }
    setAssistantEdits((edits) => ({ ...edits, ...change }));
    setServerProblems((problems) => {
      const cleared = new Set(
        (Object.keys(change) as (keyof AssistantConfig)[]).map((field) => ASSISTANT_ANCHORS[field])
      );
      return Object.fromEntries(
        Object.entries(problems).filter(([anchor]) => !cleared.has(anchor as FieldAnchor))
      );
    });
  }

  // --- A newer version under the edits -----------------------------------------------

  // Shown while the edits sit on a version that changed the same fields; the
  // newer-version banner covers the time before "Ladda om".
  const stepConflicts = newerElsewhere ? [] : conflictsOf(stepBases, stepEdits, session.saved);
  const assistantConflicts =
    newerElsewhere || !assistantSaved
      ? []
      : conflictsOf(assistantBases, assistantEdits, assistantSaved);
  const conflictFields = [
    ...new Set([...stepConflicts, ...assistantConflicts].map((field) => t(FIELD_LABELS[field])))
  ];

  /** The person keeps their values: the newer ones become what the edits start from. */
  function keepMine() {
    const savedStep = session?.saved;
    const savedAssistant = assistantSaved;
    // The banner and its buttons go: focus waits where the banner was.
    flushSync(() => {
      if (savedStep) {
        setStepBases((bases) => ({
          ...bases,
          ...Object.fromEntries(stepConflicts.map((field) => [field, savedStep[field]]))
        }));
      }
      if (savedAssistant) {
        setAssistantBases((bases) => ({
          ...bases,
          ...Object.fromEntries(assistantConflicts.map((field) => [field, savedAssistant[field]]))
        }));
      }
    });
    summaryRef.current?.focus();
    announce(t("flow_step_editor_conflict_kept"));
  }

  /** The person takes the newer values: their edits of those fields go. */
  function takeTheirs() {
    const drop = <T extends object>(record: T, fields: readonly PropertyKey[]) =>
      Object.fromEntries(Object.entries(record).filter(([field]) => !fields.includes(field))) as T;
    flushSync(() => {
      setStepEdits((edits) => drop(edits, stepConflicts));
      setStepBases((bases) => drop(bases, stepConflicts));
      // The contract fields show their typed text first: it goes with the edit.
      setContractDrafts((drafts) => drop(drafts, stepConflicts));
      if (stepConflicts.includes("output_contract")) setHasDocumentSuggestion(false);
      setAssistantEdits((edits) => drop(edits, assistantConflicts));
      setAssistantBases((bases) => drop(bases, assistantConflicts));
    });
    summaryRef.current?.focus();
    announce(t("flow_step_editor_conflict_taken"));
  }

  // --- Checks before a save -----------------------------------------------------------

  function localProblems(current: StepConfig): FieldProblems {
    const problems: FieldProblems = {};
    const name = current.user_description?.trim() ?? "";
    if (!name) problems.user_description = t("flow_step_editor_name_required");
    else if (name.length > 200) problems.user_description = t("flow_step_editor_name_too_long");
    else if (stepNameTaken(flow, name, stepId)) {
      problems.user_description = t("flow_step_editor_name_taken");
    }
    if (current.input_source === "http_get") {
      const problem = httpUrlProblemKey(readHttpConfig(current.input_config, "input").url, false);
      if (problem) problems["input_config.http"] = t(problem);
    }
    if (current.output_mode === "http_post") {
      const http = readHttpConfig(current.output_config, "output");
      // A body that sends the run's result holds the core's own address rule.
      const problem = httpUrlProblemKey(http.url, http.body.mode === "run_result");
      if (problem) problems["output_config.http"] = t(problem);
      if (http.body.mode === "run_result") {
        const part = contentTypeHeaderPart(http);
        if (part) {
          problems[httpAnchor("output_config.http", part)] = t(
            "flow_step_editor_http_run_result_content_type"
          );
        }
      }
    }
    // A stale value on a step that cannot be delivered is not shown, and the core drops it.
    const deliverable = stepCanBeDeliverable(current)
      ? readDeliverable(current.output_config)
      : null;
    if (deliverable) {
      // In characters (code points), as the core counts them.
      if (!deliverable.label.trim()) {
        problems["output_config.deliverable.label"] = t(
          "flow_step_editor_deliverable_label_required"
        );
      } else if (Array.from(deliverable.label).length > DELIVERABLE_LABEL_MAX) {
        problems["output_config.deliverable.label"] = t(
          "flow_step_editor_deliverable_label_too_long",
          { max: DELIVERABLE_LABEL_MAX }
        );
      } else if (deliverable.label.includes("{{") || deliverable.label.includes("}}")) {
        // A second copy of the core's rule (flow_validators.py, the label is shown as
        // written and never filled in), so the field says it before the core refuses it on save.
        // The test with the core's own labels keeps the two alike.
        problems["output_config.deliverable.label"] = t(
          "flow_step_editor_deliverable_label_braces",
          { open: "{{", close: "}}" }
        );
      }
      if (Array.from(deliverable.file_name ?? "").length > DELIVERABLE_FILE_NAME_MAX) {
        problems["output_config.deliverable.file_name"] = t(
          "flow_step_editor_deliverable_file_name_too_long",
          { max: DELIVERABLE_FILE_NAME_MAX }
        );
      }
    }
    if (current.input_source === "tool" && readToolConfig(current.input_config) === null) {
      problems["input_config.tool"] = t("flow_step_editor_tool_required");
    }
    const uploads = readRuntimeInput(current.input_config);
    if (uploads.enabled && uploads.executionMode === "per_source") {
      const issue = perSourceProblem(current, uploads);
      if (issue) problems["input_config.runtime_input"] = t(`flow_step_editor_per_source_${issue}`);
    }
    if (cleanedContract) problems.output_contract = t("flow_step_editor_sources_required_change");
    for (const field of ["input_contract", "output_contract"] as const) {
      const text = contractDrafts[field];
      if (text !== undefined && parseContract(text) === undefined) {
        problems[field] = t("flow_step_editor_contract_invalid");
      }
    }
    return problems;
  }

  const shownProblems: FieldProblems = {
    ...serverProblems,
    ...(checked ? localProblems(draft) : {})
  };

  function submit(event: React.SubmitEvent<HTMLFormElement>) {
    event.preventDefault();
    // A dialog's own form (the Prompt Guide's answer box) submits up the React
    // tree through its portal too; only this form saves the step.
    if (event.target !== event.currentTarget) return;
    if (!session || save.isPending || effectiveReadOnly) return;
    // Spaces typed into the result's names are tidied as the save sends them.
    const output_config = withTidyDeliverable(
      session.draft.output_config
    ) as StepConfig["output_config"];
    const current =
      output_config === session.draft.output_config
        ? session
        : { ...session, draft: { ...session.draft, output_config } };
    if (current !== session) changeStep(current.draft);
    const problems = localProblems(current.draft);
    const first = FIELD_ANCHORS.find((anchor) => problems[anchor]);
    if (first) {
      flushSync(() => setChecked(true));
      if (!focusAnchor(formId, first)) summaryRef.current?.focus();
      return;
    }
    if (!session.dirty) {
      announce(t("flow_step_editor_nothing_to_save"));
      return;
    }
    setFormProblems([]);
    save.mutate(current);
  }

  const changeCount =
    (stepPatch ? Object.keys(stepPatch).length : 0) +
    (assistantUpdate ? Object.keys(assistantUpdate).length : 0);
  // The read view and the form head the step the same way, each from its own source.
  function headerOf(view: {
    flow: FlowPublic;
    stepOrder: number;
    step: StepConfig;
    assistant: AssistantConfig;
  }) {
    return (
      <header className="flex flex-col gap-3">
        {/* The bar above says "Steg 2 av 5", and Källa and Vad steget gör are rows below. */}
        <Heading level={2} id={headingId}>
          {view.step.user_description?.trim() || t("flow_step_editor_unnamed")}
        </Heading>
        {sendsRunResult(view.step) ? (
          <Text type="supporting" size="sm" as="p" display="block" className="m-0 max-w-prose">
            {t("flow_step_editor_run_result_description")}
          </Text>
        ) : (
          <StepRequestPreviewButton
            flow={view.flow}
            stepOrder={view.stepOrder}
            draft={view.step}
            assistant={view.assistant}
          />
        )}
      </header>
    );
  }

  if (effectiveReadOnly && latestStep && assistantSaved) {
    // What is published, never the form's edits: they stay pinned and come
    // back if the flow is unpublished again.
    const saved = {
      flow: latest,
      stepOrder: latestStep.step_order,
      step: stepConfigOf(latestStep)
    };
    return (
      <section aria-labelledby={headingId} className="flex flex-col gap-6 px-6 py-5">
        {headerOf({ ...saved, assistant: assistantSaved })}
        {latest.published_version != null && !readOnly && (
          <Banner status="info" title={t("flow_step_editor_published")} collapsible={false} />
        )}
        <StepReadOnly {...saved} assistant={assistantSaved} />
        <div>
          <Button label={t("close")} onClick={onCancel} />
        </div>
      </section>
    );
  }

  const header = headerOf({ flow, stepOrder, step: draft, assistant: assistantDraft });

  return (
    <section aria-labelledby={headingId} className="flex min-h-0 flex-1 flex-col">
      {/* The step scrolls on its own between the bar above and the save bar
          below from lg. On narrow screens the page scrolls, including its
          bars when the viewport is too short to fit a field between them. */}
      <form
        id={formId}
        noValidate
        onSubmit={submit}
        // Tab and focus() scroll a field into view clear of both bars (WCAG 2.4.11).
        className="flex min-h-0 flex-1 flex-col gap-6 px-6 py-5 lg:overflow-y-auto [&_:is(input,textarea,button,[tabindex])]:scroll-mt-16 [&_:is(input,textarea,button,[tabindex])]:scroll-mb-28"
      >
        {header}

        {/* The saved draft's suggestions, as the draft check shows them. */}
        <StepSuggestions
          flow={latest}
          stepId={stepId}
          runs={suggestionRuns}
          onAskChat={onAskChat}
          fix={suggestionFix}
          dismissal={suggestionDismissal}
          fixBlocked={dirty}
          rescueTarget={() => summaryRef.current}
        />

        <div
          ref={summaryRef}
          tabIndex={-1}
          className="focus-visible:outline-ring flex flex-col gap-3 focus-visible:outline-2 focus-visible:outline-offset-2"
        >
          {stale && (
            <Banner
              role="alert"
              status="error"
              title={t("flow_step_editor_stale_title")}
              description={t("flow_step_editor_stale_description")}
              collapsible={false}
              endContent={
                <Button
                  label={t("flow_step_editor_reload")}
                  size="sm"
                  isLoading={reload.isPending}
                  isInterruptible
                  onClick={() => {
                    if (!reload.isPending) reload.mutate();
                  }}
                />
              }
            />
          )}
          {reload.isError && (
            <Banner
              role="alert"
              status="error"
              title={t("flow_step_editor_reload_failed")}
              collapsible={false}
            />
          )}
          {newerElsewhere && !stale && (
            <Banner
              status="info"
              title={t("flow_step_editor_newer_title")}
              description={t("flow_step_editor_newer_description")}
              collapsible={false}
              endContent={
                <Button
                  label={t("flow_step_editor_reload")}
                  size="sm"
                  onClick={() => {
                    setPinned(latest);
                    void refreshFlowAssistant(queryClient, latest, session.assistantId);
                  }}
                />
              }
            />
          )}
          {conflictFields.length > 0 && (
            <Banner
              role="alert"
              status="warning"
              title={t("flow_step_editor_conflict_title", {
                fields: conflictFields.join(", ")
              })}
              description={t("flow_step_editor_conflict_description")}
              collapsible={false}
              endContent={
                <div className="flex flex-wrap gap-2">
                  <Button
                    label={t("flow_step_editor_conflict_keep_mine")}
                    size="sm"
                    onClick={keepMine}
                  />
                  <Button
                    label={t("flow_step_editor_conflict_take_theirs")}
                    size="sm"
                    onClick={takeTheirs}
                  />
                </div>
              }
            />
          )}
          {formProblems.length > 0 && (
            <Banner
              role="alert"
              status="error"
              title={t("flow_step_editor_save_refused")}
              description={formProblems.join(" ")}
              collapsible={false}
            />
          )}
          {checked && Object.keys(localProblems(draft)).length > 0 && (
            <Banner
              role="alert"
              status="error"
              title={t("flow_step_editor_fix_fields", {
                count: Object.keys(localProblems(draft)).length
              })}
              collapsible={false}
            />
          )}
        </div>

        <RecordUploadProvider value={uploads.record}>
          <TemplateScope value={{ flow, stepOrder }}>
            <div key={formKey} className="flex flex-col gap-6">
              <Anchor formId={formId} anchor="user_description">
                <TextInput
                  label={t("flow_step_name")}
                  description={t("flow_step_editor_name_description")}
                  value={draft.user_description ?? ""}
                  onChange={(value) => changeStep({ ...draft, user_description: value || null })}
                  isRequired
                  autoComplete="off"
                  status={problemStatus(shownProblems.user_description)}
                />
              </Anchor>

              {usesModel && (
                <StepAiSection
                  formId={formId}
                  sectionId={`${formId}-ai`}
                  draft={draft}
                  assistant={assistantDraft}
                  savedAssistant={savedAssistant}
                  onAssistantChange={changeAssistant}
                  onStepChange={changeStep}
                  problems={shownProblems}
                  groups={promptGroups}
                  classification={classification}
                />
              )}

              {sendsResult ? (
                <StepRunResultSections
                  formId={formId}
                  flow={flow}
                  stepId={stepId}
                  stepOrder={stepOrder}
                  draft={draft}
                  onChange={changeStep}
                  problems={shownProblems}
                  onGoStep={onGoStep}
                  onAddStepBefore={onStepAdded ? () => setAdding(true) : undefined}
                  addBlocked={addBlocked}
                  olderVersion={newerElsewhere}
                />
              ) : (
                <>
                  <StepInputSection
                    formId={formId}
                    sectionId={`${formId}-input`}
                    uploadAdvice={optionalUploadAdvice(
                      draft,
                      assistantDraft.prompt,
                      flow,
                      stepOrder
                    )}
                    flow={flow}
                    stepId={stepId}
                    stepOrder={stepOrder}
                    draft={draft}
                    onChange={changeStep}
                    onToggleDocumentContract={
                      canToggleDocumentContract ? toggleDocumentContract : undefined
                    }
                    problems={shownProblems}
                    groups={groups}
                    toolGroups={wholeValueGroups}
                    showUnderlag={
                      draft.output_mode !== "transcribe_only" &&
                      draft.output_mode !== "template_fill"
                    }
                  />

                  {sourceNotice && (
                    <Banner
                      status="warning"
                      title={t("flow_step_editor_sources_title")}
                      description={t("flow_step_editor_sources_required_change")}
                      collapsible={false}
                      endContent={
                        <Button
                          label={t("flow_step_editor_sources_remove")}
                          size="sm"
                          onClick={() => {
                            flushSync(() => {
                              setContractDrafts((drafts) => ({
                                ...drafts,
                                output_contract: undefined
                              }));
                              changeStep({ ...draft, output_contract: cleanedContract });
                              setHasDocumentSuggestion(false);
                            });
                            focusAnchor(formId, "output_contract");
                            announce(t("flow_step_editor_sources_removed"));
                          }}
                        />
                      }
                    />
                  )}

                  <StepOutputSection
                    formId={formId}
                    sectionId={`${formId}-output`}
                    flow={flow}
                    stepId={stepId}
                    stepOrder={stepOrder}
                    draft={draft}
                    isLast={isLast}
                    onChange={changeStep}
                    problems={shownProblems}
                    groups={groups}
                    onContractProposed={(contract) => {
                      // The advanced section shows the accepted contract, not text typed before it.
                      setContractDrafts((drafts) => ({ ...drafts, output_contract: undefined }));
                      changeStep({ ...draft, output_contract: contract });
                      announce(t("flow_editor_tools_contract_example_accepted"));
                    }}
                  />

                  {stepCanBeDeliverable(draft) && (
                    <StepDeliverySection
                      formId={formId}
                      sectionId={`${formId}-delivery`}
                      flow={flow}
                      stepId={stepId}
                      draft={draft}
                      groups={groups}
                      onChange={changeStep}
                      problems={shownProblems}
                      dirty={dirty}
                      olderVersion={newerElsewhere}
                      onGoStep={onGoStep}
                    />
                  )}
                </>
              )}

              <StepControlSection
                formId={formId}
                sectionId={`${formId}-control`}
                hasReview={!sendsResult}
                draft={draft}
                onChange={changeStep}
                problems={shownProblems}
                preview={{
                  data: classification,
                  isPending: preview.isPending && previewRequest !== null,
                  error: preview.isError ? preview.error : null
                }}
              />

              {!sendsResult && (
                <StepAdvancedSection
                  formId={formId}
                  sectionId={`${formId}-advanced`}
                  draft={draft}
                  onChange={changeStep}
                  drafts={contractDrafts}
                  onDraftsChange={(next) => {
                    pin();
                    setContractDrafts(next);
                  }}
                  problems={shownProblems}
                />
              )}
            </div>
          </TemplateScope>
        </RecordUploadProvider>
      </form>

      {/* Docked under the step: what is unsaved, and the way out. "Spara
          steget" stands out only while there is something to save. */}
      <div
        data-clear-of-toasts
        className="bg-ax-sunken border-ax-border-strong max-lg:short:static z-10 flex flex-none flex-wrap items-center gap-x-3 gap-y-2 border-t px-6 py-3 max-lg:sticky max-lg:bottom-0"
      >
        <div className="flex min-w-0 flex-1 basis-48 items-center gap-2 text-sm">
          {save.isPending ? (
            <Text type="supporting" size="sm">
              {t("flow_step_editor_saving")}
            </Text>
          ) : dirty ? (
            <StatusLabel
              status="warning"
              label={t("flow_step_editor_changes", { count: Math.max(changeCount, 1) })}
              className="text-ax-text font-medium"
            />
          ) : savedCount > 0 ? (
            <>
              <SuccessMark size="sm" replayKey={savedCount} />
              <span className="text-ax-success font-medium">{t("flow_step_editor_saved")}</span>
            </>
          ) : (
            <Text type="supporting" size="sm">
              {t("flow_step_editor_no_changes")}
            </Text>
          )}
        </div>
        {/* One group: "Spara steget" stays beside the way out when the bar wraps. */}
        <div className="ms-auto flex flex-none items-center gap-3">
          <Button label={dirty ? t("cancel") : t("close")} onClick={onCancel} />
          <Button
            type="submit"
            form={formId}
            variant={dirty ? "primary" : "secondary"}
            label={t("flow_step_editor_save")}
            isLoading={save.isPending}
            isInterruptible
          />
        </div>
      </div>

      {onStepAdded && (
        // On the flow the edits sit on: its revision fences the add. By this
        // step's id, so an add tried again on a draft read anew still lands right before it.
        <AddStepDialog
          flow={flow}
          position={{ before: stepId }}
          open={adding}
          onOpenChange={setAdding}
          onSaved={stepAdded}
        />
      )}

      {/* "Avbryt" on the save bar and every other way out ask the same: leave the step's edits. */}
      <LeaveConfirmation
        active={unsaved}
        onLeave={uploads.release}
        title={t("flow_step_editor_discard_title")}
        description={t("flow_step_editor_discard_description", {
          count: Math.max(changeCount, 1)
        })}
        confirmLabel={t("flow_step_editor_discard")}
        cancelLabel={t("flow_step_editor_keep_editing")}
      />
    </section>
  );
}
