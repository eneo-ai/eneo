import { FileInput } from "@astryxdesign/core/FileInput";
import { TextArea } from "@astryxdesign/core/TextArea";
import { useAnnounce } from "@astryxdesign/core/hooks";
import { useEffect, useRef, useState } from "react";
import { useLocale, useTranslations } from "use-intl";
import { Collapsible } from "@/components/astryx/collapsible";
import { formatBytes } from "@/lib/format";
import { MAX_JSON_SOURCE_BYTES, type JsonInputKey, type JsonValueInput } from "./structured-input";
import type { StructuredErrors } from "./run-contract";

export function structuredAnchor(formId: string, name: JsonInputKey) {
  return `${formId}-json-${name}`;
}

export function StructuredRunField({
  formId,
  name,
  multiple,
  value,
  problem,
  onChange
}: {
  formId: string;
  name: JsonInputKey;
  multiple: boolean;
  value: string;
  problem: StructuredErrors[JsonInputKey];
  onChange: (value: string) => void;
}) {
  const t = useTranslations();
  const locale = useLocale();
  const announce = useAnnounce();
  const field = useRef<HTMLDivElement>(null);
  const area = useRef<HTMLTextAreaElement>(null);
  const [reading, setReading] = useState(false);
  const [readError, setReadError] = useState<string | null>(null);
  const pending = useRef<File | null>(null);
  useEffect(
    () => () => {
      pending.current = null;
    },
    []
  );
  const label = multiple ? t("flow_runs_json_named", { name }) : t("flow_runs_json_label");
  const limit = formatBytes(MAX_JSON_SOURCE_BYTES, locale);

  // The file is a convenient way to fill the field. It is never attached to the run.
  async function load(file: File) {
    if (file.size > MAX_JSON_SOURCE_BYTES) {
      setReadError(t("flow_runs_json_error_source", { limit }));
      return;
    }
    const focusAtStart = document.activeElement;
    pending.current = file;
    setReading(true);
    setReadError(null);
    try {
      const bytes = await file.arrayBuffer();
      if (pending.current !== file) return;
      const text = new TextDecoder("utf-8", { fatal: true }).decode(bytes);
      if (!text.trim()) {
        setReadError(t("flow_runs_json_error_required"));
        return;
      }
      // The picker disappears on success. Pointer activation can leave focus
      // on the enclosing dialog. Never pull it back from another control.
      const active = document.activeElement;
      const handOff =
        field.current?.contains(active) ||
        (active === focusAtStart && active?.contains(field.current));
      onChange(text);
      announce(t("flow_runs_json_loaded", { label }));
      if (handOff) area.current?.focus();
    } catch {
      if (pending.current === file) setReadError(t("flow_runs_json_file_error"));
    } finally {
      if (pending.current === file) {
        pending.current = null;
        setReading(false);
      }
    }
  }

  return (
    <div ref={field} id={structuredAnchor(formId, name)} className="flex min-w-0 flex-col gap-2">
      <TextArea
        ref={area}
        label={label}
        description={multiple ? undefined : t("flow_runs_json_hint")}
        value={value}
        onChange={(next) => {
          pending.current = null;
          setReading(false);
          setReadError(null);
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
      {!value && (
        <FileInput
          label={t("flow_runs_json_file", { label })}
          isLabelHidden
          value={null}
          placeholder={t("flow_runs_json_from_file")}
          accept=".json,application/json"
          width="100%"
          isLoading={reading}
          onChange={(files) => {
            const file = Array.isArray(files) ? files[0] : files;
            if (file) void load(file);
          }}
          status={readError ? { type: "error", message: readError } : undefined}
        />
      )}
    </div>
  );
}

export function StructuredPreview({ value }: { value: JsonValueInput }) {
  const t = useTranslations();
  const [open, setOpen] = useState(false);
  const preview = open ? JSON.stringify(value) : "";
  const limit = 4000;
  const description = Array.isArray(value)
    ? t("flow_runs_json_array", { count: value.length })
    : t("flow_runs_json_object", { count: Object.keys(value).length });
  return (
    <Collapsible
      isOpen={open}
      onOpenChange={setOpen}
      trigger={
        <span className="block py-2 text-start text-sm pointer-coarse:py-3">{description}</span>
      }
    >
      {preview && (
        <pre className="text-ax-text m-0 py-2 font-mono text-sm wrap-anywhere whitespace-pre-wrap">
          {preview.slice(0, limit)}
        </pre>
      )}
      {preview.length > limit && (
        <p className="text-ax-text-secondary m-0 text-sm">{t("flow_runs_json_short_preview")}</p>
      )}
    </Collapsible>
  );
}
