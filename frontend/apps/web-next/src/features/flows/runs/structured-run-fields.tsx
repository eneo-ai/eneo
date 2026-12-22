import { AlertDialog } from "@/components/astryx/alert-dialog";
import { Button } from "@astryxdesign/core/Button";
import { FileInput } from "@astryxdesign/core/FileInput";
import { ScrollableArea } from "@astryxdesign/core/ScrollableArea";
import { TextArea } from "@astryxdesign/core/TextArea";
import { useAnnounce } from "@astryxdesign/core/hooks";
import { useEffect, useRef, useState } from "react";
import { useLocale, useTranslations } from "use-intl";
import { Collapsible } from "@/components/astryx/collapsible";
import { formatBytes } from "@/lib/format";
import { JsonText } from "./json-text";
import {
  parseStructuredInput,
  MAX_JSON_SOURCE_BYTES,
  type JsonInputKey,
  type JsonValueInput
} from "./structured-input";
import type { StructuredErrors } from "./run-contract";

export function structuredAnchor(formId: string, name: JsonInputKey) {
  return `${formId}-json-${name}`;
}

export function StructuredRunField({
  formId,
  name,
  multiple,
  checkReferences,
  value,
  problem,
  readError,
  onReadError,
  onReading,
  onChange
}: {
  formId: string;
  name: JsonInputKey;
  multiple: boolean;
  checkReferences?: boolean;
  value: string;
  problem: StructuredErrors[JsonInputKey];
  readError?: string;
  onReadError: (message: string | undefined) => void;
  onReading: (name: JsonInputKey, active: boolean) => void;
  onChange: (value: string, problem?: StructuredErrors[JsonInputKey]) => void;
}) {
  const t = useTranslations();
  const locale = useLocale();
  const announce = useAnnounce();
  const field = useRef<HTMLDivElement>(null);
  const area = useRef<HTMLTextAreaElement>(null);
  const picker = useRef<HTMLInputElement>(null);
  const [reading, setReading] = useState(false);
  const [replacement, setReplacement] = useState<string | null>(null);
  const pending = useRef<File | null>(null);
  useEffect(
    () => () => {
      pending.current = null;
      onReading(name, false);
    },
    [name, onReading]
  );
  const label = multiple ? t("flow_runs_json_named", { name }) : t("flow_runs_json_label");
  const limit = formatBytes(MAX_JSON_SOURCE_BYTES, locale);
  const anchor = structuredAnchor(formId, name);

  function readFailed(message: string) {
    const hadFocus = field.current?.contains(document.activeElement);
    onReadError(message);
    if (hadFocus && document.activeElement === document.body) area.current?.focus();
    announce(value ? `${message} ${t("flow_runs_json_unchanged", { label })}` : message);
  }

  // The file is a convenient way to fill the field. It is never attached to the run.
  async function load(file: File) {
    if (file.size > MAX_JSON_SOURCE_BYTES) {
      pending.current = null;
      setReading(false);
      onReading(name, false);
      readFailed(t("flow_runs_json_error_source", { limit }));
      return;
    }
    const focusAtStart = document.activeElement;
    pending.current = file;
    setReading(true);
    onReading(name, true);
    try {
      const bytes = await file.arrayBuffer();
      if (pending.current !== file) return;
      const text = new TextDecoder("utf-8", { fatal: true }).decode(bytes);
      if (!text.trim()) {
        readFailed(t("flow_runs_json_error_required"));
        return;
      }
      const parsed = parseStructuredInput(text);
      if (value) {
        if (parsed.problem) readFailed(t(`flow_runs_json_error_${parsed.problem}`, { limit }));
        else setReplacement(text);
        return;
      }
      // Never pull focus back from a control the person reached during the read.
      const active = document.activeElement;
      const handOff =
        field.current?.contains(active) ||
        (active === focusAtStart && active?.contains(field.current));
      onChange(text, parsed.problem);
      if (!parsed.problem) announce(t("flow_runs_json_loaded", { label }));
      if (handOff) area.current?.focus();
    } catch {
      if (pending.current === file) readFailed(t("flow_runs_json_file_error"));
    } finally {
      if (pending.current === file) {
        pending.current = null;
        setReading(false);
        onReading(name, false);
      }
    }
  }

  return (
    <div ref={field} id={anchor} className="flex min-w-0 flex-col gap-2">
      <TextArea
        ref={area}
        label={label}
        description={
          multiple
            ? undefined
            : t(checkReferences ? "flow_runs_json_hint_check" : "flow_runs_json_hint")
        }
        value={value}
        onChange={(next) => {
          pending.current = null;
          setReading(false);
          onReading(name, false);
          onChange(next);
        }}
        isRequired
        rows={5}
        width="100%"
        hasSpellCheck={false}
        hasAutoCorrect={false}
        autoCapitalize="off"
        autoComplete="off"
        status={
          problem
            ? { type: "error", message: t(`flow_runs_json_error_${problem}`, { limit }) }
            : undefined
        }
      />
      {/* Reset the picker's own rejected-file status when the person resolves it. */}
      <FileInput
        key={readError ? "rejected" : "ready"}
        ref={picker}
        label={t(value ? "flow_runs_json_change_file_label" : "flow_runs_json_file", { label })}
        isLabelHidden
        value={null}
        placeholder={t(value ? "flow_runs_json_change_file" : "flow_runs_json_from_file")}
        accept=".json,application/json"
        width="100%"
        isLoading={reading}
        onChange={(files) => {
          const file = Array.isArray(files) ? files[0] : files;
          if (file) void load(file);
          // Astryx returns null for a rejected pick. A cancelled picker has no file.
          else if (picker.current?.files?.length) readFailed(t("flow_runs_json_file_type"));
        }}
        status={readError && !reading ? { type: "error", message: readError } : undefined}
      />
      {readError && value && !reading && (
        <>
          <p
            id={`${anchor}-unchanged`}
            tabIndex={-1}
            className="text-ax-text focus-visible:outline-ring m-0 text-sm wrap-anywhere focus-visible:outline-2 focus-visible:outline-offset-2"
          >
            {t("flow_runs_json_unchanged", { label })}
          </p>
          <Button
            label={t("flow_runs_json_keep")}
            aria-describedby={`${anchor}-unchanged`}
            onClick={() => {
              onReadError(undefined);
              area.current?.focus();
            }}
          />
        </>
      )}
      {reading && (
        <p className="text-ax-text-secondary m-0 text-sm">{t("flow_runs_json_reading")}</p>
      )}
      <AlertDialog
        isOpen={replacement !== null}
        onOpenChange={(open) => {
          if (!open) setReplacement(null);
        }}
        title={t("flow_runs_json_replace_title")}
        description={t("flow_runs_json_replace_description", { label })}
        cancelLabel={t("cancel")}
        actionLabel={t("flow_runs_json_replace")}
        onAction={() => {
          if (replacement !== null) {
            onChange(replacement);
            setReplacement(null);
            announce(t("flow_runs_json_loaded", { label }));
          }
        }}
      />
    </div>
  );
}

// Indent only small, validated values. Never let whitespace displace content
// that fits the preview, or expand a large upload just to show its beginning.
const previewLimit = 4000;
function previewText(value: JsonValueInput) {
  const compact = JSON.stringify(value);
  if (compact.length > previewLimit) {
    const text = compact.slice(0, previewLimit).replace(/[\uD800-\uDBFF]$/, "");
    return { text, shortened: true };
  }
  const indented = JSON.stringify(value, null, 2);
  return { text: indented.length <= previewLimit ? indented : compact, shortened: false };
}

export function StructuredPreview({ value }: { value: JsonValueInput }) {
  const t = useTranslations();
  const [open, setOpen] = useState(false);
  const preview = open ? previewText(value) : null;
  const description = Array.isArray(value)
    ? t("flow_runs_json_array", { count: value.length })
    : t("flow_runs_json_object", { count: Object.keys(value).length });
  return (
    <Collapsible
      isOpen={open}
      onOpenChange={setOpen}
      trigger={
        <span className="block py-2 text-start text-sm pointer-coarse:py-3">
          {open ? t("flow_runs_json_collapse") : description}
        </span>
      }
    >
      {preview && (
        <ScrollableArea
          label={t("flow_runs_json_label")}
          className="bg-ax-sunken rounded-ax-inner focus-visible:outline-ring min-w-0 focus-visible:outline-2 focus-visible:-outline-offset-2"
          style={{ maxHeight: "min(18rem, 40dvh)" }}
        >
          <pre className="text-ax-text m-0 px-3 py-2 font-mono text-sm wrap-anywhere whitespace-pre-wrap">
            {preview.shortened ? preview.text : <JsonText text={preview.text} />}
          </pre>
        </ScrollableArea>
      )}
      {preview?.shortened && (
        <p className="text-ax-text-secondary m-0 text-sm">{t("flow_runs_json_short_preview")}</p>
      )}
    </Collapsible>
  );
}
