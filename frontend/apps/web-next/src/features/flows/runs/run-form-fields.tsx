import { Banner } from "@astryxdesign/core/Banner";
import { CheckboxList, CheckboxListItem } from "@astryxdesign/core/CheckboxList";
import { DateInput, type DateInputProps } from "@astryxdesign/core/DateInput";
import { MultiSelector } from "@astryxdesign/core/MultiSelector";
import { Selector } from "@astryxdesign/core/Selector";
import { TextArea } from "@astryxdesign/core/TextArea";
import { useState } from "react";
import { useLocale, useTranslations } from "use-intl";
import { TextInput } from "@/components/astryx/text-input";
import { calendarDate } from "@/lib/calendar-date";
import { runChoiceProps, useRunDatePresentation } from "./run-choices";
import {
  displayRunNumber,
  fieldLabel,
  readRunNumber,
  type FieldProblem,
  type FieldValue
} from "./run-contract";
import type { RunFormField } from "./runs-api";

type IsoDate = NonNullable<DateInputProps["value"]>;

/** The id of the element around a form field, for "go to the problem". */
export function fieldAnchorId(formId: string, name: string): string {
  return `${formId}-field-${encodeURIComponent(name)}`;
}

/** Moves focus to the first control inside the element with `id`. */
export function focusFirstControl(id: string): boolean {
  const anchor = document.getElementById(id);
  const control =
    anchor?.querySelector<HTMLElement>(
      'input[aria-invalid="true"]:not([disabled]):not([type=hidden])'
    ) ??
    anchor?.querySelector<HTMLElement>(
      ":is(input:not([type=hidden]), textarea, select, button, [tabindex]:not([tabindex='-1'])):not([disabled]):not([aria-disabled=true])"
    ) ??
    (anchor?.hasAttribute("tabindex") ? anchor : null);
  if (!control) return false;
  control.focus();
  return document.activeElement === control;
}

export function fieldProblemText(
  field: RunFormField,
  problem: FieldProblem,
  t: ReturnType<typeof useTranslations>
): string {
  const label = fieldLabel(field);
  switch (problem) {
    case "required":
      if (field.type === "multiselect") return t("flow_runs_field_choose_at_least_one");
      if (field.type === "select") return t("flow_runs_field_required_choose");
      return t("flow_runs_field_required", { field: label });
    case "number":
      return t("flow_runs_field_number", { field: label });
    case "range":
      return t("flow_runs_field_precision");
    case "speakerCount":
      return t("flow_runs_field_speaker_count", { field: label });
    case "date":
      return t("flow_runs_field_date", { field: label });
    case "option":
      return t("flow_runs_field_option");
  }
}

function RunDateInput({
  onInvalidEntry,
  ...props
}: DateInputProps & { onInvalidEntry: (invalid: boolean) => void }) {
  const preferred = useRunDatePresentation();
  // Switching pickers discards unfinished and rejected edits, restoring the old date.
  const [editing, setEditing] = useState<DateInputProps["presentation"]>();
  const [rejected, setRejected] = useState<DateInputProps["presentation"]>();
  const presentation = editing ?? rejected ?? preferred;
  const report = (invalid: boolean) => {
    setRejected(invalid ? presentation : undefined);
    onInvalidEntry(invalid);
  };
  const checkDate = (event: React.SyntheticEvent<HTMLInputElement>) => {
    // A partial native date reads as an empty string, just like a deliberate clear.
    if (event.currentTarget.type === "date") report(event.currentTarget.validity.badInput);
  };
  return (
    <DateInput
      {...props}
      onEntryErrorChange={(error) => report(error != null)}
      onInput={checkDate}
      onFocus={() => setEditing(presentation)}
      onBlur={(event) => {
        checkDate(event);
        setEditing(undefined);
      }}
      onKeyDown={(event) => {
        if (event.key === "Enter") checkDate(event);
      }}
      presentation={presentation}
      format="system_date"
      containerClassName="@container"
      controlClassName="min-h-8 @max-[12rem]:gap-0.5 @max-[12rem]:px-0.5"
      weekStartsOn="mon"
      hasClear
    />
  );
}

function isListType(field: RunFormField) {
  return field.type === "select" || field.type === "multiselect";
}

/**
 * One field of the run form, with the control its type asks for: text,
 * number, date, a choice, several choices, or a list (one entry per line).
 * A problem shows as text at the field (`message`).
 */
export function RunFormFieldControl({
  formId,
  field,
  value,
  onChange,
  onEntryErrorChange,
  message
}: {
  formId: string;
  field: RunFormField;
  value: FieldValue | undefined;
  onChange: (value: FieldValue) => void;
  onEntryErrorChange: (invalid: boolean) => void;
  message: string | null;
}) {
  const t = useTranslations();
  const locale = useLocale();
  const label = fieldLabel(field);
  const status = message ? ({ type: "error", message } as const) : undefined;
  const required = field.required === true;
  const requirement = required ? { isRequired: true } : { isOptional: true };
  const text = typeof value === "string" ? value : "";
  const list = Array.isArray(value) ? value : [];
  const options = field.options ?? [];
  const { renderValue, ...choices } = runChoiceProps(options.length, t);
  const id = fieldAnchorId(formId, field.name);

  if (isListType(field) && !options.length) {
    return (
      <div
        id={id}
        tabIndex={-1}
        className="focus-visible:outline-ring focus-visible:outline-2 focus-visible:outline-offset-2"
      >
        <Banner
          title={label}
          description={t(
            required ? "flow_runs_field_no_choices" : "flow_runs_field_no_choices_optional"
          )}
          status={required ? "error" : "info"}
          collapsible={false}
        />
      </div>
    );
  }

  // Keep the touch size from the theme, but let enlarged text raise the minimum.
  const inputProps = { label, status, width: "100%", controlClassName: "min-h-8" };
  let control: React.ReactNode;
  switch (field.type) {
    case "number":
      // NumberInput rounds the draft before onChange. Keep the digits for the
      // precision check and only translate the Swedish decimal separator.
      control = (
        <TextInput
          {...inputProps}
          inputMode="decimal"
          value={displayRunNumber(text, locale)}
          onChange={(next) => onChange(readRunNumber(next, locale))}
          hasClear
          {...requirement}
        />
      );
      break;
    case "date":
      control = (
        <RunDateInput
          {...inputProps}
          {...requirement}
          value={calendarDate(text) as IsoDate | undefined}
          onChange={(next) => onChange(next ?? "")}
          onInvalidEntry={onEntryErrorChange}
        />
      );
      break;
    case "select":
      // An optional choice can be cleared again; a required one cannot.
      control = required ? (
        <Selector
          {...choices}
          renderValue={renderValue}
          {...inputProps}
          options={options}
          value={text || undefined}
          onChange={(next: string) => onChange(next)}
          placeholder={t("flow_runs_field_choose")}
          isRequired
        />
      ) : (
        <Selector
          {...choices}
          renderValue={renderValue}
          {...inputProps}
          options={options}
          value={text || null}
          onChange={(next: string | null) => onChange(next ?? "")}
          placeholder={t("flow_runs_field_choose")}
          hasClear
          isOptional
        />
      );
      break;
    case "multiselect":
      control = choices.hasSearch ? (
        <MultiSelector
          {...choices}
          {...requirement}
          {...inputProps}
          value={list}
          onChange={onChange}
          options={options}
          placeholder={t("flow_runs_field_choose_many")}
          hasClear
        />
      ) : (
        <CheckboxList
          {...requirement}
          label={label}
          value={list}
          onChange={(next) => onChange(next)}
          density="compact"
          status={status}
        >
          {options.map((option) => (
            <CheckboxListItem
              key={option}
              value={option}
              label={choices.renderOption({ value: option })}
              align="first-line"
            />
          ))}
        </CheckboxList>
      );
      break;
    case "list":
      control = (
        <TextArea
          label={label}
          description={t("flow_runs_field_list_hint")}
          value={list.join("\n")}
          onChange={(next) => onChange(next.split("\n"))}
          rows={3}
          status={status}
          width="100%"
          {...requirement}
        />
      );
      break;
    default:
      control = (
        <TextArea
          label={label}
          value={text}
          onChange={(next) => onChange(next)}
          rows={2}
          status={status}
          width="100%"
          {...requirement}
        />
      );
  }

  return <div id={id}>{control}</div>;
}
