import { DropdownMenu, type DropdownMenuOption } from "@astryxdesign/core/DropdownMenu";
import { NumberInput, type NumberInputProps } from "@astryxdesign/core/NumberInput";
import { Heading, Text } from "@astryxdesign/core/Text";
import { Braces } from "lucide-react";
import { useTranslations } from "use-intl";
import {
  createContext,
  useContext,
  useId,
  useRef,
  useState,
  type ComponentProps,
  type Ref,
  type RefObject
} from "react";
import { flushSync } from "react-dom";
import type { FieldAnchor } from "./field-problems";
import { variableEntryLabel, variableGroupTitle } from "./step-labels";
import type { FlowPublic } from "./step-types";
import { formFieldsOf, type VariableGroup } from "./step-variables";

/**
 * The flow and the place of the step whose texts are edited, so a reference
 * can be named for what it reads. The step editor provides it; without it a
 * text still completes references but shows no chips. A webhook is sent once
 * its step has answered, so its fields read at the next place (the core's
 * `config_channel`).
 */
export const TemplateScope = createContext<{
  flow: Pick<FlowPublic, "steps" | "metadata_json">;
  stepOrder: number;
} | null>(null);

/** The status an Astryx field takes for a problem, or none. */
export function problemStatus(message: string | null | undefined) {
  return message ? ({ type: "error", message } as const) : undefined;
}

// A rejected edit stays in the Astryx input. The draft still holds the old number.
const RejectedNumbers = createContext<RefObject<Map<string, () => void>> | null>(null);

export function StepEditorForm({ onSubmit, ...props }: ComponentProps<"form">) {
  const rejected = useRef(new Map<string, () => void>());
  return (
    <RejectedNumbers value={rejected}>
      <form
        {...props}
        onSubmit={(event) => {
          event.preventDefault();
          // Ignore forms that submit through a portal, such as the Prompt Guide.
          if (event.target !== event.currentTarget) return;
          const focusRejected = rejected.current.values().next().value;
          if (focusRejected) focusRejected();
          else onSubmit?.(event);
        }}
      />
    </RejectedNumbers>
  );
}

export function StepNumberInput({ reveal, ...props }: NumberInputProps & { reveal?: () => void }) {
  const rejected = useContext(RejectedNumbers);
  const input = useRef<HTMLInputElement>(null);
  const id = useId();
  const t = useTranslations();
  const [invalid, setInvalid] = useState(false);
  const { min, max } = props;
  const message =
    invalid && props.isIntegerOnly && min != null
      ? max == null
        ? t("form_problem_whole_number_from", { min })
        : t("form_problem_whole_number_between", { min, max })
      : null;
  return (
    <NumberInput
      {...props}
      ref={input}
      status={problemStatus(message) ?? props.status}
      onEntryErrorChange={(error) => {
        setInvalid(error != null);
        // Astryx also reports null when the field is disabled or removed.
        if (!error) rejected?.current.delete(id);
        else
          rejected?.current.set(id, () => {
            if (reveal) flushSync(reveal);
            input.current?.focus({ preventScroll: true });
            input.current?.scrollIntoView?.({ block: "center" });
          });
      }}
    />
  );
}

/** The id of the element that wraps the field of `anchor`, for "go to the field". */
export function anchorElementId(formId: string, anchor: FieldAnchor): string {
  return `${formId}-${anchor.replace(/\./g, "-")}`;
}

/** Moves focus to the first control inside the field of `anchor`. */
export function focusAnchor(formId: string, anchor: FieldAnchor): boolean {
  const container = document.getElementById(anchorElementId(formId, anchor));
  const control = container?.querySelector<HTMLElement>(
    "input:not([type=hidden]), textarea, select, button, [tabindex]:not([tabindex='-1'])"
  );
  if (!control) return false;
  control.focus();
  return true;
}

/** Wraps the controls of one field so a problem can point at them. */
export function Anchor({
  formId,
  anchor,
  children,
  className
}: {
  formId: string;
  anchor: FieldAnchor;
  children: React.ReactNode;
  className?: string;
}) {
  return (
    <div id={anchorElementId(formId, anchor)} className={className ?? "flex flex-col gap-3"}>
      {children}
    </div>
  );
}

/** A problem shown as text under a group of controls that has no status of its own. */
export function FieldMessage({ id, message }: { id?: string; message: string | null | undefined }) {
  if (!message) return null;
  return (
    <Text id={id} as="p" display="block" type="supporting" size="sm" className="text-ax-error m-0">
      {message}
    </Text>
  );
}

/** One part of the editor: a heading (h3, under the editor's h2) and its fields. */
export function EditorSection({
  id,
  title,
  description,
  isFocusTarget = false,
  children
}: {
  id: string;
  title: string;
  description?: string;
  /** The heading can take focus (`id`), for a change that leaves nothing else to focus. */
  isFocusTarget?: boolean;
  children: React.ReactNode;
}) {
  return (
    <section aria-labelledby={id} className="border-ax-border flex flex-col gap-4 border-t pt-5">
      <div className="flex flex-col gap-1">
        <Heading
          level={3}
          id={id}
          tabIndex={isFocusTarget ? -1 : undefined}
          className={
            isFocusTarget
              ? "focus-visible:outline-ring rounded-ax-inner focus-visible:outline-2 focus-visible:outline-offset-2"
              : undefined
          }
        >
          {title}
        </Heading>
        {description && (
          <Text type="supporting" size="sm" as="p" display="block" className="m-0">
            {description}
          </Text>
        )}
      </div>
      {children}
    </section>
  );
}

/**
 * A menu of the references a step can read; choosing one inserts
 * `{{reference}}`. When the flow has no form fields, text above the rows says
 * where they are added: not a disabled row, which the arrow keys skip.
 */
export function VariablePicker({
  ref,
  ariaLabel,
  groups,
  onInsert,
  label,
  isDisabled
}: {
  ref?: Ref<HTMLButtonElement>;
  ariaLabel?: string;
  groups: VariableGroup[];
  onInsert: (token: string) => void;
  label?: string;
  isDisabled?: boolean;
}) {
  const t = useTranslations();
  const scope = useContext(TemplateScope);
  const noFields = scope !== null && formFieldsOf(scope.flow).length === 0;
  const items: DropdownMenuOption[] = [
    ...groups.map((group) => ({
      type: "section" as const,
      id: group.type === "step" ? `step-${group.stepOrder}` : group.type,
      title: variableGroupTitle(group, t),
      items: group.entries.map((entry) => ({
        id: entry.token,
        label: variableEntryLabel(entry, t),
        description: `{{${entry.token}}}`,
        onClick: () => onInsert(entry.token)
      }))
    }))
  ];
  return (
    <DropdownMenu
      presentation="adaptive"
      placement="below"
      alignment="start"
      menuWidth={320}
      button={{
        ref,
        "aria-label": ariaLabel,
        label: label ?? t("flow_step_editor_insert_variable"),
        variant: "secondary",
        size: "sm",
        icon: <Braces className="size-4" aria-hidden="true" />,
        isDisabled: isDisabled || groups.length === 0
      }}
      header={
        noFields ? (
          <Text type="supporting" size="sm" as="p" display="block" className="m-0">
            {t("flow_step_editor_variables_no_fields")}
          </Text>
        ) : undefined
      }
      items={items}
    />
  );
}
