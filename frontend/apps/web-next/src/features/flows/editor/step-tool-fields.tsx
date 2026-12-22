import { useFocusRescue } from "@/lib/focus-rescue";
import { Button } from "@astryxdesign/core/Button";
import { useAnnounce } from "@astryxdesign/core/hooks";
import { Selector } from "@astryxdesign/core/Selector";
import { Text } from "@astryxdesign/core/Text";
import { TextArea } from "@astryxdesign/core/TextArea";
import { useQuery } from "@tanstack/react-query";
import { Trash2 } from "lucide-react";
import { useRef, useState, type Ref } from "react";
import { flushSync } from "react-dom";
import { useTranslations } from "use-intl";
import { TextInput } from "@/components/astryx/text-input";
import { ConfirmDialogControlled } from "@/components/composites/confirm-dialog";
import { ListError } from "@/components/composites/query-state";
import { LoadingState } from "@/components/composites/loading-state";
import { FieldMessage, problemStatus, VariablePicker } from "./editor-fields";
import { toolOptionsQueryOptions } from "./editor-api";
import {
  argumentText,
  argumentValue,
  toolArguments,
  withArgument,
  type ToolArgumentSpec,
  type ToolConfig
} from "./step-configs";
import { variableEntryLabel, variableGroupTitle } from "./step-labels";
import { formFieldFitsArgument, templateBindingToken } from "./step-rules";
import type { ToolOption } from "./step-types";
import { filterRunSources, type VariableGroup } from "./step-variables";

/**
 * How many lines a text argument's field grows to before it scrolls: about
 * a screen's third on a laptop, so the fields under it stay in reach. The
 * field's class caps its height at the same `15lh`, plus the text area's
 * vertical padding (`--spacing-1` at size md): the text area is border-box,
 * so a bare `15lh` holds only 14.6 lines.
 */
const MAX_ROWS = 15;

export function toolKey(tool: Pick<ToolConfig, "mcp_server_id" | "tool_id">): string {
  return `${tool.mcp_server_id}:${tool.tool_id}`;
}

/** Why a listed tool cannot be used now, in the reader's words. */
export function toolRefusalText(
  refusal: NonNullable<ToolOption["refusal"]>,
  t: ReturnType<typeof useTranslations>
): string {
  const key = `flow_step_editor_tool_refusal_${refusal}`;
  return t.has(key) ? t(key) : t("flow_step_editor_tool_refusal_other");
}

function argumentTypeText(
  { type, items }: Pick<ToolArgumentSpec, "type" | "items">,
  t: ReturnType<typeof useTranslations>
): string | null {
  switch (type) {
    case "boolean":
      return t("flow_step_editor_tool_argument_boolean");
    case "string":
    case "number":
    case "object":
      return t(`flow_editor_tools_contract_example_type_${type}`);
    case "integer":
      return t("flow_step_editor_tool_argument_integer");
    case "array":
      return items
        ? t("flow_editor_tools_contract_example_type_list", {
            item: argumentTypeText({ type: items, items: null }, t)?.toLowerCase() ?? items
          })
        : t("flow_editor_tools_contract_example_type_list_any");
    default:
      return type;
  }
}

function argumentHints(
  argument: ToolArgumentSpec,
  t: ReturnType<typeof useTranslations>
): string[] {
  const { format, minimum, maximum } = argument;
  const shown = argumentTypeText(argument, t);
  return [
    shown
      ? t("flow_step_editor_tool_argument_type", { type: format ? `${shown} (${format})` : shown })
      : null,
    minimum !== null && maximum !== null
      ? t("flow_step_editor_tool_argument_range", { minimum, maximum })
      : minimum !== null
        ? t("flow_step_editor_tool_argument_minimum", { minimum })
        : maximum !== null
          ? t("flow_step_editor_tool_argument_maximum", { maximum })
          : null,
    argument.default !== undefined
      ? t("flow_step_editor_tool_argument_default", { value: argumentText(argument.default) })
      : null
  ].filter((hint): hint is string => hint !== null);
}

/** Only name a whole reference that the picker can offer here. */
function argumentSource(
  token: string | null,
  groups: VariableGroup[],
  t: ReturnType<typeof useTranslations>
) {
  if (!token) return null;
  for (const group of groups) {
    const entry = group.entries.find((item) => item.token === token);
    if (!entry) continue;
    const label = variableEntryLabel(entry, t);
    const duplicate =
      entry.kind.type === "field" &&
      group.entries.some(
        (item) => item !== entry && item.kind.type === "field" && item.kind.label === label
      );
    return {
      token,
      kind: entry.kind,
      label: t("flows_chat_reference_value", {
        step: variableGroupTitle(group, t),
        what: duplicate
          ? t("flow_step_editor_tool_argument_duplicate", {
              label,
              key: token.slice("flow_input.".length)
            })
          : label
      })
    };
  }
  return null;
}

function argumentSources(groups: VariableGroup[], type: string | null): VariableGroup[] {
  if (type === null) return groups;
  return filterRunSources(groups, ({ kind }) => {
    if (kind.type === "input_json") return type === "object" || type === "array";
    if (kind.type === "input_text") return type === "string";
    return true;
  });
}

function ArgumentField({
  name,
  type,
  items,
  description,
  hints,
  required,
  value,
  onChange,
  groups
}: {
  name: string;
  type: string | null;
  items: string | null;
  description: string | null;
  hints: string[];
  required: boolean;
  value: unknown;
  onChange: (value: unknown) => void;
  groups: VariableGroup[];
}) {
  const t = useTranslations();
  const announce = useAnnounce();
  const pickerRef = useRef<HTMLButtonElement>(null);
  const areaRef = useRef<HTMLTextAreaElement>(null);
  const inputRef = useRef<HTMLInputElement>(null);
  const [editing, setEditing] = useState(false);
  const [replacement, setReplacement] = useState<{ token: string; previous: string } | null>(null);
  const text = argumentText(value);
  const parsed = argumentValue(text, type);
  const composed = /\{\{/.test(text) && !/^\s*\{\{[^{}]+\}\}\s*$/.test(text);
  // A form field's value has its type before the run: say now when the tool cannot take it.
  const source = argumentSource(templateBindingToken(text), groups, t);
  const showingSource = source !== null && !editing;
  const field = source?.kind;
  const mismatch =
    field?.type === "field" && !formFieldFitsArgument(field.fieldType, { type, items })
      ? field.label
      : null;
  // A refresh can withdraw the choice or change the value being replaced.
  const pending = argumentSource(replacement?.token ?? null, groups, t);
  if (replacement && (!pending || replacement.previous !== text)) setReplacement(null);

  function closeReplacement() {
    // On touch, the menu item that opened the dialog leaves with the sheet.
    flushSync(() => setReplacement(null));
    pickerRef.current?.focus();
  }

  function choose(next: NonNullable<typeof source>) {
    setEditing(false);
    // Choosing the same source must not rewrite a saved reference's spacing.
    if (source?.token === next.token) return;
    onChange(`{{${next.token}}}`);
    announce(t("flow_step_editor_tool_argument_source", { name, source: next.label }));
  }

  const pickerLabel = source
    ? t("flow_step_editor_tool_source_confirm")
    : t("flow_step_editor_tool_argument_read", { name });
  const editLabel = t(
    showingSource ? "flow_step_editor_tool_argument_edit" : "flow_step_editor_tool_argument_show"
  );
  const actionLabel = (action: string) =>
    t("flow_step_editor_tool_argument_action", { action, name });

  const props = {
    label: name,
    description: [
      [description, hints.join(" ")].filter(Boolean).join(" · "),
      source && editing && t("flow_step_editor_tool_argument_edit_hint")
    ]
      .filter(Boolean)
      .join(" "),
    value: showingSource ? source.label : text,
    isReadOnly: showingSource,
    onChange: (next: string) => {
      // Completing a reference by hand must not lock the field mid-edit.
      setEditing(true);
      const result = argumentValue(next, type);
      onChange(result.ok ? result.value : next);
    },
    isRequired: required,
    isOptional: !required,
    autoComplete: "off",
    status: problemStatus(
      composed
        ? t("flow_step_editor_tool_argument_composed")
        : !parsed.ok
          ? t("flow_step_editor_tool_argument_not_json", { type: type ?? "" })
          : mismatch !== null
            ? t("flow_step_editor_tool_argument_field_mismatch", {
                field: mismatch,
                type: argumentTypeText({ type, items }, t)?.toLowerCase() ?? ""
              })
            : null
    )
  };
  return (
    <div className="flex flex-col gap-2">
      {/* A source label can wrap even when the argument itself is a number.
          A text (a query, a message) is kept as written, line breaks and all,
          so it gets a field that grows with it up to MAX_ROWS lines and then
          scrolls. Without a type, text that is valid JSON is stored as its
          value, as for the other types. Those are stored as JSON and written
          back on one line, so they keep the one-line field. */}
      {showingSource || type === null || type === "string" ? (
        <TextArea
          ref={areaRef}
          {...props}
          // Fits the text where the browser can (`field-sizing`); elsewhere
          // `rows` opens it on its own lines. A dragged height would stop it
          // following the text, so it does not resize by hand. The box keeps
          // the one-line field's height, 44 px on a touch screen, with a
          // short text in its middle as in the one-line field.
          rows={props.value.split("\n", MAX_ROWS).length}
          controlClassName="min-h-(--size-element-md) content-center [&_textarea]:resize-none [&_textarea]:[field-sizing:content] [&_textarea]:max-h-[min(calc(15lh_+_2*var(--spacing-1)),50dvh)]"
          // A value for a tool, not prose: no red marks under a query.
          hasSpellCheck={false}
          width="100%"
        />
      ) : (
        <TextInput ref={inputRef} {...props} />
      )}
      {groups.length > 0 && (
        <div role="group" aria-label={name} className="flex flex-wrap gap-2">
          <VariablePicker
            ref={pickerRef}
            groups={groups}
            label={pickerLabel}
            ariaLabel={source ? actionLabel(pickerLabel) : undefined}
            onInsert={(token) => {
              if (!source && text) {
                setReplacement({ token, previous: text });
                return;
              }
              const next = argumentSource(token, groups, t);
              if (next) choose(next);
            }}
          />
          {source && (
            <Button
              variant="ghost"
              size="sm"
              label={editLabel}
              aria-label={actionLabel(editLabel)}
              onClick={() => {
                flushSync(() => setEditing(showingSource));
                const control = areaRef.current ?? inputRef.current;
                control?.focus();
                if (showingSource) control?.select();
              }}
            />
          )}
        </div>
      )}
      <ConfirmDialogControlled
        open={pending !== null}
        returnFocusRef={pickerRef}
        onOpenChange={closeReplacement}
        title={t("flow_step_editor_tool_argument_replace_title", { name })}
        description={t("flow_step_editor_tool_argument_replace_description", {
          source: pending?.label ?? ""
        })}
        confirmLabel={t("flow_step_editor_tool_argument_replace_confirm")}
        onConfirm={() => {
          if (pending) choose(pending);
          closeReplacement();
        }}
      />
    </div>
  );
}

/** Both ways to pick a tool use the same catalogue and refusal reasons. */
export function ToolSelector({
  ref,
  items,
  value,
  onChange,
  problem,
  description,
  loading
}: {
  ref?: Ref<HTMLButtonElement>;
  items: ToolOption[];
  value: string | null;
  onChange: (item: ToolOption) => void;
  problem?: string;
  description?: string;
  loading?: boolean;
}) {
  const t = useTranslations();
  if (loading) return <LoadingState label={t("flow_step_editor_tools_loading")} rows={2} />;
  const chosen = items.find((item) => toolKey(item) === value);
  const servers = [...new Set(items.map((item) => item.mcp_server_id))];
  const selectorOptions = servers.map((serverId) => {
    const serverTools = items.filter((item) => item.mcp_server_id === serverId);
    return {
      type: "section" as const,
      title: serverTools[0]?.mcp_server_name ?? serverId,
      options: serverTools.map((item) => ({
        value: toolKey(item),
        label: item.tool_name,
        disabled: !!item.refusal,
        description: item.refusal
          ? toolRefusalText(item.refusal, t)
          : (item.tool_description ?? undefined)
      }))
    };
  });
  if (value && !chosen) {
    selectorOptions.unshift({
      type: "section",
      title: t("flow_step_editor_tool_saved"),
      options: [
        {
          value,
          disabled: true,
          label: t("flow_step_editor_tool_unavailable"),
          description: t("flow_step_editor_tool_unavailable_description")
        }
      ]
    });
  }

  const reason = chosen?.refusal
    ? toolRefusalText(chosen.refusal, t)
    : value && !chosen
      ? t("flow_step_editor_tool_unavailable_description")
      : undefined;
  return (
    <Selector
      ref={ref}
      label={t("flow_step_editor_tool")}
      description={description ?? t("flow_step_editor_tool_description")}
      options={selectorOptions}
      value={value ?? undefined}
      placeholder={t("flow_step_editor_tool_placeholder")}
      hasSearch={items.length > 8}
      presentation="adaptive"
      isRequired
      onChange={(key) => {
        const item = items.find((candidate) => toolKey(candidate) === key);
        if (!item || item.refusal || key === value) return;
        onChange(item);
      }}
      status={problemStatus(reason ?? problem)}
      width="100%"
    />
  );
}

/**
 * The tool a step reads its input from, and a value per argument: a fixed
 * value or one whole reference to a run value. Values are stored as written
 * and are not secret; a server's credential stays with the server.
 */
export function ToolFields({
  flowId,
  tool,
  onChange,
  groups,
  problem,
  personal = false
}: {
  flowId: string;
  tool: ToolConfig | null;
  onChange: (tool: ToolConfig | null) => void;
  groups: VariableGroup[];
  problem?: string;
  /** The flow is in a personal space, which has no tools a flow can use. */
  personal?: boolean;
}) {
  const t = useTranslations();
  const selectorRef = useRef<HTMLButtonElement>(null);
  const rescue = useFocusRescue();
  const [switchTo, setSwitchTo] = useState<string | null>(null);
  const options = useQuery({ ...toolOptionsQueryOptions(flowId), enabled: !personal });
  if (personal) {
    return (
      <Text type="supporting" size="sm" as="p" display="block" className="m-0">
        {t("flow_step_editor_tools_personal")}
      </Text>
    );
  }
  if (options.isPending)
    return <LoadingState label={t("flow_step_editor_tools_loading")} rows={2} />;
  if (options.isError) {
    return <ListError error={options.error} onRetry={() => void options.refetch()} />;
  }
  const items = options.data.items;
  const chosen = tool ? (items.find((item) => toolKey(item) === toolKey(tool)) ?? null) : null;
  const declared = toolArguments(chosen?.input_schema);
  const declaredNames = new Set(declared.map((argument) => argument.name));
  const others = tool ? Object.keys(tool.arguments).filter((name) => !declaredNames.has(name)) : [];

  // Check again when the user confirms: a catalogue refresh may withdraw the choice.
  const next = items.find((item) => toolKey(item) === switchTo);
  const canSwitch = next && !next.refusal;

  function select(item: ToolOption) {
    onChange({ mcp_server_id: item.mcp_server_id, tool_id: item.tool_id, arguments: {} });
  }

  return (
    <div className="flex flex-col gap-4">
      {items.length === 0 && !tool ? (
        <Text type="supporting" size="sm" as="p" display="block" className="m-0">
          {t("flow_step_editor_tools_none")}
        </Text>
      ) : (
        <ToolSelector
          ref={selectorRef}
          items={items}
          value={tool ? toolKey(tool) : null}
          problem={problem}
          onChange={(item) => {
            if (tool && Object.keys(tool.arguments).length > 0) {
              setSwitchTo(toolKey(item));
            } else select(item);
          }}
        />
      )}
      <ConfirmDialogControlled
        open={switchTo !== null}
        returnFocusRef={selectorRef}
        onOpenChange={() => {
          rescue(selectorRef.current);
          setSwitchTo(null);
        }}
        title={t("flow_step_editor_tool_switch_title")}
        description={
          canSwitch
            ? t("flow_step_editor_tool_switch_description", {
                tool: t("flow_step_editor_tool_named", {
                  tool: next.tool_name,
                  server: next.mcp_server_name
                })
              })
            : next?.refusal
              ? toolRefusalText(next.refusal, t)
              : t("flow_step_editor_tool_unavailable_description")
        }
        confirmLabel={canSwitch ? t("flow_step_editor_tool_switch_confirm") : null}
        onConfirm={() => {
          if (canSwitch) select(next);
          rescue(selectorRef.current);
          setSwitchTo(null);
        }}
      />
      {tool && declared.length > 0 && (
        <fieldset className="m-0 flex min-w-0 flex-col gap-4 border-0 p-0">
          <legend className="mb-2 p-0">
            <Text type="label">{t("flow_step_editor_tool_arguments")}</Text>
          </legend>
          <Text type="supporting" size="sm" as="p" display="block" className="m-0">
            {groups.some((group) => group.type === "fields" || group.type === "step")
              ? t("flow_step_editor_tool_arguments_description")
              : t("flow_step_editor_tool_argument_no_sources", {
                  settings: t("flows_settings_edit"),
                  form: t("flows_form_heading")
                })}{" "}
            {t("flow_step_editor_tool_argument_storage")}
          </Text>
          {declared.map((argument) => (
            <ArgumentField
              key={`${toolKey(tool)}:${argument.name}`}
              name={argument.name}
              type={argument.type}
              items={argument.items}
              description={argument.description}
              hints={argumentHints(argument, t)}
              required={argument.required}
              value={tool.arguments[argument.name]}
              onChange={(value) =>
                onChange({ ...tool, arguments: withArgument(tool.arguments, argument.name, value) })
              }
              groups={argumentSources(groups, argument.type)}
            />
          ))}
        </fieldset>
      )}
      {tool && others.length > 0 && (
        <div className="flex flex-col gap-2">
          <Text type="label" as="p" display="block" className="m-0">
            {t("flow_step_editor_tool_other_arguments")}
          </Text>
          <ul className="m-0 flex list-none flex-col gap-1 p-0">
            {others.map((name) => (
              <li key={name} className="flex flex-wrap items-center gap-2">
                <Text type="code" size="xsm">
                  {name}
                </Text>
                <Button
                  label={t("flow_step_editor_tool_argument_remove", { name })}
                  variant="ghost"
                  size="sm"
                  icon={<Trash2 className="size-4" aria-hidden="true" />}
                  onClick={() =>
                    onChange({ ...tool, arguments: withArgument(tool.arguments, name, undefined) })
                  }
                />
              </li>
            ))}
          </ul>
        </div>
      )}
      {items.length === 0 && !tool && <FieldMessage message={problem} />}
    </div>
  );
}
