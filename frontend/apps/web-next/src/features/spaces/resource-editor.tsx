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
import { useTranslations } from "use-intl";
import { LeaveConfirmation } from "@/components/composites/leave-confirmation";
import { PageSaveBar } from "@/components/composites/page-save-bar";
import {
  SaveStatusProvider,
  type TrackedStatus,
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
  patch: Changes | null;
  problem?: FieldProblem;
  reset: (saved: boolean) => void;
};
type Draft = {
  fields: ReadonlyMap<string, Edit>;
  register: (key: string, edit: Edit) => () => void;
  changes: Changes;
  save: () => Promise<void>;
  /** The fields in the request under way, which its answer can overwrite. */
  submitted: ReadonlySet<string> | null;
};

const DraftContext = createContext<Draft | null>(null);

/** One mounted editor per resource. Neither edits nor retries enter the query cache. */
export function ResourceEditor({
  save,
  children
}: {
  save: (changes: Changes) => Promise<unknown>;
  children: ReactNode;
}) {
  const [fields, setFields] = useState(() => new Map<string, Edit>());
  const [status, setStatus] = useState<"saving" | "retrying" | "error" | null>(null);
  const [submitted, setSubmitted] = useState<ReadonlySet<string> | null>(null);
  const register = useCallback((key: string, edit: Edit) => {
    setFields((current) => new Map(current).set(key, edit));
    return () =>
      setFields((current) => {
        if (current.get(key) !== edit) return current;
        const next = new Map(current);
        next.delete(key);
        return next;
      });
  }, []);

  const statuses: Record<string, TrackedStatus> = {};
  const changes: Changes = {};
  for (const [key, edit] of fields) {
    if (!edit.patch) continue;
    statuses[key] = "dirty";
    Object.assign(changes, edit.patch);
  }
  if (status === "error" && !Object.keys(statuses).length) setStatus(null);
  if (status) statuses["editor-save"] = status;

  async function saveSnapshot() {
    setStatus(status === "error" ? "retrying" : "saving");
    setSubmitted(new Set([...fields].flatMap(([key, edit]) => (edit.patch ? [key] : []))));
    try {
      await save(changes);
    } catch (error) {
      setStatus("error");
      setSubmitted(null);
      throw error;
    }
    for (const edit of fields.values()) edit.reset(edit.patch !== null);
    setStatus(null);
    setSubmitted(null);
  }
  return (
    <DraftContext.Provider value={{ fields, register, changes, save: saveSnapshot, submitted }}>
      <SaveStatusProvider controlled={statuses} warnBeforeUnload={false}>
        {children}
      </SaveStatusProvider>
    </DraftContext.Provider>
  );
}

/** Other sections can preview dependent choices without changing query data. */
export function useEditorChanges(): Changes {
  return useContext(DraftContext)?.changes ?? {};
}

/** Read the server value until edited. Keep later keystrokes, even a return
 * to the original text, while the submitted snapshot is in flight. */
export function useEditorField<T>({
  key,
  value: saved,
  clean = (value) => value,
  patch,
  equals = Object.is,
  enabled = true,
  problem,
  onSaved,
  onDiscard
}: {
  key: string;
  value: T;
  /** What is saved of the value as it is typed, such as a name without the spaces around it. */
  clean?: (value: T) => T;
  patch: (value: T) => Changes;
  equals?: (a: T, b: T) => boolean;
  /** Keep a temporarily hidden selection until Save or Discard, but omit it from the request. */
  enabled?: boolean;
  problem?: (value: T) => string | FieldProblem | undefined;
  onSaved?: (value: T) => void;
  onDiscard?: (value: T) => void;
}) {
  const editor = useContext(DraftContext);
  const register = editor?.register;
  type FieldEdit = {
    value: T;
    cleaned: T;
    /** The server's value it replaces. */
    from: T;
    equals: (a: T, b: T) => boolean;
    patch: Changes;
    onSaved?: (value: T) => void;
    onDiscard?: (value: T) => void;
  };
  const [edit, setEdit] = useState<FieldEdit | null>(null);
  // The mutation can resolve before the new query data renders. Until the
  // source changes, compare later keystrokes to what was actually submitted.
  const [confirmed, setConfirmed] = useState<{ from: T; value: T } | null>(null);
  const waiting = confirmed && equals(saved, confirmed.from);
  if (confirmed && !waiting) setConfirmed(null);
  const base = waiting ? confirmed.value : saved;
  const value = edit ? edit.value : base;
  const dirty = edit !== null && (editor?.submitted?.has(key) || !equals(value, base));
  if (edit && !dirty) setEdit(null);
  // An earlier save or someone else's change arrived while this one was being typed.
  else if (edit && !equals(saved, edit.from)) setEdit({ ...edit, from: saved });

  // Finish the matching registration in the same update as the save. The
  // latest value can equal the submitted one even after several keystrokes.
  const latest = useRef<{ edit: FieldEdit; unregister: () => void } | null>(null);
  // Register only mounted changes. A hidden phone section stays mounted.
  const issue = enabled && dirty ? problem?.(value) : undefined;
  const id = typeof issue === "string" ? key : issue?.id;
  const message = typeof issue === "string" ? issue : issue?.message;
  useLayoutEffect(() => {
    if (!register || !dirty || !edit) return;
    const unregister = register(key, {
      patch: enabled ? edit.patch : null,
      problem: id && message ? { id, message } : undefined,
      reset(saved) {
        if (saved) {
          setConfirmed({ from: edit.from, value: edit.cleaned });
          edit.onSaved?.(edit.value);
        } else edit.onDiscard?.(edit.value);
        const active = latest.current;
        // Later keystrokes are saved too when they ended on what was sent, or
        // on how it was saved. "New " after "New" is the start of another word.
        const isSaved = (value: T) =>
          saved && (edit.equals(value, edit.value) || edit.equals(value, edit.cleaned));
        if (active && (active.edit === edit || isSaved(active.edit.value))) {
          active.unregister();
          setEdit((current) => (current === active.edit ? null : current));
        }
      }
    });
    latest.current = { edit, unregister };
    return () => {
      latest.current = null;
      unregister();
    };
  }, [register, key, dirty, edit, id, message, enabled]);

  return {
    value,
    dirty,
    setValue(next: T) {
      const cleaned = clean(next);
      setEdit({
        value: next,
        cleaned,
        from: saved,
        equals,
        patch: patch(cleaned),
        onSaved,
        onDiscard
      });
    }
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
  return !!editor?.submitted;
}

export function EditorSaveBar() {
  const editor = useContext(DraftContext);
  const statuses = useSaveStatuses();
  const t = useTranslations();
  const announce = useAnnounce();
  const [submitted, setSubmitted] = useState(false);
  const rescue = useFocusRescue();
  const status = useRef<HTMLSpanElement>(null);
  const submitting = useRef<{ left: boolean } | null>(null);
  if (!editor) throw new Error("EditorSaveBar requires ResourceEditor");
  const { fields, changes, save } = editor;
  const saving = editor.submitted !== null;
  const dirty = Object.keys(changes).length > 0;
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
    try {
      await save();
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
      toastApiError(error, t);
      return;
    } finally {
      submitting.current = null;
    }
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
