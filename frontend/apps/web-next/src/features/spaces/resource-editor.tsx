import { Button } from "@astryxdesign/core/Button";
import { useAnnounce } from "@astryxdesign/core/hooks";
import {
  createContext,
  useCallback,
  useContext,
  useLayoutEffect,
  useRef,
  useState,
  type ReactNode
} from "react";
import { flushSync } from "react-dom";
import { useTranslations } from "use-intl";
import { LeaveConfirmation } from "@/components/composites/leave-confirmation";
import { PageSaveBar } from "@/components/composites/page-save-bar";
import {
  SaveStatusProvider,
  useSetSaveStatus,
  useSaveStatuses
} from "@/components/composites/save-status";
import type { AssistantUpdate } from "@/features/assistants/editor/use-assistant";
import type { AppUpdate } from "@/features/apps/editor/use-app";
import type { GroupChatUpdate } from "@/features/group-chats/use-group-chat";
import { revealProblems } from "@/components/composites/field-problem";
import { useFocusRescue } from "@/lib/focus-rescue";
import { EneoApiError } from "@/lib/api/errors";
import { toastApiError } from "@/lib/api/toast";

// All three APIs accept partial updates. Each field owns a disjoint part of
// the request, including related values that must be written together.
type Changes = AssistantUpdate & AppUpdate & GroupChatUpdate;
type FieldProblem = { id: string; message: string };
type Edit = {
  patch: Changes;
  problem?: FieldProblem;
  reset: (saved: boolean) => void;
};
type Draft = {
  fields: ReadonlyMap<string, Edit>;
  register: (key: string, edit: Edit) => () => void;
  save: (changes: Changes) => Promise<unknown>;
  saving: boolean;
  setSaving: (saving: boolean) => void;
};

const DraftContext = createContext<Draft | null>(null);

/** One mounted editor per resource. Neither edits nor retries enter the query cache. */
export function ResourceEditor({ save, children }: { save: Draft["save"]; children: ReactNode }) {
  const [fields, setFields] = useState(() => new Map<string, Edit>());
  const register = useCallback((key: string, edit: Edit) => {
    setFields((current) => new Map(current).set(key, edit));
    return () =>
      setFields((current) => {
        const next = new Map(current);
        next.delete(key);
        return next;
      });
  }, []);
  const [saving, setSaving] = useState(false);
  return (
    <DraftContext.Provider value={{ fields, register, save, saving, setSaving }}>
      <SaveStatusProvider warnBeforeUnload={false}>{children}</SaveStatusProvider>
    </DraftContext.Provider>
  );
}

/** Other sections can preview dependent choices without changing query data. */
export function useEditorChanges(): Changes {
  const editor = useContext(DraftContext);
  const changes: Changes = {};
  if (editor) for (const edit of editor.fields.values()) Object.assign(changes, edit.patch);
  return changes;
}

/** Read the server value until edited. Keep later keystrokes, even a return
 * to the original text, while the submitted snapshot is in flight. */
export function useEditorField<T>({
  key,
  value: saved,
  patch,
  equals = Object.is,
  enabled = true,
  problem,
  onSaved,
  onDiscard
}: {
  key: string;
  value: T;
  patch: (value: T) => Changes;
  equals?: (a: T, b: T) => boolean;
  /** Keep a temporarily hidden selection until Save or Discard, but omit it from the request. */
  enabled?: boolean;
  problem?: (value: T) => string | FieldProblem | undefined;
  onSaved?: (value: T) => void;
  onDiscard?: (value: T) => void;
}) {
  const editor = useContext(DraftContext);
  const setStatus = useSetSaveStatus();
  const register = editor?.register;
  const [edit, setEdit] = useState<{
    value: T;
    patch: Changes;
    onSaved?: (value: T) => void;
    onDiscard?: (value: T) => void;
  } | null>(null);
  const value = edit ? edit.value : saved;
  const dirty = edit !== null && !equals(value, saved);
  if (edit && !dirty && !editor?.saving) setEdit(null);

  // Register only mounted changes. A hidden phone section stays mounted.
  const issue = enabled && dirty ? problem?.(value) : undefined;
  const id = typeof issue === "string" ? key : issue?.id;
  const message = typeof issue === "string" ? issue : issue?.message;
  useLayoutEffect(() => {
    if (!register || !dirty || !edit) return;
    return register(key, {
      patch: enabled ? edit.patch : {},
      problem: id && message ? { id, message } : undefined,
      reset(saved) {
        if (saved) edit.onSaved?.(edit.value);
        else edit.onDiscard?.(edit.value);
        setEdit((current) => (current === edit ? null : current));
      }
    });
  }, [register, key, dirty, edit, id, message, enabled]);

  useLayoutEffect(() => {
    if (!enabled || !dirty) return;
    setStatus?.(key, "dirty");
    return () => setStatus?.(key, null);
  }, [dirty, enabled, key, setStatus]);

  return {
    value,
    dirty,
    setValue: (next: T) => setEdit({ value: next, patch: patch(next), onSaved, onDiscard })
  };
}

/** Prevent a partial save while an icon or attachment is being uploaded. */
export function useEditorUpload(key: string, uploading: boolean) {
  const editor = useContext(DraftContext);
  const setStatus = useSetSaveStatus();
  useLayoutEffect(() => {
    if (!uploading) return;
    setStatus?.(key, "uploading");
    return () => setStatus?.(key, null);
  }, [key, uploading, setStatus]);
  return editor?.saving ?? false;
}

export function EditorSaveBar() {
  const editor = useContext(DraftContext);
  const statuses = useSaveStatuses();
  const changes = useEditorChanges();
  const setStatus = useSetSaveStatus();
  const t = useTranslations();
  const announce = useAnnounce();
  const [submitted, setSubmitted] = useState(false);
  const rescue = useFocusRescue();
  const status = useRef<HTMLSpanElement>(null);
  const submitting = useRef<{ left: boolean } | null>(null);
  const dirty = Object.keys(changes).length > 0;
  useLayoutEffect(() => {
    if (statuses["editor-save"] === "error" && !dirty) setStatus?.("editor-save", null);
  }, [statuses, dirty, setStatus]);
  if (!editor) throw new Error("EditorSaveBar requires ResourceEditor");
  const { fields, save, saving, setSaving } = editor;
  const invalid = [...fields.values()].find((edit) => edit.problem)?.problem;
  const uploading = Object.values(statuses).includes("uploading");
  const active = dirty || saving || uploading;
  const failed = statuses["editor-save"] === "error";
  if (!active && submitted) setSubmitted(false);

  function restoreFocus() {
    rescue(() => {
      for (const id of [...fields.keys()].reverse()) {
        const field = document.getElementById(id);
        if (field?.matches(":is(input,textarea,button):enabled") && field.getClientRects().length)
          return field;
      }
      const controls = document.querySelectorAll<HTMLElement>(
        "[data-editor-section] :is(input,textarea,button):enabled, [data-editor-index] a"
      );
      return [...controls].find((control) => control.getClientRects().length > 0) ?? null;
    });
  }

  function abandon() {
    if (submitting.current) {
      submitting.current.left = true;
      return;
    }
    for (const edit of fields.values()) edit.reset(false);
  }

  function discard() {
    if (uploading || submitting.current || !window.confirm(t("confirm_discard"))) return;
    restoreFocus();
    abandon();
    setSubmitted(false);
    setStatus?.("editor-save", null);
    announce(t("form_changes_discarded"));
  }

  async function submit() {
    if (uploading || submitting.current || !dirty) return;
    const edits = [...fields.values()];
    if (invalid) {
      const field = document.getElementById(invalid.id);
      const target =
        field && field.getClientRects().length && !field.matches(":disabled")
          ? field
          : status.current;
      revealProblems(() => setSubmitted(true), target);
      return;
    }
    const request = { left: false };
    submitting.current = request;
    setSubmitted(false);
    setSaving(true);
    setStatus?.("editor-save", "saving");
    try {
      await save(changes);
    } catch (error) {
      // Only a definitive rejection lets us release abandoned uploads. A lost
      // response could mean the server is still attaching them.
      if (
        request.left &&
        error instanceof EneoApiError &&
        [400, 403, 404, 409, 422].includes(error.status)
      ) {
        for (const edit of edits) edit.reset(false);
      }
      setStatus?.("editor-save", "error");
      toastApiError(error, t);
      return;
    } finally {
      submitting.current = null;
      setSaving(false);
    }
    // The saved fields first: were they still unsaved when the save ends, the
    // header would go from saving to unsaved to saved, and not announce the save.
    flushSync(() => {
      for (const edit of edits) edit.reset(true);
    });
    setStatus?.("editor-save", null);
    if (!request.left) restoreFocus();
  }

  return (
    <>
      <LeaveConfirmation
        active={active}
        onLeave={abandon}
        pathnameOnly
        title={saving ? t("editor_saving_leave_title") : undefined}
        description={saving ? t("editor_saving_leave_description") : undefined}
        confirmLabel={saving ? t("editor_saving_leave_confirm") : undefined}
      />
      {(dirty || saving) && (
        <PageSaveBar
          label={t("editor_unsaved")}
          className="phone:w-[calc(100%-2rem)] w-[calc(100%-3rem)] max-w-[71rem] self-center"
        >
          <span ref={status} id="editor-save" tabIndex={-1} className="text-sm">
            {uploading ? (
              t("uploading")
            ) : submitted && invalid ? (
              <a href={"#" + invalid.id} className="underline">
                {invalid.message}
              </a>
            ) : (
              t(failed ? "save_failed" : "editor_save_hint")
            )}
          </span>
          <div className="ms-auto flex flex-wrap gap-2">
            <Button
              label={t("discard")}
              onClick={discard}
              aria-disabled={saving || uploading || undefined}
            />
            <Button
              label={t("save")}
              variant="primary"
              isLoading={saving || uploading}
              isInterruptible
              onClick={() => void submit()}
            />
          </div>
        </PageSaveBar>
      )}
    </>
  );
}
