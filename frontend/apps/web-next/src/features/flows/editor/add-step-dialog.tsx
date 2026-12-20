import { Banner } from "@astryxdesign/core/Banner";
import { Button } from "@astryxdesign/core/Button";
import { Dialog, DialogHeader } from "@/components/astryx/dialog";
import { HStack } from "@astryxdesign/core/HStack";
import { useAnnounce, useMediaQuery } from "@astryxdesign/core/hooks";
import { Layout, LayoutContent, LayoutFooter, LayoutHeader } from "@astryxdesign/core/Layout";
import { List, ListItem } from "@astryxdesign/core/List";
import { RadioList, RadioListItem } from "@astryxdesign/core/RadioList";
import { Text } from "@astryxdesign/core/Text";
import { useMutation, useQuery } from "@tanstack/react-query";
import { Search } from "lucide-react";
import { useTranslations } from "use-intl";
import { useCallback, useEffect, useRef, useState } from "react";
import { flushSync } from "react-dom";
import { Collapsible } from "@/components/astryx/collapsible";
import { TextInput } from "@/components/astryx/text-input";
import {
  blockingError,
  ListError,
  QueryStateBoundary,
  type QueryLike
} from "@/components/composites/query-state";
import { useSpace } from "@/features/spaces/use-space";
import { useFocusRescue } from "@/lib/focus-rescue";
import { flowKeys } from "../flows-api";
import { usePhoneScreen } from "@/lib/hooks/use-media-match";
import {
  getFlow,
  insertionKindsQueryOptions,
  toolOptionsQueryOptions,
  updateFlowEditor
} from "./editor-api";
import { problemStatus } from "./editor-fields";
import { describeSaveError, isStaleRevision } from "./field-problems";
import { httpUrlProblemKey, sendsRunResult } from "./step-configs";
import {
  kindOption,
  kindRefusalText,
  newStepUpdate,
  uniqueStepName,
  type DocumentFormat,
  type StepKindOption,
  type StepKindPlace
} from "./step-kinds";
import { stepLabel } from "./step-labels";
import {
  STEP_TASKS,
  recommendedTaskIds,
  searchedFormat,
  taskFits,
  taskFlow,
  taskMatches,
  taskNameMatches,
  taskStepName,
  type StepTask
} from "./step-tasks";
import { ToolSelector, toolKey } from "./step-tool-fields";
import type { FlowPublic, FlowStep } from "./step-types";

type Field = "url" | "tool";
type Problems = Partial<Record<Field, string>>;
type Row = { task: StepTask; option: StepKindOption };

/** The kinds the author gives an address before adding. */
function asksForUrl(kind: StepKindOption["kind"]): boolean {
  return kind === "fetch_http" || kind === "send_http" || kind === "send_run_result";
}

/** Rows as cards: a calm border, the chosen one tinted, 44 px on touch. */
const ROW =
  "rounded-ax-element border border-ax-border px-3 py-2 hover:bg-ax-hover " +
  "data-[selected=selected]:border-ax-accent data-[selected=selected]:bg-ax-accent-muted";
/** "Tomt steg" is the quiet last row: the same row, dashed. */
const BLANK_ROW = `${ROW} border-dashed`;
const GROUP = "[&_.astryx-radio-list>div]:gap-1.5";

/**
 * The picker inside the dialog. Tasks are offered where the core allows their
 * kind (`kinds`, the core's answer for the place); the others fold into one
 * line that says why. It mounts anew each time the dialog closes, so it opens
 * on the first recommended task; its header stays mounted while the dialog is
 * closed, because the dialog takes its name from the title it finds on open.
 */
function AddStepPicker({
  open,
  flow,
  position: place,
  kinds,
  personal,
  pending,
  onCancel,
  onClose,
  onSaved,
  onPendingChange,
  onReloaded
}: {
  open: boolean;
  flow: FlowPublic;
  /** Null: the step it was to go before is no longer in `flow`. */
  position: number | null;
  kinds: QueryLike<StepKindPlace>;
  /** A personal space has no tools for a flow: the tool step folds with that reason. */
  personal: boolean;
  pending: boolean;
  onCancel: () => void;
  onClose: () => void;
  onSaved: (flow: FlowPublic, sentRevision: number, addedStepId: string | null) => void;
  onPendingChange: (pending: boolean) => void;
  onReloaded: (flow: FlowPublic) => void;
}) {
  const t = useTranslations();
  const text = (key: string) => t(key);
  const announce = useAnnounce();
  const short = useMediaQuery("(height < 30rem)");
  const [query, setQuery] = useState("");
  const [chosenId, setChosenId] = useState<string | null>(null);
  const [chosenFormat, setChosenFormat] = useState<DocumentFormat | null>(null);
  const [url, setUrl] = useState("");
  const [toolId, setToolId] = useState<string | null>(null);
  const [problems, setProblems] = useState<Problems>({});
  const [formProblem, setFormProblem] = useState<{ message: string; stale: boolean } | null>(null);
  const listRef = useRef<HTMLDivElement>(null);
  const urlRef = useRef<HTMLInputElement>(null);
  const toolRef = useRef<HTMLDivElement>(null);
  const rescue = useFocusRescue();
  const toolControl = useCallback(
    () => toolRef.current?.querySelector<HTMLElement>("button, [role=combobox]") ?? null,
    []
  );
  // The picker and Retry can replace one another even on a background refresh.
  const trackToolField = useCallback(
    (field: HTMLDivElement | null) => {
      if (!field) return;
      toolRef.current = field;
      return () => {
        toolRef.current = null;
        if (field.contains(document.activeElement)) rescue(toolControl);
      };
    },
    [rescue, toolControl]
  );
  const summaryRef = useRef<HTMLDivElement>(null);
  const searchRef = useRef<HTMLInputElement>(null);
  // Each open starts afresh. The picker stays mounted: a remounted dialog
  // header would take focus from the search for its title again.
  const [wasOpen, setWasOpen] = useState(open);
  if (open !== wasOpen) {
    setWasOpen(open);
    if (open) {
      setQuery("");
      setChosenId(null);
      setChosenFormat(null);
      setUrl("");
      setToolId(null);
      setProblems({});
      setFormProblem(null);
    }
  }

  const gone = place === null;
  const position = place ?? flow.steps.length + 1;
  const ordered = [...flow.steps].sort((left, right) => left.step_order - right.step_order);
  const before = position > 1 ? (ordered[position - 2] ?? null) : null;
  const rows: Row[] = STEP_TASKS.flatMap((task) => {
    const option = kindOption(kinds.data, task.kind);
    if (!option || !taskFits(task, option)) return [];
    // The core allows it here and refuses it at publish (`space_is_personal`): say so now.
    return [
      { task, option: personal && option.kind === "tool" ? { ...option, allowed: false } : option }
    ];
  });
  const searched = query.trim();
  const matches = rows.filter((row) => taskMatches(row.task, query, text));
  // A search is one ranked list: rows whose name has the words first ("skicka" finds
  // "Skicka körningens resultat" before a row that only mentions sending).
  const found = searched
    ? [
        ...matches.filter((row) => taskNameMatches(row.task, query, text)),
        ...matches.filter((row) => !taskNameMatches(row.task, query, text))
      ]
    : matches;
  const allowed = found.filter((row) => row.option.allowed);
  const refused = found.filter((row) => !row.option.allowed);
  const recommendedIds = searched ? [] : recommendedTaskIds(before ? before.output_type : null);
  const recommended = allowed.filter((row) => recommendedIds.includes(row.task.id));
  const more = allowed.filter((row) => !recommendedIds.includes(row.task.id));
  const selected =
    allowed.find((row) => row.task.id === chosenId) ?? recommended[0] ?? more[0] ?? null;
  const format = chosenFormat ?? searchedFormat(query);
  const kind = selected?.option.kind;
  const tools = useQuery({
    ...toolOptionsQueryOptions(flow.id),
    enabled: open && kind === "tool"
  });
  const items = tools.isSuccess ? tools.data.items : [];
  const toolsFailed = blockingError(tools) || tools.isError;
  const canChooseTool = items.some((item) => !item.refusal);
  const toolHint =
    tools.isSuccess && !canChooseTool
      ? t(items.length ? "flow_step_editor_tools_refused" : "flow_step_editor_tools_none")
      : undefined;
  const tool = items.find((item) => toolKey(item) === toolId);
  const rowName = (task: StepTask) => t(`flow_add_step_${task.id}`);
  const stepName = (task: StepTask) => uniqueStepName(flow, t(taskStepName(task)));

  function refusalReason({ option }: Row) {
    if (personal && option.kind === "tool") return t("flow_step_editor_tools_personal");
    return option.refusals[0]
      ? kindRefusalText(option.refusals[0], position, flow, t)
      : t("flow_step_editor_kind_block_refused");
  }

  const nothingFound = searched
    ? t("flow_add_step_no_results", { query: searched })
    : t("flow_add_step_none_allowed");
  function describeSearch() {
    if (!kinds.data) return null;
    if (!selected) return searched && refused[0] ? refusalReason(refused[0]) : nothingFound;
    if (!searched) return null;
    if (kind === "tool" && (!tool || tool.refusal)) {
      // Loading and failure announce themselves. Enter cannot add this step yet.
      if (!tools.isSuccess) return null;
      return toolHint ?? t("flow_step_editor_tool_required");
    }
    return t("flow_add_step_search_result", {
      count: allowed.length,
      name: rowName(selected.task)
    });
  }
  const searchResult = describeSearch();
  const announcedSearch = useRef(false);
  useEffect(() => {
    if (searchResult) {
      announce(searchResult);
      announcedSearch.current = true;
    } else if (announcedSearch.current && !searched) {
      announce("");
      announcedSearch.current = false;
    }
  }, [announce, searchResult, searched]);

  // A choice can add a field to the footer (the receiver's address), which shrinks the list: the
  // chosen row is brought back into view once the footer has laid out, never left under it
  // (WCAG 2.4.11).
  useEffect(() => {
    if (!chosenId) return;
    listRef.current
      ?.querySelector<HTMLElement>(`[data-task="${chosenId}"]`)
      ?.scrollIntoView({ block: "nearest" });
  }, [chosenId]);

  const add = useMutation({
    mutationKey: flowKeys.draftWrite(flow.id),
    mutationFn: async ({ task, option }: Row) => {
      const update = newStepUpdate(flow, position, option, {
        name: stepName(task),
        format,
        url,
        tool: tool
          ? { mcp_server_id: tool.mcp_server_id, tool_id: tool.tool_id, arguments: {} }
          : null,
        prompt: task.prompt ? t(task.prompt) : undefined
      });
      const updated = await updateFlowEditor(flow.id, update);
      // The core answered the revision the add was fenced on: the one step not
      // in the flow it was fenced on is the added one. Worked out here, on that
      // flow: a newer one can be on screen by the time the answer arrives.
      const added = updated.steps.find((step) => !flow.steps.some((seen) => seen.id === step.id));
      return { updated, sent: update.expected_revision, added: added?.id ?? null };
    },
    onMutate: () => onPendingChange(true),
    onSettled: () => onPendingChange(false),
    onSuccess: ({ updated, sent, added }, { task }) => {
      announce(t("flow_step_editor_added", { name: stepName(task) }));
      onSaved(updated, sent, added);
      onClose();
    },
    onError: (error, { option }) => {
      if (isStaleRevision(error)) {
        flushSync(() => setFormProblem({ message: t("flow_step_editor_add_stale"), stale: true }));
        summaryRef.current?.focus();
        return;
      }
      const problem = describeSaveError(
        error,
        {
          stepId: "",
          stepOrder: position,
          config: {
            input_source: option.configuration.input_source,
            output_mode: option.configuration.output_mode
          }
        },
        t
      );
      const field: Field | null =
        problem.anchor === "input_config.http" || problem.anchor === "output_config.http"
          ? "url"
          : problem.anchor === "input_config.tool"
            ? "tool"
            : null;
      if (field && problem.otherStepOrder === null) {
        flushSync(() => {
          setProblems({ [field]: problem.message });
          setFormProblem(null);
        });
        focusField(field);
        return;
      }
      const message =
        problem.otherStepOrder !== null
          ? t("flow_step_editor_other_step_problem", {
              step: stepLabel(
                problem.otherStepOrder,
                ordered.find((step) => step.step_order === problem.otherStepOrder)
                  ?.user_description,
                t
              ),
              message: problem.message
            })
          : problem.message;
      flushSync(() => setFormProblem({ message, stale: false }));
      summaryRef.current?.focus();
    }
  });

  const reload = useMutation({
    mutationFn: () => getFlow(flow.id),
    onSuccess: (fresh) => {
      onReloaded(fresh);
      // The banner and its button go: focus waits in the search for the place's kinds.
      flushSync(() => setFormProblem(null));
      searchRef.current?.focus();
      announce(t("flow_step_editor_reloaded"));
    }
  });

  function focusField(field: Field) {
    if (field === "url") urlRef.current?.focus();
    else toolControl()?.focus();
  }

  function focusList() {
    const radios = listRef.current?.querySelectorAll<HTMLInputElement>("input[type=radio]");
    const list = [...(radios ?? [])];
    (list.find((radio) => radio.checked) ?? list[0])?.focus();
  }

  /** Adds `row`, or says at its field what it still needs. */
  function confirm(row: Row | null) {
    if (!row || gone || add.isPending) return;
    const found: Problems = {};
    if (asksForUrl(row.option.kind)) {
      // The step's own rule: run data may not choose where the run's result goes.
      const urlProblem = httpUrlProblemKey(url, row.option.kind === "send_run_result");
      if (urlProblem) found.url = t(urlProblem);
    }
    if (row.option.kind === "tool" && !canChooseTool) {
      flushSync(() => choose(row.task.id));
      focusField("tool");
      return;
    }
    if (row.option.kind === "tool" && (!tool || tool.refusal)) {
      found.tool = t("flow_step_editor_tool_required");
    }
    const first = (["url", "tool"] as const).find((field) => found[field]);
    if (first) {
      // The row becomes the choice, so its field is there to say what it needs.
      flushSync(() => {
        setChosenId(row.task.id);
        setProblems(found);
      });
      focusField(first);
      return;
    }
    setProblems({});
    setFormProblem(null);
    add.mutate(row);
  }

  function choose(id: string) {
    setChosenId(id);
    setProblems({});
  }

  /** The row of the radio an event came from, in `members`. */
  function rowOf(members: Row[], target: EventTarget) {
    const id = (target as HTMLElement).closest<HTMLElement>("[data-task]")?.dataset.task;
    return members.find((row) => row.task.id === id) ?? null;
  }

  function group(label: string, members: Row[]) {
    if (members.length === 0) return null;
    return (
      <RadioList
        label={label}
        value={selected?.task.id ?? ""}
        onChange={choose}
        size="sm"
        containerClassName={GROUP}
        // Enter or a double-click adds the row it lands on, chosen or only focused.
        onKeyDown={(event) => {
          if (event.key !== "Enter") return;
          event.preventDefault();
          confirm(rowOf(members, event.target));
        }}
        onDoubleClick={(event) => confirm(rowOf(members, event.target))}
      >
        {members.map(({ task, option }) => {
          const Icon = task.icon;
          const flowLabel =
            task.id === "blank" || task.hidesFlow ? null : taskFlow(option, format, text);
          const io = flowLabel ? `${flowLabel.from} → ${flowLabel.to}` : null;
          return (
            <RadioListItem
              key={task.id}
              value={task.id}
              data-task={task.id}
              className={task.id === "blank" ? BLANK_ROW : ROW}
              align="first-line"
              startContent={
                <Icon className="text-ax-text-secondary ms-2 size-4 shrink-0" aria-hidden="true" />
              }
              label={rowName(task)}
              description={
                <>
                  {t(`flow_add_step_${task.id}_description`)}
                  {io && (
                    <span className="text-ax-text-secondary wide:hidden block tabular-nums">
                      <span aria-hidden="true">{io}</span>
                    </span>
                  )}
                  {flowLabel && (
                    <span className="sr-only"> {t("flow_add_step_io_spoken", flowLabel)}</span>
                  )}
                </>
              }
              endContent={
                io ? (
                  <Text
                    type="supporting"
                    size="sm"
                    aria-hidden="true"
                    className="phone:hidden whitespace-nowrap tabular-nums"
                  >
                    {io}
                  </Text>
                ) : undefined
              }
            />
          );
        })}
      </RadioList>
    );
  }

  const refusedRows = (
    <List density="compact">
      {refused.map((row) => (
        <ListItem
          key={row.task.id}
          startContent={
            <row.task.icon className="text-ax-text-secondary size-4 shrink-0" aria-hidden="true" />
          }
          label={rowName(row.task)}
          description={
            <Text type="supporting" size="sm">
              {refusalReason(row)}
            </Text>
          }
          align="first-line"
        />
      ))}
    </List>
  );

  const after = ordered[position - 1] ?? null;
  const label = (step: FlowStep) => stepLabel(step.step_order, step.user_description, t);
  const lands =
    before && after
      ? t("flow_add_step_lands_between", { before: label(before), after: label(after) })
      : after
        ? t("flow_add_step_lands_before", { step: label(after) })
        : before
          ? t("flow_add_step_lands_after", { step: label(before) })
          : t("flow_add_step_lands_first");

  return (
    <Layout
      // On a landscape phone the header and tool picker alone can fill the screen.
      height={short ? "auto" : "fill"}
      className={short ? "overflow-y-auto" : undefined}
      header={
        <>
          <DialogHeader
            title={t("flow_step_editor_add_title")}
            subtitle={t("flow_add_step_subtitle")}
            onOpenChange={(open) => {
              if (!open) onCancel();
            }}
          />
          <LayoutHeader>
            <TextInput
              ref={searchRef}
              label={t("flow_add_step_search")}
              isLabelHidden
              placeholder={t("flow_add_step_search")}
              value={query}
              onChange={(value) => {
                setQuery(value);
                setChosenId(null);
              }}
              onKeyDown={(event) => {
                // Astryx runs onEnter first. Moving to Retry must not also press it.
                if (event.key === "Enter" && event.currentTarget !== document.activeElement) {
                  event.preventDefault();
                }
                if (event.key === "ArrowDown") {
                  event.preventDefault();
                  focusList();
                }
              }}
              // With a search, Enter adds the first match, which is already chosen.
              onEnter={() => (query.trim() ? confirm(selected) : focusList())}
              startIcon={Search}
              hasClear
              autoComplete="off"
              width="100%"
              hasAutoFocus={open}
            />
          </LayoutHeader>
        </>
      }
      content={
        open ? (
          <LayoutContent isScrollable={!short}>
            <div className="flex flex-col gap-5">
              <div
                ref={summaryRef}
                tabIndex={-1}
                className="focus-visible:outline-ring empty:hidden focus-visible:outline-2 focus-visible:outline-offset-2"
              >
                {formProblem && (
                  <Banner
                    role="alert"
                    status="error"
                    title={t("flow_step_editor_add_refused")}
                    description={formProblem.message}
                    collapsible={false}
                    endContent={
                      formProblem.stale ? (
                        <Button
                          label={t("flow_step_editor_reload")}
                          size="sm"
                          isLoading={reload.isPending}
                          isInterruptible
                          onClick={() => {
                            if (!reload.isPending) reload.mutate();
                          }}
                        />
                      ) : undefined
                    }
                  />
                )}
              </div>
              {gone ? (
                <Banner
                  role="alert"
                  status="warning"
                  title={t("flow_step_editor_add_before_sender_gone")}
                  collapsible={false}
                />
              ) : (
                <QueryStateBoundary
                  query={kinds}
                  rows={6}
                  loadingLabel={t("flow_step_editor_kinds_loading")}
                >
                  {() => (
                    <div ref={listRef} className="flex flex-col gap-5">
                      {group(t("flow_add_step_recommended"), recommended)}
                      {group(
                        recommended.length > 0 ? t("flow_add_step_more") : t("flow_add_step_all"),
                        more
                      )}
                      {allowed.length === 0 && !(searched && refused.length) && (
                        <Text
                          type="supporting"
                          as="p"
                          display="block"
                          className="m-0 py-6 text-center"
                        >
                          {nothingFound}
                        </Text>
                      )}
                      {refused.length > 0 &&
                        (searched ? (
                          refusedRows
                        ) : (
                          <Collapsible
                            defaultIsOpen={allowed.length === 0}
                            trigger={
                              <Text type="supporting" size="sm">
                                {t("flow_add_step_refused", { count: refused.length })}
                              </Text>
                            }
                          >
                            {refusedRows}
                          </Collapsible>
                        ))}
                    </div>
                  )}
                </QueryStateBoundary>
              )}
            </div>
          </LayoutContent>
        ) : null
      }
      footer={
        open ? (
          <LayoutFooter>
            <form
              noValidate
              className="flex flex-col gap-3"
              onSubmit={(event) => {
                event.preventDefault();
                confirm(selected);
              }}
            >
              {kind === "document" && (
                <RadioList
                  label={t("flow_step_editor_document_format")}
                  value={format}
                  onChange={(value) => setChosenFormat(value === "pdf" ? "pdf" : "docx")}
                  orientation="horizontal"
                  size="sm"
                >
                  <RadioListItem value="docx" label={t("flow_output_type_docx")} />
                  <RadioListItem value="pdf" label={t("flow_output_type_pdf")} />
                </RadioList>
              )}
              {kind && asksForUrl(kind) && (
                <TextInput
                  ref={urlRef}
                  label={
                    kind === "fetch_http"
                      ? t("flow_step_editor_http_url_get")
                      : kind === "send_run_result"
                        ? t("flow_step_editor_http_url_run_result")
                        : t("flow_step_editor_http_url_post")
                  }
                  description={
                    kind === "send_run_result"
                      ? t("flow_step_editor_http_url_run_result_description")
                      : t("flow_step_editor_http_url_description")
                  }
                  // A phone's keyboard for addresses; the form checks the address itself (noValidate).
                  type="url"
                  value={url}
                  onChange={(value) => {
                    setUrl(value);
                    setProblems((current) => ({ ...current, url: undefined }));
                  }}
                  isRequired
                  autoComplete="off"
                  status={problemStatus(problems.url)}
                  width="100%"
                />
              )}
              {kind === "tool" && (
                <div key={toolsFailed ? "retry" : "picker"} ref={trackToolField}>
                  {toolsFailed ? (
                    <ListError
                      title={t("flow_step_editor_tools_failed")}
                      showMessage={false}
                      className="wrap-anywhere"
                      error={tools.error}
                      isRetrying={tools.isFetching}
                      onRetry={() => void tools.refetch()}
                    />
                  ) : (
                    <ToolSelector
                      items={items}
                      value={toolId}
                      description={toolHint}
                      loading={tools.isPending}
                      onChange={(next) => {
                        setToolId(toolKey(next));
                        setProblems((current) => ({ ...current, tool: undefined }));
                      }}
                      problem={canChooseTool ? problems.tool : undefined}
                    />
                  )}
                </div>
              )}
              <div className="flex flex-wrap items-center justify-end gap-x-3 gap-y-2">
                <Text type="supporting" size="sm" className="phone:basis-full me-auto">
                  {gone ? null : lands}
                </Text>
                {/* The two wrap together, so Avbryt never sits alone above a long "Lägg till …". */}
                <HStack gap={3} wrap="wrap" justify="end">
                  <Button label={t("cancel")} isDisabled={pending} onClick={onCancel} />
                  <Button
                    type="submit"
                    variant="primary"
                    label={
                      selected && kind !== "tool"
                        ? t("flow_add_step_submit", { name: rowName(selected.task) })
                        : t("flow_step_editor_add_title")
                    }
                    isLoading={pending}
                    isInterruptible
                    isDisabled={!selected || (kind === "tool" && !canChooseTool)}
                  />
                </HStack>
              </div>
            </form>
          </LayoutFooter>
        ) : null
      }
    />
  );
}

/**
 * Adds a step at `position`: a place (1-based), the end, or before the step
 * that sends the run's result, named by its id. The end and that step are
 * placed on the flow the add is fenced on (a draft read again after a stale
 * refusal included); the end is before a last step that sends, which stays
 * last. When the step it was to go before is gone there, or no longer sends
 * the run's result, there is no place. The
 * author picks what the step does, a task or a kind of step, and the step is
 * named after it (renamed in the editor). The kinds the place allows, why the others are refused and the
 * configuration each starts with are the core's answer for the place; the
 * step is saved as one editor change (`new_steps` + `step_order`).
 */
export function AddStepDialog({
  flow: propFlow,
  position: requestedPosition,
  open,
  onOpenChange,
  onSaved
}: {
  flow: FlowPublic;
  position: number | "end" | { before: string };
  open: boolean;
  onOpenChange: (open: boolean) => void;
  /** The flow the core answered, the revision the add was fenced on, and the step it added. */
  onSaved: (flow: FlowPublic, sentRevision: number, addedStepId: string | null) => void;
}): React.JSX.Element {
  const [pending, setPending] = useState(false);
  const phone = usePhoneScreen();
  const { space } = useSpace();
  // A draft read again after a stale save, while the dialog stays open.
  const [reloaded, setReloaded] = useState<FlowPublic | null>(null);
  const flow = reloaded && reloaded.draft_revision >= propFlow.draft_revision ? reloaded : propFlow;
  const last = flow.steps.reduce<FlowStep | null>(
    (found, step) => (found && found.step_order > step.step_order ? found : step),
    null
  );
  const position =
    requestedPosition === "end"
      ? last?.output_mode === "http_post"
        ? flow.steps.length
        : flow.steps.length + 1
      : typeof requestedPosition === "number"
        ? Math.min(Math.max(1, Math.round(requestedPosition)), flow.steps.length + 1)
        : (flow.steps.find((step) => step.id === requestedPosition.before && sendsRunResult(step))
            ?.step_order ?? null);
  const kinds = useQuery({
    ...insertionKindsQueryOptions(flow.id, flow.draft_revision, position ?? 0),
    enabled: open && position !== null
  });

  function close() {
    setReloaded(null);
    onOpenChange(false);
  }

  function requestOpenChange(next: boolean) {
    if (!next && pending) return;
    if (next) onOpenChange(true);
    else close();
  }

  return (
    <Dialog
      isOpen={open}
      onOpenChange={requestOpenChange}
      purpose="form"
      variant={phone ? "fullscreen" : "standard"}
      width={600}
      maxHeight="85dvh"
    >
      <AddStepPicker
        open={open}
        flow={flow}
        position={position}
        kinds={kinds}
        personal={space.personal}
        pending={pending}
        onCancel={() => requestOpenChange(false)}
        onClose={close}
        onSaved={onSaved}
        onPendingChange={setPending}
        onReloaded={setReloaded}
      />
    </Dialog>
  );
}
