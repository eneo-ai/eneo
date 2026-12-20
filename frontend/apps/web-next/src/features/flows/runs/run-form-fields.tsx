import { Banner } from "@astryxdesign/core/Banner";
import { CheckboxList, CheckboxListItem } from "@astryxdesign/core/CheckboxList";
import { DateInput, type DateInputProps } from "@astryxdesign/core/DateInput";
import { MultiSelector } from "@astryxdesign/core/MultiSelector";
import { NumberInput } from "@astryxdesign/core/NumberInput";
import { Selector } from "@astryxdesign/core/Selector";
import { TextArea } from "@astryxdesign/core/TextArea";
import { useTranslations } from "use-intl";
import { calendarDate } from "@/lib/calendar-date";
import { runChoiceProps, runDatePresentation } from "./run-choices";
import { fieldLabel, type FieldProblem, type FieldValue } from "./run-contract";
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
      return t("flow_runs_field_range");
    case "speakerCount":
      return t("flow_runs_field_speaker_count", { field: label });
    case "date":
      return t("flow_runs_field_date", { field: label });
    case "option":
      return t("flow_runs_field_option");
  }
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

  let control: React.ReactNode;
  switch (field.type) {
    case "number":
      control = (
        <NumberInput
          onEntryErrorChange={(error) => onEntryErrorChange(error != null)}
          label={label}
          value={text.trim() && Number.isFinite(Number(text)) ? Number(text) : null}
          onChange={(next) => onChange(next == null ? "" : String(next))}
          status={status}
          hasClear
          width="100%"
          {...requirement}
        />
      );
      break;
    case "date": {
      // A partial native date reads as an empty string, just like a deliberate clear.
      const checkDate = (event: React.SyntheticEvent<HTMLInputElement>) => {
        if (event.currentTarget.type === "date") {
          onEntryErrorChange(event.currentTarget.validity.badInput);
        }
      };
      control = (
        <DateInput
          onEntryErrorChange={(error) => onEntryErrorChange(error != null)}
          label={label}
          value={(calendarDate(text) as IsoDate | undefined) ?? undefined}
          onChange={(next) => onChange(next ?? "")}
          onInput={checkDate}
          onBlur={checkDate}
          onKeyDown={(event) => {
            if (event.key === "Enter") checkDate(event);
          }}
          presentation={runDatePresentation}
          weekStartsOn="mon"
          hasClear
          status={status}
          width="100%"
          {...requirement}
        />
      );
      break;
    }
    case "select":
      // An optional choice can be cleared again; a required one cannot.
      control = required ? (
        <Selector
          {...choices}
          renderValue={renderValue}
          label={label}
          options={options}
          value={text || undefined}
          onChange={(next: string) => onChange(next)}
          placeholder={t("flow_runs_field_choose")}
          status={status}
          width="100%"
          isRequired
        />
      ) : (
        <Selector
          {...choices}
          renderValue={renderValue}
          label={label}
          options={options}
          value={text || null}
          onChange={(next: string | null) => onChange(next ?? "")}
          placeholder={t("flow_runs_field_choose")}
          hasClear
          status={status}
          width="100%"
          isOptional
        />
      );
      break;
    case "multiselect":
      control = choices.hasSearch ? (
        <MultiSelector
          {...choices}
          {...requirement}
          label={label}
          value={list}
          onChange={onChange}
          options={options}
          placeholder={t("flow_runs_field_choose_many")}
          status={status}
          width="100%"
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
            <CheckboxListItem key={option} value={option} label={option} />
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
