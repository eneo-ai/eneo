import { Button } from "@astryxdesign/core/Button";
import { Collapsible, LazyCollapsible } from "@/components/astryx/collapsible";
import { IconButton } from "@astryxdesign/core/IconButton";
import { TextInput } from "@/components/astryx/text-input";
import { Selector } from "@astryxdesign/core/Selector";
import { TextArea } from "@astryxdesign/core/TextArea";
import { Trash2 } from "lucide-react";
import { useLocale, useTranslations } from "use-intl";
import { useId, useState } from "react";
import { flushSync } from "react-dom";
import { runChoicePresentation, runChoiceProps } from "./run-choices";
import { focusFirstControl } from "./run-form-fields";
import { JsonValue } from "./run-json";
import { readReviewJson, type DraftProblem, type StructuredDraft } from "./review-draft";
import {
  changedPaths,
  emptyValue,
  fieldChoices,
  fieldDescription,
  fieldKind,
  fieldLabel,
  hasInvalidReviewNumber,
  ReviewNumber,
  isReviewObject,
  isReviewValue,
  itemPreview,
  LONG_DESCRIPTION_CHARS,
  objectFields,
  propertyPath,
  schemaOf,
  withProperty,
  type ReviewSchema,
  type ReviewValue
} from "./review-structured";

type FieldProps = {
  schema: ReviewSchema;
  value: ReviewValue | undefined;
  label: string;
  depth: number;
  /** Where the field sits in the output, as `changedPaths` names it. */
  path: string;
  /** The field's value before any review changed it, when there is one to compare with. */
  original?: ReviewValue;
  /** The paths that differ from the original. */
  changed: ReadonlySet<string>;
  /** A closed row is named by its first text fields. */
  preview?: string;
  defaultIsOpen?: boolean;
  onChange: (value: ReviewValue) => void;
};

const NO_CHANGES: ReadonlySet<string> = new Set();

/** That a field differs from the original, and what it was, behind a disclosure. */
export function ChangedMarker({ original }: { original: ReviewValue | undefined }) {
  const t = useTranslations();
  const [open, setOpen] = useState(false);
  return (
    <div className="flex min-w-0 flex-col gap-1">
      <p className="text-ax-text-secondary m-0 text-xs font-medium">
        {t("flow_run_review_changed")}
      </p>
      <LazyCollapsible
        isOpen={open}
        onOpenChange={setOpen}
        chevronPosition="start"
        trigger={<span className="text-xs font-medium">{t("flow_run_review_previous_value")}</span>}
      >
        <div className="border-ax-border ml-1 border-l pt-1 pl-3">
          <ShownValue label={t("flow_run_review_previous_value")} value={original} />
        </div>
      </LazyCollapsible>
    </div>
  );
}

/**
 * A field's description: under the control when it is short, behind a help
 * button when it is long, so a long contract does not bury the fields.
 */
function useFieldHelp(label: string, description: string | undefined) {
  const t = useTranslations();
  const [open, setOpen] = useState(false);
  const long = description !== undefined && description.length > LONG_DESCRIPTION_CHARS;
  return {
    description: long && !open ? undefined : description,
    toggle: long ? (
      <Button
        label={t("flow_run_review_field_help", { label })}
        size="sm"
        variant="ghost"
        aria-expanded={open}
        onClick={() => setOpen((current) => !current)}
      />
    ) : null
  };
}

/** Puts focus in a new row's first field, past the row's own disclosure. */
function focusNewRow(id: string) {
  const field = document
    .getElementById(id)
    ?.querySelector<HTMLElement>("textarea, input:not([type=hidden]), [role=combobox]");
  if (field) field.focus();
  else focusFirstControl(id);
}

/** A value the form cannot edit, shown as it is stored. */
function ShownValue({ label, value, note }: { label: string; value: unknown; note?: string }) {
  const t = useTranslations();
  const empty = value === undefined || value === null || value === "";
  return (
    <div className="flex min-w-0 flex-col gap-1">
      <p className="text-ax-text-secondary text-sm font-medium">{label}</p>
      {note ? <p className="text-ax-text-secondary text-xs">{note}</p> : null}
      {empty ? (
        <p className="text-ax-text-secondary text-sm">{t("flow_runs_value_empty")}</p>
      ) : typeof value === "object" ? (
        <pre className="bg-ax-sunken rounded-ax-inner text-ax-text max-h-64 overflow-auto p-2 text-xs">
          {JSON.stringify(value, null, 2)}
        </pre>
      ) : (
        <p className="text-ax-text text-sm break-words whitespace-pre-wrap">
          {typeof value === "boolean" ? (value ? t("yes") : t("no")) : String(value)}
        </p>
      )}
    </div>
  );
}

function ObjectFields({
  schema,
  value,
  depth,
  path,
  original,
  changed,
  onChange
}: Pick<FieldProps, "schema" | "value" | "depth" | "path" | "original" | "changed" | "onChange">) {
  return (
    <div className="flex min-w-0 flex-col gap-3">
      {objectFields(schema, value).map((field) => (
        <StructuredField
          key={field.key}
          schema={field.schema}
          value={isReviewObject(value) ? value[field.key] : undefined}
          label={fieldLabel(field.schema, field.key)}
          depth={depth + 1}
          path={propertyPath(path, field.key)}
          original={isReviewObject(original) ? original[field.key] : undefined}
          changed={changed}
          onChange={(next) => onChange(withProperty(value, field.key, next))}
        />
      ))}
    </div>
  );
}

function ListRows({
  schema,
  value,
  label,
  depth,
  onChange
}: Pick<FieldProps, "schema" | "value" | "label" | "depth" | "onChange">) {
  const t = useTranslations();
  const baseId = useId();
  const [added, setAdded] = useState<number | null>(null);
  const items = Array.isArray(value) ? value : [];
  const itemSchema = schemaOf(schema.items);
  const minItems = typeof schema.minItems === "number" ? schema.minItems : 0;
  const maxItems = typeof schema.maxItems === "number" ? schema.maxItems : Infinity;
  const addId = `${baseId}-add`;
  const rowId = (index: number) => `${baseId}-row-${index}`;
  return (
    <div className="flex min-w-0 flex-col gap-2">
      {items.length === 0 ? (
        <p className="text-ax-text-secondary text-sm">{t("flow_run_extras_review_no_rows")}</p>
      ) : (
        <ol className="m-0 flex flex-col p-0" aria-label={label}>
          {items.map((item, index) => {
            const rowLabel = t("flow_run_extras_review_row", { number: index + 1 });
            return (
              <li
                key={index}
                id={rowId(index)}
                className="border-ax-border flex min-w-0 items-start gap-2 border-t py-2 first:border-t-0"
              >
                <div className="min-w-0 flex-1">
                  <StructuredField
                    schema={itemSchema}
                    value={item}
                    label={rowLabel}
                    preview={itemPreview(itemSchema, item)}
                    depth={depth + 1}
                    // Rows have no identity to compare by: the list is marked as a whole.
                    path={`${baseId}-row-${index}`}
                    changed={NO_CHANGES}
                    defaultIsOpen={index === added}
                    onChange={(next) =>
                      onChange(items.map((existing, at) => (at === index ? next : existing)))
                    }
                  />
                </div>
                <IconButton
                  label={t("flow_run_extras_review_remove_row", { number: index + 1 })}
                  icon={<Trash2 aria-hidden="true" />}
                  variant="ghost"
                  isDisabled={items.length <= minItems}
                  onClick={() => {
                    flushSync(() => onChange(items.filter((_, at) => at !== index)));
                    focusFirstControl(addId);
                  }}
                />
              </li>
            );
          })}
        </ol>
      )}
      {fieldKind(itemSchema) !== "unsupported" ? (
        <div id={addId}>
          <Button
            label={t("flow_run_extras_review_add_row")}
            isDisabled={items.length >= maxItems}
            onClick={() => {
              flushSync(() => {
                setAdded(items.length);
                onChange([...items, emptyValue(itemSchema)]);
              });
              focusNewRow(rowId(items.length));
            }}
          />
        </div>
      ) : null}
    </div>
  );
}

function StructuredField(props: FieldProps) {
  const { value, path, original, changed } = props;
  const isChanged = changed.has(path);
  const kind = fieldKind(props.schema, value, props.depth);
  if (kind === "object" || kind === "array") {
    return <NestedField {...props} kind={kind} isChanged={isChanged} />;
  }
  return (
    <div className="flex min-w-0 flex-col gap-1">
      <ScalarField {...props} kind={kind} />
      {isChanged ? <ChangedMarker original={original} /> : null}
    </div>
  );
}

/** An object or a list: its fields or rows, opened and closed below the top level. */
function NestedField({
  schema,
  value,
  label,
  depth,
  path,
  original,
  changed,
  preview,
  defaultIsOpen,
  onChange,
  kind,
  isChanged
}: FieldProps & { kind: "object" | "array"; isChanged: boolean }) {
  const t = useTranslations();
  const description = fieldDescription(schema);
  const contents =
    kind === "object" ? (
      <ObjectFields
        schema={schema}
        value={value}
        depth={depth}
        path={path}
        original={original}
        changed={changed}
        onChange={onChange}
      />
    ) : (
      <>
        <ListRows schema={schema} value={value} label={label} depth={depth} onChange={onChange} />
        {isChanged ? <ChangedMarker original={original} /> : null}
      </>
    );
  if (depth === 0) return contents;
  const count = kind === "array" && Array.isArray(value) ? value.length : null;
  return (
    <Collapsible
      defaultIsOpen={defaultIsOpen ?? depth === 1}
      chevronPosition="start"
      trigger={
        <span className="flex min-w-0 flex-col text-sm">
          <span className="text-ax-text font-medium break-words">
            {preview ? `${label}: ${preview}` : label}
          </span>
          {count !== null || isChanged ? (
            <span className="text-ax-text-secondary text-xs">
              {[
                count !== null ? t("flow_run_extras_review_rows", { count }) : null,
                isChanged ? t("flow_run_review_changed") : null
              ]
                .filter(Boolean)
                .join(" · ")}
            </span>
          ) : null}
        </span>
      }
    >
      <div className="border-ax-border ml-2 flex min-w-0 flex-col gap-3 border-l py-2 pl-4">
        {description ? <p className="text-ax-text-secondary text-sm">{description}</p> : null}
        {contents}
      </div>
    </Collapsible>
  );
}

/** A text, number, choice or yes/no value, or one shown as it is stored. */
function ScalarField({
  schema,
  value,
  label,
  onChange,
  kind
}: FieldProps & { kind: Exclude<ReturnType<typeof fieldKind>, "object" | "array"> }) {
  const help = useFieldHelp(label, fieldDescription(schema));
  return (
    <>
      <ScalarControl
        schema={schema}
        value={value}
        label={label}
        description={help.description}
        kind={kind}
        onChange={onChange}
      />
      {help.toggle ? <div>{help.toggle}</div> : null}
    </>
  );
}

export function draftProblemText(problem: DraftProblem, t: ReturnType<typeof useTranslations>) {
  switch (problem.reason) {
    case "number":
      return t("flow_runs_review_field_number", { field: problem.field ?? "" });
    case "precision":
      return t("flow_runs_review_precision");
    case "duplicate":
      return t("flow_runs_review_duplicate");
    case "nested_number":
      return t("flow_runs_review_nested_number");
    case "json":
      return t("flow_runs_review_json_invalid");
    case "json_kind":
      return t("flow_runs_review_json_kind");
  }
}

function numberMessage(
  edit: ReviewNumber,
  schema: ReviewSchema,
  label: string,
  t: ReturnType<typeof useTranslations>
) {
  switch (edit.problem) {
    case "number":
      return t("flow_runs_review_field_number", { field: label });
    case "precision":
      return t("flow_runs_review_precision");
    case "integer":
      return t("flow_admin_problem_integer");
    case "minimum":
      return t("flow_runs_review_minimum", { limit: String(schema.minimum) });
    case "maximum":
      return t("flow_runs_review_maximum", { limit: String(schema.maximum) });
    case null:
      return null;
  }
}

function ScalarControl({
  schema,
  value,
  label,
  description,
  kind,
  onChange
}: Pick<FieldProps, "schema" | "value" | "label" | "onChange"> & {
  description: string | undefined;
  kind: Exclude<ReturnType<typeof fieldKind>, "object" | "array">;
}) {
  const t = useTranslations();
  const locale = useLocale();
  switch (kind) {
    case "string": {
      const text = typeof value === "string" ? value : "";
      return (
        <TextArea
          label={label}
          description={description}
          value={text}
          onChange={onChange}
          rows={text.length > 80 || text.includes("\n") ? 4 : 1}
          width="100%"
        />
      );
    }
    case "number": {
      // NumberInput rounds before onChange. Keep the digits for the same
      // precision check as raw JSON, even in an unfinished decimal.
      const edit =
        value instanceof ReviewNumber
          ? value
          : new ReviewNumber(
              String(value ?? "").replace(".", locale === "sv" ? "," : "."),
              schema,
              locale
            );
      const message = numberMessage(edit, schema, label, t);
      return (
        <TextInput
          label={label}
          description={description}
          inputMode="decimal"
          value={edit.text}
          onChange={(text) => onChange(new ReviewNumber(text, schema, locale))}
          hasClear
          status={message ? { type: "error", message } : undefined}
          width="100%"
        />
      );
    }
    case "boolean":
      return (
        <Selector
          label={label}
          description={description}
          placeholder={t("flow_run_extras_review_choose")}
          presentation={runChoicePresentation}
          value={typeof value === "boolean" ? String(value) : undefined}
          onChange={(next) => onChange(next === "true")}
          options={[
            { value: "true", label: t("yes") },
            { value: "false", label: t("no") }
          ]}
          width="100%"
        />
      );
    case "enum": {
      const choices = fieldChoices(schema);
      const current = typeof value === "string" ? value : undefined;
      return (
        <Selector
          label={label}
          description={description}
          placeholder={t("flow_run_extras_review_choose")}
          {...runChoiceProps(choices.length, t)}
          value={current}
          onChange={onChange}
          options={[
            // A stored value the contract no longer offers stays visible, not choosable.
            ...(current !== undefined && !choices.includes(current)
              ? [{ value: current, label: current || t("flow_runs_value_empty"), disabled: true }]
              : []),
            ...choices.map((choice) => ({
              value: choice,
              label: choice || t("flow_runs_value_empty")
            }))
          ]}
          width="100%"
        />
      );
    }
    case "readonly":
      return <ShownValue label={label} value={value} />;
    default:
      return (
        <ShownValue label={label} value={value} note={t("flow_run_extras_review_unsupported")} />
      );
  }
}

/**
 * A form built from the output contract, with a raw JSON view and a read-only
 * original. Both editors read the same draft. Switching views never edits it,
 * so a new checkpoint replaces the displayed value even in the JSON view.
 */
export function StructuredReviewEditor({
  id,
  draft,
  original,
  problem,
  onChange
}: {
  id: string;
  draft: StructuredDraft;
  original?: unknown;
  problem: string | null;
  onChange: (draft: StructuredDraft) => void;
}) {
  const t = useTranslations();
  const [showOriginal, setShowOriginal] = useState(false);
  const [showJson, setShowJson] = useState(false);
  const { schema, jsonText } = draft;
  const parsed = jsonText === undefined ? null : readReviewJson(jsonText);
  const value = parsed?.ok ? parsed.value : draft.value;
  const invalid =
    parsed && !parsed.ok
      ? parsed.problem.reason === "json"
        ? t("flow_run_review_payload_invalid")
        : draftProblemText(parsed.problem, t)
      : null;
  const message = invalid ?? problem;
  const before = original !== undefined && isReviewValue(original) ? original : undefined;
  const viewingOriginal = showOriginal && before !== undefined;
  const viewingJson = !viewingOriginal && (showJson || !!invalid);

  return (
    <div id={viewingJson ? undefined : id} className="flex min-w-0 flex-col gap-3">
      <div className="flex flex-wrap items-center gap-2">
        {before !== undefined ? (
          <Button
            label={
              viewingOriginal
                ? t("flow_run_review_back_to_edit")
                : t("flow_run_review_show_original")
            }
            size="sm"
            onClick={() => setShowOriginal(!showOriginal)}
          />
        ) : null}
        {!viewingOriginal ? (
          <Button
            label={viewingJson ? t("flow_run_review_show_fields") : t("flow_run_review_show_json")}
            size="sm"
            isDisabled={!!invalid || hasInvalidReviewNumber(draft.value)}
            onClick={() => setShowJson(!viewingJson)}
          />
        ) : null}
      </div>
      {viewingOriginal ? (
        <>
          <p className="text-ax-text-secondary text-sm">{t("flow_run_review_original_help")}</p>
          {problem ? (
            <p tabIndex={-1} className="text-ax-error text-sm">
              {problem}
            </p>
          ) : null}
          <JsonValue value={before} />
        </>
      ) : viewingJson ? (
        <div id={id}>
          <TextArea
            label={t("flow_run_review_json_payload")}
            value={jsonText ?? JSON.stringify(value, null, 2)}
            onChange={(jsonText) => onChange({ kind: "structured", schema, jsonText })}
            rows={14}
            status={message ? { type: "error", message } : undefined}
            width="100%"
          />
        </div>
      ) : (
        <>
          <p className="text-ax-text-secondary text-sm">{t("flow_run_extras_review_form_hint")}</p>
          {problem ? (
            <p tabIndex={-1} className="text-ax-error text-sm">
              {problem}
            </p>
          ) : null}
          <StructuredField
            schema={schema}
            value={value}
            label={t("flow_runs_review_output")}
            depth={0}
            path=""
            original={before}
            changed={
              before !== undefined && value !== undefined ? changedPaths(before, value) : NO_CHANGES
            }
            onChange={(value) => onChange({ kind: "structured", schema, value })}
          />
        </>
      )}
    </div>
  );
}
