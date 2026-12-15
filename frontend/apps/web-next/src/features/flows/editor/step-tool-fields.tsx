import { useFocusRescue } from "@/lib/focus-rescue";
import { Button } from "@astryxdesign/core/Button";
import { Selector } from "@astryxdesign/core/Selector";
import { Text } from "@astryxdesign/core/Text";
import { TextArea } from "@astryxdesign/core/TextArea";
import { useQuery } from "@tanstack/react-query";
import { Trash2 } from "lucide-react";
import { useRef, useState, type Ref } from "react";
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
import { formFieldFitsArgument, templateBindingToken } from "./step-rules";
import type { ToolOption } from "./step-types";
import type { VariableGroup } from "./step-variables";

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

/** What the schema says about an argument beyond its description, in a few words. */
/** An argument's type as the hint shows it: `array<number>` for a list of numbers. */
function argumentTypeText({ type, items }: Pick<ToolArgumentSpec, "type" | "items">) {
  return type && items ? `${type}<${items}>` : type;
}

function argumentHints(
  argument: ToolArgumentSpec,
  t: ReturnType<typeof useTranslations>
): string[] {
  const { format, minimum, maximum } = argument;
  const shown = argumentTypeText(argument);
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
  const text = argumentText(value);
  const parsed = argumentValue(text, type);
  const composed = /\{\{/.test(text) && !/^\s*\{\{[^{}]+\}\}\s*$/.test(text);
  // A form field's value has its type before the run: say now when the tool cannot take it.
  const token = templateBindingToken(text);
  const field = groups
    .flatMap((group) => group.entries)
    .find((entry) => entry.token === token)?.kind;
  const mismatch =
    field?.type === "field" && !formFieldFitsArgument(field.fieldType, { type, items })
      ? field.label
      : null;
  const props = {
    label: name,
    description: [description, ...hints].filter(Boolean).join(" "),
    value: text,
    onChange: (next: string) => {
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
                type: argumentTypeText({ type, items }) ?? ""
              })
            : null
    )
  };
  return (
    <div className="flex flex-col gap-2">
      {/* A text (a query, a message) is kept as written, line breaks and all,
          so it gets a field that grows with it up to MAX_ROWS lines and then
          scrolls. Without a type, text that is valid JSON is stored as its
          value, as for the other types. Those are stored as JSON and written
          back on one line, so they keep the one-line field. */}
      {type === null || type === "string" ? (
        <TextArea
          {...props}
          // Fits the text where the browser can (`field-sizing`); elsewhere
          // `rows` opens it on its own lines. A dragged height would stop it
          // following the text, so it does not resize by hand. The box keeps
          // the one-line field's height, 44 px on a touch screen, with a
          // short text in its middle as in the one-line field.
          rows={text.split("\n", MAX_ROWS).length}
          controlClassName="min-h-(--size-element-md) content-center [&_textarea]:resize-none [&_textarea]:[field-sizing:content] [&_textarea]:max-h-[min(calc(15lh_+_2*var(--spacing-1)),50dvh)]"
          // A value for a tool, not prose: no red marks under a query.
          hasSpellCheck={false}
          width="100%"
        />
      ) : (
        <TextInput {...props} />
      )}
      <div>
        <VariablePicker
          groups={groups}
          label={t("flow_step_editor_tool_argument_read", { name })}
          onInsert={(token) => onChange(`{{${token}}}`)}
        />
      </div>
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
            {t("flow_step_editor_tool_arguments_description")}
          </Text>
          {declared.map((argument) => (
            <ArgumentField
              key={argument.name}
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
              groups={groups}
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
