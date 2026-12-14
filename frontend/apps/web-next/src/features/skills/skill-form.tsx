import { useTranslations } from "use-intl";
import { useAnnounce } from "@astryxdesign/core/hooks";
import { KEYBOARD } from "@/components/astryx/keyboard-hints";
import type { ReferenceCatalog } from "@eneo/skill-instructions";
import { SkillInstructionEditor } from "./skill-instruction-editor";
import {
  useCallback,
  useEffect,
  useId,
  useRef,
  useState,
  type ReactNode,
  type SubmitEvent
} from "react";
import {
  FieldProblem,
  fieldProblemProps,
  revealProblems
} from "@/components/composites/field-problem";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Textarea } from "@/components/ui/textarea";
import { ListError } from "@/components/composites/query-state";
import { LeaveConfirmation } from "@/components/composites/leave-confirmation";
import {
  deriveSkillSlug,
  normalizedSkillContent,
  type SkillContent,
  type SkillCreation
} from "./skill-model";

type Revision = SkillContent & { id: string; revision_number: number };

type Props = {
  referenceCatalog?: ReferenceCatalog;
  referencePickerInline?: boolean;
  onLeave?: () => void;
} & (
  | {
      mode: "create";
      createLabel?: string;
      onSubmit: (value: SkillCreation) => Promise<void>;
      initialValue?: never;
      onDirtyChange?: (dirty: boolean) => void;
    }
  | {
      mode: "revision";
      onSubmit: (value: SkillContent) => Promise<Revision>;
      initialValue: Revision;
      afterSave?: ReactNode;
      onDirtyChange?: (dirty: boolean) => void;
    }
);

export function SkillForm(props: Props) {
  const t = useTranslations();
  const onDirtyChange = props.onDirtyChange;
  const id = useId();
  const initial = props.mode === "revision" ? props.initialValue : null;
  const announce = useAnnounce();
  const saveButton = useRef<HTMLButtonElement>(null);
  const initialDraft = {
    display_name: initial?.display_name ?? "",
    description: initial?.description ?? "",
    instructions: initial?.instructions ?? "",
    slug: deriveSkillSlug(initial?.display_name ?? "")
  };
  const [draft, setDraft] = useState(initialDraft);
  const [baseline, setBaseline] = useState(initialDraft);
  const [sourceId, setSourceId] = useState(initial?.id);
  const [slugCustomized, setSlugCustomized] = useState(false);
  const { display_name: name, description, instructions, slug } = draft;
  const setInstructions = useCallback((instructions: string) => {
    setDraft((current) => ({ ...current, instructions }));
  }, []);
  const [attempted, setAttempted] = useState(false);
  const [busy, setBusy] = useState(false);
  const [receipt, setReceipt] = useState<{ id?: string; message: string } | null>(null);
  const [error, setError] = useState<unknown>(null);
  const dirty =
    name !== baseline.display_name ||
    description !== baseline.description ||
    instructions !== baseline.instructions ||
    (props.mode === "create" && slug !== baseline.slug);

  const cleanRevision = props.mode === "revision" && !dirty;
  const saveStatus = dirty
    ? t("skills_form_unsaved_status")
    : (receipt?.message ?? (cleanRevision ? t("form_nothing_to_save") : null));

  // Refresh the discard target when the server version changes. Keep an
  // in-progress edit and preserve the focused control across that refresh.
  if (initial?.id !== sourceId) {
    setSourceId(initial?.id);
    if (!dirty) setDraft(initialDraft);
    if (receipt?.id !== initial?.id) setReceipt(null);
    setBaseline(initialDraft);
    setAttempted(false);
    setError(null);
  }

  useEffect(() => onDirtyChange?.(dirty), [dirty, onDirtyChange]);

  const required = (value: string) => (attempted && !value.trim() ? t("required_field") : null);
  const nameProblem = required(name);
  const descriptionProblem = required(description);
  const instructionsProblem = required(instructions);
  const slugProblem = required(slug);

  async function submit(event: SubmitEvent<HTMLFormElement>) {
    event.preventDefault();
    if (busy || cleanRevision) return;
    setError(null);
    const content = normalizedSkillContent({
      display_name: name,
      description,
      instructions
    });
    const submittedSlug = slug.trim();
    const firstProblem = !content.display_name
      ? `${id}-name`
      : !content.description
        ? `${id}-description`
        : !content.instructions
          ? `${id}-instructions`
          : props.mode === "create" && !submittedSlug
            ? `${id}-slug`
            : null;
    if (firstProblem) {
      revealProblems(() => setAttempted(true), firstProblem);
    } else {
      setAttempted(true);
      setBusy(true);
      try {
        let message;
        let savedId: string | undefined;
        if (props.mode === "create") {
          await props.onSubmit({ ...content, slug: submittedSlug });
          message = t("skills_form_saved_status");
        } else {
          const revision = await props.onSubmit(content);
          savedId = revision.id;
          message = t("skills_version_saved", { version: revision.revision_number });
        }
        const saved = { ...content, slug: submittedSlug };
        setDraft(saved);
        setBaseline(saved);
        setAttempted(false);
        setReceipt({ id: savedId, message });
        announce(message);
      } catch (cause) {
        setError(cause);
      } finally {
        setBusy(false);
      }
    }
  }

  function discard() {
    if (busy) return;
    saveButton.current?.focus();
    setDraft(baseline);
    setSlugCustomized(baseline.slug !== deriveSkillSlug(baseline.display_name));
    setReceipt(null);
    announce(t("skills_changes_discarded"));
    setAttempted(false);
    setError(null);
  }

  return (
    <>
      <form
        className="flex max-w-2xl flex-col gap-6"
        onSubmit={(event) => void submit(event)}
        noValidate
        aria-busy={busy}
      >
        <div className="flex flex-col gap-6">
          <div className="space-y-2">
            <Label htmlFor={`${id}-name`}>{t("skills_display_name_label")}</Label>
            <Input
              id={`${id}-name`}
              value={name}
              maxLength={200}
              required
              disabled={busy}
              {...fieldProblemProps(`${id}-name`, nameProblem)}
              onChange={(event) => {
                const display_name = event.target.value;
                setDraft((current) => ({
                  ...current,
                  display_name,
                  slug:
                    props.mode === "create" && !slugCustomized
                      ? deriveSkillSlug(display_name)
                      : current.slug
                }));
              }}
            />
            <FieldProblem id={`${id}-name`} problem={nameProblem} />
          </div>
          <div className="space-y-2">
            <Label htmlFor={`${id}-description`}>{t("skills_description_label")}</Label>
            <Textarea
              id={`${id}-description`}
              value={description}
              rows={3}
              maxLength={1024}
              required
              disabled={busy}
              {...fieldProblemProps(
                `${id}-description`,
                descriptionProblem,
                `${id}-description-hint`
              )}
              onChange={(event) => setDraft({ ...draft, description: event.target.value })}
            />
            <p id={`${id}-description-hint`} className="text-muted-foreground text-xs">
              {t("skills_description_description")}
            </p>
            <FieldProblem id={`${id}-description`} problem={descriptionProblem} />
          </div>
          <div className="space-y-2">
            <Label htmlFor={`${id}-instructions`}>{t("skills_instructions_label")}</Label>
            {props.referenceCatalog ? (
              <SkillInstructionEditor
                id={`${id}-instructions`}
                value={instructions}
                onChange={setInstructions}
                disabled={busy}
                invalid={Boolean(instructionsProblem)}
                describedBy={`${id}-instructions-problem`}
                catalog={props.referenceCatalog}
                inlinePicker={props.referencePickerInline}
              />
            ) : (
              <Textarea
                id={`${id}-instructions`}
                value={instructions}
                rows={props.mode === "create" ? 8 : 12}
                className="max-h-[50dvh] min-h-48 overflow-y-auto font-mono text-base pointer-fine:text-sm"
                required
                disabled={busy}
                {...fieldProblemProps(`${id}-instructions`, instructionsProblem)}
                onChange={(event) => setInstructions(event.target.value)}
              />
            )}
            {!props.referenceCatalog && (
              <p className="text-muted-foreground text-xs">
                {t("skills_instructions_description")}
              </p>
            )}
            <FieldProblem id={`${id}-instructions`} problem={instructionsProblem} />
          </div>
          {props.mode === "create" && (
            <details className="rounded-lg border p-4">
              <summary className="cursor-pointer text-sm font-medium">
                {t("skills_advanced_options")}
              </summary>
              <div className="mt-4 space-y-2">
                <Label htmlFor={`${id}-slug`}>{t("skills_slug_label")}</Label>
                <Input
                  id={`${id}-slug`}
                  value={slug}
                  maxLength={64}
                  autoComplete="off"
                  {...KEYBOARD.identifier}
                  required
                  disabled={busy}
                  {...fieldProblemProps(`${id}-slug`, slugProblem)}
                  onChange={(event) => {
                    setDraft({ ...draft, slug: event.target.value });
                    setSlugCustomized(true);
                  }}
                />
                <p className="text-muted-foreground text-xs">{t("skills_slug_description")}</p>
                <FieldProblem id={`${id}-slug`} problem={slugProblem} />
              </div>
            </details>
          )}
          {error != null && (
            <ListError
              error={error}
              title={t(
                props.mode === "create"
                  ? "skills_form_error_title"
                  : "skills_revision_form_error_title"
              )}
            />
          )}
        </div>
        <div className="flex min-w-0 flex-wrap items-center justify-between gap-3 border-t py-3">
          <p id={`${id}-save-status`} className="text-muted-foreground text-sm">
            {saveStatus}
          </p>
          <div className="flex min-w-0 flex-wrap gap-2">
            {dirty && (
              <Button
                type="button"
                variant="outline"
                aria-disabled={busy || undefined}
                onClick={discard}
              >
                {t(props.mode === "revision" ? "skills_discard_text" : "discard_all_changes")}
              </Button>
            )}
            {/* Busy, it stays enabled so it keeps focus; submit() ignores a second press. */}
            <Button
              ref={saveButton}
              type="submit"
              variant={cleanRevision ? "secondary" : "default"}
              className="aria-disabled:hover:bg-secondary aria-disabled:cursor-default"
              aria-disabled={cleanRevision || undefined}
              aria-describedby={saveStatus ? `${id}-save-status` : undefined}
              aria-busy={busy || undefined}
            >
              {busy
                ? t(props.mode === "create" ? "skills_creating" : "saving")
                : props.mode === "create"
                  ? (props.createLabel ?? t("skills_create_action"))
                  : t("skills_save_version")}
            </Button>
            {cleanRevision && receipt && props.afterSave}
          </div>
        </div>
      </form>
      <LeaveConfirmation
        pathnameOnly={props.mode === "revision"}
        active={dirty}
        onLeave={props.onLeave}
      />
    </>
  );
}
