import { useMutation } from "@tanstack/react-query";
import { AppWindow, Play, Upload } from "lucide-react";
import { useRouter } from "@/lib/navigation";
import { useTranslations } from "use-intl";
import { useEffect, useRef, useState } from "react";
import { useAnnounce } from "@astryxdesign/core/hooks";
import {
  FieldProblem,
  fieldProblemProps,
  revealProblems
} from "@/components/composites/field-problem";
import { iconUrl } from "@/components/composites/icon-field";
import { DockedActions } from "@/components/shell/docked-actions";
import { Button } from "@/components/ui/button";
import { browserApi } from "@/lib/api/browser";
import { unwrap } from "@/lib/api/errors";
import { toastApiError } from "@/lib/api/toast";
import { useFocusRescue } from "@/lib/focus-rescue";
import { useAnnounceChange } from "@/lib/hooks/use-announce-change";
import { cn } from "@/lib/utils";
import { useJobs } from "@/features/jobs/use-jobs";
import { takesAudio, type App } from "../apps";
import { AppInputs } from "./app-inputs";
import { releasePreviews } from "@/features/files/use-file-uploads";
import { useAppRunInputs, type RunFile } from "./use-app-run";
import { useHeldFields } from "./use-held-fields";
import { useFileDrop } from "@/features/files/use-file-drop";
import { inputFieldRules } from "@/features/files/upload-plan";

/**
 * The "run" surface of an app: its identity, the dynamic input form, and a
 * submit that creates a run and forwards to the result page.
 */
export function RunView({
  app,
  resultHref,
  runActive,
  onRecordingChange
}: {
  runActive: boolean;
  app: App;
  resultHref: (runId: string) => string;
  onRecordingChange?: (recording: boolean) => void;
}) {
  const t = useTranslations();
  const router = useRouter();
  const { trackJob } = useJobs();
  const inputs = useAppRunInputs();
  const [holdsRecording, setHoldsRecording] = useState(false);
  const holds = inputs.hasInput || holdsRecording;

  const icon = iconUrl(app.icon_id);
  const run = useMutation({
    mutationFn: ({ files, text }: { files: RunFile[]; text: string }) =>
      unwrap(
        browserApi.POST("/api/v1/apps/{id}/runs/", {
          params: { path: { id: app.id } },
          body: {
            files: files.flatMap((file) => (file.fileId ? [{ id: file.fileId }] : [])),
            text: text.trim() || null
          }
        })
      ),
    onSuccess: (_created, submittedInputs) => {
      trackJob();
      releasePreviews(submittedInputs.files);
      inputs.setText((current) => (current === submittedInputs.text ? "" : current));
    },
    onError: (error, submittedInputs) => {
      inputs.restoreFiles(submittedInputs.files);
      toastApiError(error, t);
    }
  });

  // A run that is refused gives its files back, so the fields wait for the answer as well.
  const { fields, outdated } = useHeldFields(app.input_fields, holds || run.isPending);
  // Said instead of asking for input, so nobody records audio that cannot be run.
  const blockedReason =
    outdated && !run.isPending
      ? t("app_input_changed")
      : !app.completion_model
        ? t("no_completion_model_description")
        : takesAudio(app.input_fields) && !app.transcription_model?.usable_in_space
          ? t("eneo_error_9100")
          : null;
  const blocked = blockedReason !== null;
  useAnnounceChange(blockedReason);

  // Removing the last of what a blocked form holds also removes the button that did it.
  const group = useRef<HTMLDivElement>(null);
  const rescueFocus = useFocusRescue();
  const heldBlocked = useRef(false);
  useEffect(() => {
    if (heldBlocked.current && !holds) rescueFocus(group.current);
    heldBlocked.current = blocked && holds;
  }, [blocked, holds, rescueFocus]);

  const dropField = fields.find((field) =>
    ["text-upload", "audio-upload", "image-upload"].includes(field.type)
  );
  const { dragging, handlers } = useFileDrop(
    (files) => {
      if (!blocked && dropField) void inputs.addFiles(files, inputFieldRules(dropField));
    },
    { enabled: !blocked && dropField !== undefined }
  );
  const announce = useAnnounce();
  useEffect(() => {
    if (dragging) announce(t("drop_files_here_upload", { appName: app.name }));
  }, [dragging, announce, t, app.name]);

  const [submitted, setSubmitted] = useState(false);
  const [waitNoticed, setWaitNoticed] = useState(false);
  const inputProblem =
    submitted && !blocked && !inputs.hasInput ? t("input_data_required_tooltip") : null;

  // Submit is never disabled: without input the problem shows at the inputs,
  // and focus moves to the first; while files upload, it asks to wait.
  function submit() {
    if (run.isPending) return;
    if (!inputs.hasInput) {
      revealProblems(
        () => setSubmitted(true),
        document.getElementById("app-run-inputs")?.querySelector<HTMLElement>("textarea, button")
      );
      return;
    }
    if (inputs.uploading) {
      setWaitNoticed(true);
      return;
    }
    setWaitNoticed(false);
    run.mutate(
      { files: inputs.detachFiles(), text: inputs.text },
      // Here, so that it is not done for someone who has left the app meanwhile.
      { onSuccess: (created) => router.push(resultHref(created.id)) }
    );
  }

  return (
    // On a tablet and up the card starts on the page's left line, under the heading and the tabs,
    // rather than floating centred like a dialog.
    <div
      className="phone:p-0 wide:items-start wide:px-0 flex w-full flex-1 flex-col items-center justify-center p-4"
      {...handlers}
    >
      {dragging && (
        <div className="bg-ax-surface border-ax-accent pointer-events-none fixed inset-0 z-50 flex flex-col items-center justify-center gap-4 border-2 p-6 text-center">
          <Upload className="text-ax-text-secondary size-10" />
          <p className="max-w-full text-xl font-semibold break-words">
            {t("drop_files_here_upload", { appName: app.name })}
          </p>
        </div>
      )}
      <div className="border-border bg-card phone:max-w-none phone:rounded-none phone:border-0 phone:bg-transparent phone:p-0 phone:shadow-none flex w-full max-w-[64ch] flex-col gap-4 rounded-xl border p-4 shadow-lg">
        <div className="phone:pt-0 flex flex-col items-center gap-3 pt-2">
          {/* The page's own heading names the app at every width (both pages that show this
              have it as their h1), so the card does not repeat it; on a phone the icon gives
              the field its width back too. */}
          <span className="bg-muted text-muted-foreground phone:hidden flex size-16 items-center justify-center overflow-hidden rounded-2xl">
            {icon ? (
              <img src={icon} alt="" className="size-full object-cover" />
            ) : (
              <AppWindow className="size-8" />
            )}
          </span>
          {app.description && (
            <p className="text-muted-foreground max-w-[50ch] text-center text-sm">
              {app.description}
            </p>
          )}
        </div>

        <div
          ref={group}
          id="app-run-inputs"
          role="group"
          tabIndex={-1}
          aria-label={t("input")}
          className={cn(
            "bg-muted/40 focus-visible:outline-ring flex min-h-[12rem] w-full flex-col items-center justify-center gap-4 rounded-lg border p-6 focus-visible:outline-2 focus-visible:outline-offset-2",
            !blocked && "phone:min-h-0 phone:border-0 phone:bg-transparent phone:p-0"
          )}
          {...fieldProblemProps("app-run-inputs", inputProblem)}
        >
          {blocked && (
            <p className="text-muted-foreground max-w-[50ch] text-center text-sm">
              {blockedReason}
            </p>
          )}
          {/* Kept mounted: an app read again without its model must not throw away a recording. */}
          <AppInputs
            runActive={runActive}
            onRecordingChange={onRecordingChange}
            fields={fields}
            inputs={inputs}
            blocked={blocked}
            onHoldsRecordingChange={setHoldsRecording}
          />
        </div>
        <FieldProblem id="app-run-inputs" problem={inputProblem} />
        {!blocked && (
          <div>
            {/* Never disabled: busy, it keeps focus and a second press is ignored. On a
                phone it is docked at the bottom, under the thumb. */}
            <DockedActions label={t("app_run_actions")}>
              <Button
                size="lg"
                className="w-full"
                aria-busy={run.isPending || undefined}
                onClick={submit}
              >
                <Play className="size-4" />
                {run.isPending ? t("app_run_starting") : t("app_run_start")}
              </Button>
            </DockedActions>
            {/* Always rendered, so the notice is announced when it appears. */}
            <p role="status" className="text-muted-foreground mt-2 text-sm empty:mt-0">
              {waitNoticed && inputs.uploading ? t("form_wait_for_uploads") : ""}
            </p>
          </div>
        )}
      </div>
    </div>
  );
}
