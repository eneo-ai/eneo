import { Button } from "@astryxdesign/core/Button";
import { Text } from "@astryxdesign/core/Text";
import { Collapsible } from "@/components/astryx/collapsible";
import { PencilLine } from "lucide-react";
import { useTranslations } from "use-intl";
import { useId, useRef, useState, type ReactNode } from "react";
import { IconTile } from "@/components/composites/icon-tile";
import type { ToolCallRecord } from "@/features/chat/side-panel/message-tool-calls";
import { anchorForPath } from "../editor/field-problems";
import {
  hasHttpConfig,
  readHttpConfig,
  readRuntimeInput,
  readTemplateFill,
  reviewChoiceOf
} from "../editor/step-configs";
import { httpAuthSummary, httpBodyModeLabel, reviewChoiceLabel } from "../editor/step-labels";
import type { ReviewPolicy } from "../editor/step-types";
import { runtimeInputLabel, stepLabel } from "../flow-labels";
import { useFocusHandoff } from "../use-focus-handoff";
import { isFlowsToolCall } from "./flows-tool-call";
import { ReferenceText } from "./reference-text";
import { useFlowReferences } from "./reference-pill";
import { STEP_MENTION } from "./references";

/** Only these internal writes carry a receipt. */
const CHANGE_TOOLS = new Set([
  "update_flow_settings",
  "update_step",
  "update_steps",
  "contract_from_example",
  "add_step",
  "move_step",
  "remove_step",
  "apply_flow_suggestions"
]);

export type ChangedField = { field: string; before: unknown; after: unknown };

export type ChangedStep = {
  stepId: string;
  stepOrder: number;
  name: string | null;
  fields: ChangedField[];
};

/**
 * The step and assistant fields the card can name, by the editor's own label
 * where it has one; any other field shows by its own name.
 */
const FIELD_LABEL_KEYS: Record<string, string> = {
  assistant_id: "flows_change_card_step_assistant",
  step_order: "flows_change_card_order",
  user_description: "flows_change_field_user_description",
  input_source: "flow_step_editor_input_source",
  input_type: "flow_step_input_type",
  input_contract: "flows_change_field_input_contract",
  input_config: "flows_change_field_input_config",
  input_bindings: "flows_change_field_input_bindings",
  output_mode: "flow_step_output_mode",
  output_type: "flow_step_output_type",
  output_contract: "flow_step_output_contract",
  output_config: "flows_change_field_output_config",
  output_classification_override: "flow_step_security_classification",
  review_policy: "flow_step_review_policy",
  timeout_seconds: "flow_step_editor_timeout",
  "assistant.prompt": "flow_step_editor_instruction",
  "assistant.name": "flows_change_field_assistant_name",
  "assistant.description": "flows_change_field_assistant_description",
  "assistant.completion_model": "flow_step_editor_model",
  "assistant.completion_model_kwargs": "flows_change_field_assistant_completion_model_kwargs",
  "assistant.attachments": "flow_step_editor_attachments",
  "assistant.groups": "flows_change_field_assistant_groups",
  "assistant.websites": "flows_change_field_assistant_websites"
};

/** The catalog prefix of an enum field's values, as the editor names them. */
const ENUM_PREFIXES: Record<string, string> = {
  input_source: "flow_input_source_",
  input_type: "flow_type_",
  output_mode: "flow_output_mode_",
  output_type: "flow_output_type_"
};

const isRecord = (value: unknown): value is Record<string, unknown> =>
  typeof value === "object" && value !== null && !Array.isArray(value);

function changedField(value: unknown): ChangedField | null {
  if (!isRecord(value) || typeof value.field !== "string" || !value.field) return null;
  return { field: value.field, before: value.before, after: value.after };
}

function changedStep(value: unknown): ChangedStep | null {
  if (!isRecord(value) || typeof value.step_id !== "string" || !value.step_id) return null;
  const fields = Array.isArray(value.fields)
    ? value.fields.map(changedField).filter((field): field is ChangedField => field !== null)
    : [];
  if (fields.length === 0) return null;
  return {
    stepId: value.step_id,
    stepOrder: typeof value.step_order === "number" ? value.step_order : 0,
    name: typeof value.name === "string" ? value.name : null,
    fields
  };
}

/**
 * Step previews on an internal flow change. Extra targets and an incomplete
 * comparison may still be present when no field preview is available.
 */
export function changedSteps(
  call: Pick<ToolCallRecord, "toolName" | "structuredContent" | "serverName" | "isInternal">
): ChangedStep[] {
  if (!isFlowsToolCall(call) || !CHANGE_TOOLS.has(call.toolName)) return [];
  const changes = call.structuredContent?.changes;
  if (!Array.isArray(changes)) return [];
  return changes.map(changedStep).filter((step): step is ChangedStep => step !== null);
}

type OrderChange = { before: null; after: number } | { before: number; after: number | null };

function savedOrderChange(tool: string, value: unknown): OrderChange | null {
  if (!isRecord(value)) return null;
  const { before, after } = value;
  const position = (n: unknown): n is number =>
    typeof n === "number" && Number.isSafeInteger(n) && n > 0;
  if (tool === "add_step" && before === null && position(after)) return { before, after };
  if (tool === "remove_step" && position(before) && after === null) return { before, after };
  if (tool === "move_step" && position(before) && position(after) && before !== after) {
    return { before, after };
  }
  return null;
}

/** Missing comparisons are different from verified no-ops. */
export function flowChangeCardFor(call: ToolCallRecord): ReactNode {
  if (!isFlowsToolCall(call) || !CHANGE_TOOLS.has(call.toolName)) return null;
  if (call.resultStatus !== "succeeded" || call.approved === false) return null;
  const steps = changedSteps(call);
  const order = savedOrderChange(call.toolName, call.structuredContent?.order_change);
  const also = call.structuredContent?.also_changed;
  const revision = call.structuredContent?.draft_revision;
  const additional = Array.isArray(also) ? also.filter(isRecord) : [];
  const incomplete = call.structuredContent?.changes_complete === false;
  if (!order && !steps.length && !additional.length && !incomplete) return null;
  return (
    <FlowChangeCard
      steps={steps}
      order={order}
      additional={additional}
      incomplete={incomplete}
      revision={typeof revision === "number" ? revision : undefined}
    />
  );
}

type Translate = ReturnType<typeof useTranslations>;

/** One labelled part of a changed configuration ("Adress att skicka till: https://…"). */
type Line = { label: string; text: string };

/** A changed value as the card shows it: one text, or a configuration as labelled lines. */
type Shown = string | Line[];

/** A plain value in words: text as it is, a flag as Ja/Nej, a list joined, nothing as "(tomt)". */
function plainText(value: unknown, t: Translate): string {
  if (value === null || value === undefined || value === "") return t("flows_change_card_empty");
  if (typeof value === "string") return value;
  if (typeof value === "boolean")
    return t(value ? "flows_change_card_yes" : "flows_change_card_no");
  if (typeof value === "number") return String(value);
  if (Array.isArray(value) && value.every((item) => typeof item !== "object" || item === null)) {
    return value.map(String).join(", ");
  }
  return JSON.stringify(value);
}

/** A step's or an assistant's configuration as lines, in the editor's words where it has them. */
function configLines(field: string, config: Record<string, unknown>, t: Translate): Line[] {
  if (hasHttpConfig(config)) {
    const input = field === "input_config";
    const http = readHttpConfig(config, input ? "input" : "output");
    return [
      {
        label: t(input ? "flow_step_editor_http_url_get" : "flow_step_editor_http_url_post"),
        text: plainText(http.url, t)
      },
      { label: t("flow_step_editor_http_auth"), text: httpAuthSummary(http.auth, t) },
      ...(input
        ? []
        : [{ label: t("flow_step_editor_http_body"), text: httpBodyModeLabel(http.body.mode, t) }]),
      {
        label: t("flow_step_editor_http_timeout"),
        text: t("flow_step_editor_seconds", { count: http.timeout_seconds })
      }
    ];
  }
  if (field === "output_config" && ("bindings" in config || "template_asset_id" in config)) {
    const template = readTemplateFill(config);
    return [
      {
        label: t("flow_step_editor_template"),
        text: template.templateName ?? t("flow_step_editor_template_none")
      },
      ...Object.entries(template.bindings).map(([name, source]) => ({
        label: name,
        text: plainText(source, t)
      }))
    ];
  }
  return Object.entries(config).flatMap(([key, value]): Line[] => {
    if (key === "runtime_input") {
      const runtime = readRuntimeInput(config);
      const enabled = {
        label: t("flow_step_editor_uploads_enabled"),
        text: plainText(runtime.enabled, t)
      };
      if (!runtime.enabled) return [enabled];
      return [
        enabled,
        { label: t("flow_runtime_input_required"), text: plainText(runtime.required, t) },
        {
          label: t("flow_step_editor_uploads_max_files"),
          text:
            runtime.maxFiles === null
              ? t("flows_change_card_no_step_limit")
              : String(runtime.maxFiles)
        },
        {
          label: t("flow_runtime_input_format_label"),
          text: runtimeInputLabel(runtime.inputFormat, t)
        },
        {
          label: t("flow_runtime_input_mimetypes_label"),
          text: runtime.acceptedMimetypes.length
            ? runtime.acceptedMimetypes.join(", ")
            : t("flow_runtime_input_mimetypes_default")
        },
        { label: t("flow_step_editor_uploads_label"), text: plainText(runtime.label, t) },
        {
          label: t("flow_step_editor_uploads_description"),
          text: plainText(runtime.description, t)
        }
      ];
    }
    if (key === "question" && field === "input_bindings") {
      return [{ label: t("flow_step_editor_underlag_text"), text: plainText(value, t) }];
    }
    return [{ label: key, text: plainText(value, t) }];
  });
}

/** A changed value in the editor's words: enum values by name, configurations as lines. */
function shownValue(field: string, value: unknown, t: Translate): Shown {
  const prefix = ENUM_PREFIXES[field];
  if (prefix && typeof value === "string" && t.has(`${prefix}${value}`)) {
    return t(`${prefix}${value}`);
  }
  if (field === "timeout_seconds" && typeof value === "number") {
    return t("flow_step_editor_seconds", { count: value });
  }
  if (field === "review_policy" && (value === null || isRecord(value))) {
    return reviewChoiceLabel(reviewChoiceOf(value as ReviewPolicy | null), t);
  }
  if (field === "output_classification_override" && value === null) {
    return t("flow_step_security_inherit");
  }
  if (isRecord(value)) {
    const lines = configLines(field, value, t);
    return lines.length ? lines : t("flows_change_card_empty");
  }
  return plainText(value, t) || t("flows_change_card_empty");
}

/** The receipt confirms a change even when both previews read the same. */
function changedLines(before: Shown, after: Shown): [Shown, Shown] | null {
  if (typeof before === "string" || typeof after === "string") {
    return before === after ? null : [before, after];
  }
  const same = (line: Line, other: Line[]) =>
    other.some((item) => item.label === line.label && item.text === line.text);
  const keptBefore = before.filter((line) => !same(line, after));
  const keptAfter = after.filter((line) => !same(line, before));
  return keptBefore.length + keptAfter.length > 0 ? [keptBefore, keptAfter] : null;
}

/** The lines a value folds to until "Visa mer", and the characters of text. */
const FOLDED_LINES = 4;
const FOLDED_CHARS = 200;

// Check each side separately. Only the long side loses interactive
// references while folded: CSS clipping does not take them out of Tab order.
function isLong(shown: Shown): boolean {
  return typeof shown === "string"
    ? shown.length > FOLDED_CHARS || shown.split("\n").length > FOLDED_LINES
    : shown.length > FOLDED_LINES || shown.some((line) => isLong(line.text));
}

function ShownValue({
  shown,
  folded,
  current
}: {
  shown: Shown;
  folded: boolean;
  current: boolean;
}) {
  const t = useTranslations();
  // An old step number can now mean a different step. Preserve the written
  // variable and mention name without resolving either against today's flow.
  const renderText = (text: string) =>
    current ? (
      <ReferenceText text={text} interactive={!folded} />
    ) : (
      text.replace(STEP_MENTION, "$1")
    );
  if (typeof shown === "string") {
    return <span className={folded ? "line-clamp-4" : undefined}>{renderText(shown)}</span>;
  }
  // A configuration that only gained lines had none of them before.
  if (shown.length === 0) return <span>{t("flows_change_card_empty")}</span>;
  const lines = folded ? shown.slice(0, FOLDED_LINES) : shown;
  return (
    <ul className="m-0 flex list-none flex-col gap-0.5 p-0">
      {lines.map((line) => (
        <li key={line.label} className={folded ? "line-clamp-2" : undefined}>
          {renderText(t("flows_change_card_line", { label: line.label, value: line.text }))}
        </li>
      ))}
    </ul>
  );
}

function fieldLabel(field: string, t: Translate): string {
  const key = Object.hasOwn(FIELD_LABEL_KEYS, field) ? FIELD_LABEL_KEYS[field] : undefined;
  return key ? t(key) : field;
}

// A string in one of these fields is a clipped structure from step_changes.
// Never infer this from the text itself: an instruction can contain JSON.
const SUMMARIZED_SETTINGS = new Set(["input_config", "output_config", "review_policy"]);
const STRUCTURED_FIELDS = new Set([
  ...SUMMARIZED_SETTINGS,
  "input_bindings",
  "assistant.completion_model_kwargs",
  "assistant.metadata_json",
  "assistant.attachments",
  "assistant.groups",
  "assistant.websites",
  "assistant.integration_knowledge_list"
]);

// Only top-level field names can be compared here. A clipped schema, a list
// or a nested type change cannot be reconstructed from this preview.
function contractNames(value: unknown, t: Translate): string | null {
  if (value === null) return t("flows_change_card_empty");
  if (!isRecord(value) || !isRecord(value.properties)) return null;
  const names = Object.keys(value.properties);
  return names.length ? names.join(", ") : t("flows_change_card_empty");
}

/** One changed field, before and after, folded to a few lines with "Visa mer". */
function FieldChange({ field, current }: { field: ChangedField; current: boolean }) {
  const t = useTranslations();
  const contract = field.field.endsWith("_contract");
  const preview = (value: unknown) => {
    if (contract) return contractNames(value, t);
    if (typeof value === "string" && STRUCTURED_FIELDS.has(field.field)) return null;
    return shownValue(field.field, value, t);
  };
  const before = preview(field.before);
  const after = preview(field.after);
  const changes = before !== null && after !== null ? changedLines(before, after) : null;
  return (
    <li className="flex flex-col gap-1">
      <p className="text-ax-text-secondary m-0 text-xs font-semibold">
        {fieldLabel(field.field, t)}
      </p>
      {changes && (contract || SUMMARIZED_SETTINGS.has(field.field)) ? (
        <Text type="supporting" size="sm" as="p" className="m-0">
          {t(
            contract ? "flows_change_card_field_names_only" : "flows_change_card_settings_preview"
          )}
        </Text>
      ) : null}
      {changes ? (
        <FieldComparison before={changes[0]} after={changes[1]} current={current} />
      ) : (
        <Text type="supporting" size="sm" as="p" className="m-0">
          {t("flows_change_card_difference_hidden")}
        </Text>
      )}
    </li>
  );
}

function FieldComparison({
  before,
  after,
  current
}: {
  before: Shown;
  after: Shown;
  current: boolean;
}) {
  const t = useTranslations();
  const [open, setOpen] = useState(false);
  const comparisonId = useId();
  const foldBefore = isLong(before);
  const foldAfter = isLong(after);
  return (
    <>
      <dl id={comparisonId} className="m-0 grid grid-cols-[auto_1fr] gap-x-3 gap-y-1 text-[13px]">
        <dt className="text-ax-text-tertiary">{t("flows_change_card_before")}</dt>
        <dd className="text-ax-text-secondary m-0 min-w-0 break-words whitespace-pre-wrap">
          <ShownValue shown={before} folded={foldBefore && !open} current={current} />
        </dd>
        <dt className="text-ax-text-tertiary">{t("flows_change_card_after")}</dt>
        <dd className="text-ax-text m-0 min-w-0 break-words whitespace-pre-wrap">
          <ShownValue shown={after} folded={foldAfter && !open} current={current} />
        </dd>
      </dl>
      {foldBefore || foldAfter ? (
        <div>
          <Button
            size="sm"
            variant="ghost"
            label={open ? t("flows_change_card_show_less") : t("flows_change_card_show_all")}
            aria-expanded={open}
            aria-controls={comparisonId}
            onClick={() => setOpen((value) => !value)}
          />
        </div>
      ) : null}
    </>
  );
}

/** Saved positions are historical, never links into the current flow. */
function orderSummary({ before, after }: OrderChange, t: Translate): string {
  const step = t("flows_step_label_unnamed", { order: before === null ? after : before });
  if (before === null) return t("flows_change_card_added", { step });
  if (after === null) return t("flows_step_removed", { step });
  return t("flows_step_moved", { step, position: after });
}

/** Automatic changes carry only field names, never the underlying values. */
function changeSummary(item: Record<string, unknown>, t: Translate): string | null {
  const step = (order: number) => t("flows_step_label_unnamed", { order });
  if (typeof item.removed_step_order === "number") {
    return t("flows_step_removed", { step: step(item.removed_step_order) });
  }
  if (typeof item.added_step_order === "number") {
    return t("flows_change_card_added", { step: step(item.added_step_order) });
  }
  if (Array.isArray(item.settings)) {
    const labels = item.settings.map((field) => {
      if (field === "name") return t("name");
      if (field === "description") return t("description");
      return t("flows_settings_heading");
    });
    return labels.join(", ");
  }
  if (typeof item.step_order !== "number" || !Array.isArray(item.fields)) return null;
  const labels = item.fields
    .filter((key) => typeof key === "string")
    .map((key: string) => fieldLabel(key, t));
  return labels.length ? `${step(item.step_order)} · ${labels.join(", ")}` : null;
}

/** A historical order or name may now belong to a different step. */
function StepAction({
  step,
  title,
  ahead,
  getTrigger
}: {
  step: ChangedStep;
  title: string;
  ahead: boolean;
  getTrigger: () => HTMLButtonElement | null | undefined;
}) {
  const t = useTranslations();
  const descriptionId = useId();
  const references = useFlowReferences();
  const saved = references?.flow.steps.find((item) => item.id === step.stepId);
  // A step can disappear several revisions after its receipt became historical.
  const handoff = useFocusHandoff(ahead || !saved, getTrigger);
  if (ahead || !references) return null;
  if (!saved) {
    return (
      <Text type="supporting" size="sm" as="p" className="m-0">
        {t("flows_change_card_step_unavailable")}
      </Text>
    );
  }

  const currentTitle = stepLabel(saved, t);
  const showStep = () => {
    const anchor = step.fields
      .map((field) => anchorForPath(field.field.replace(/^assistant\./, ""), saved))
      .find((found) => found !== null);
    if (anchor && references.onConnectStep) references.onConnectStep(step.stepId, anchor);
    else references.onShowStep(step.stepId);
  };
  return (
    <div {...handoff}>
      {currentTitle !== title ? (
        <Text type="supporting" size="sm" as="p" id={descriptionId} className="m-0 wrap-anywhere">
          {t("flows_change_card_current_step", { step: currentTitle })}
        </Text>
      ) : null}
      <Button
        size="sm"
        variant="ghost"
        label={t("flows_change_card_show_step")}
        aria-describedby={currentTitle !== title ? descriptionId : undefined}
        onClick={showStep}
      />
    </div>
  );
}

function StepComparison({
  step,
  current,
  ahead,
  defaultIsOpen
}: {
  step: ChangedStep;
  current: boolean;
  ahead: boolean;
  defaultIsOpen: boolean;
}) {
  const t = useTranslations();
  const title = stepLabel({ user_description: step.name, step_order: step.stepOrder }, t);
  const disclosure = useRef<HTMLDivElement>(null);
  const getTrigger = () =>
    disclosure.current?.querySelector<HTMLButtonElement>(".astryx-collapsible-trigger");
  // A refresh can turn a focused reference into plain historical text.
  const referenceHandoff = useFocusHandoff(!current, getTrigger);
  return (
    <Collapsible
      ref={disclosure}
      trigger={`${title} · ${t("flows_change_card_fields", { count: step.fields.length })}`}
      chevronPosition="start"
      defaultIsOpen={defaultIsOpen}
    >
      <div className="flex flex-col gap-2.5 pb-2">
        <ul className="m-0 flex list-none flex-col gap-2.5 p-0" {...referenceHandoff}>
          {step.fields.map((field) => (
            <FieldChange key={field.field} field={field} current={current} />
          ))}
        </ul>
        <StepAction step={step} title={title} ahead={ahead} getTrigger={getTrigger} />
      </div>
    </Collapsible>
  );
}

// Compact trigger rows, as the chat's activity disclosures have.
const CARD_COLLAPSIBLE_CLASS =
  "empty:hidden [&_.astryx-collapsible-trigger]:min-h-8 pointer-coarse:[&_.astryx-collapsible-trigger]:min-h-11 [&_.astryx-collapsible-trigger]:text-[13px] [&_.astryx-collapsible-trigger]:font-medium";

/** Show the saved comparison, even if the flow has since changed. */
export function FlowChangeCard({
  steps,
  order,
  additional = [],
  incomplete = false,
  revision
}: {
  steps: ChangedStep[];
  order?: OrderChange | null;
  additional?: Record<string, unknown>[];
  incomplete?: boolean;
  revision?: number;
}) {
  const t = useTranslations();
  const references = useFlowReferences();
  // The tool can finish before the refreshed flow reaches this page.
  const displayed = references?.flow.draft_revision;
  const current = revision !== undefined && revision === displayed;
  const ahead = displayed !== undefined && revision !== undefined && revision > displayed;
  const summary = additional.map((item) => changeSummary(item, t)).filter(Boolean);
  const label =
    order || incomplete || additional.length
      ? t("flows_change_card_summary")
      : t("flows_change_card_title", { count: steps.length });

  return (
    <section
      aria-label={label}
      className="border-ax-border bg-ax-sunken rounded-ax-container flex w-full flex-col gap-3 border p-3.5 font-sans"
    >
      <div className="flex items-center gap-2.5">
        <IconTile size="sm" hue="blue" icon={<PencilLine className="size-4" />} />
        <h3 className="m-0 text-[13.5px] font-semibold">{label}</h3>
      </div>
      {incomplete || summary.length < additional.length ? (
        <p className="text-ax-text-secondary m-0 text-sm">{t("flows_change_card_incomplete")}</p>
      ) : null}
      {references && !current ? (
        <Text type="supporting" size="sm" as="p" className="m-0">
          {t(ahead ? "flows_change_card_newer" : "flows_change_card_historical")}
        </Text>
      ) : null}
      {order ? (
        <Text as="p" size="sm" className="m-0">
          {orderSummary(order, t)}
        </Text>
      ) : null}
      {summary.length ? (
        <div>
          {order ? (
            <h4 className="text-ax-text-secondary m-0 text-xs font-semibold">
              {t("flows_change_card_automatic")}
            </h4>
          ) : null}
          <ul className="text-ax-text-secondary m-0 list-disc pl-5 text-sm break-words">
            {summary.map((line) => (
              <li key={line}>{line}</li>
            ))}
          </ul>
        </div>
      ) : null}
      <div className={CARD_COLLAPSIBLE_CLASS}>
        {steps.map((step) => (
          <StepComparison
            key={step.stepId}
            step={step}
            current={current}
            ahead={ahead}
            defaultIsOpen={steps.length === 1}
          />
        ))}
      </div>
    </section>
  );
}
