import type { App, AppRun } from "@eneo/eneo-js";
import { onDestroy } from "svelte";
import { fromStore, get, toStore } from "svelte/store";
import { page } from "$app/state";
import { toast } from "$lib/components/toast";
import { getEneo } from "$lib/core/Eneo";
import { getErrorMessage } from "$lib/core/errors";
import { initAttachmentManager } from "$lib/features/attachments/AttachmentManager";
import { getAppAttachmentRulesStore } from "$lib/features/attachments/getAttachmentRules";
import { m } from "$lib/paraglide/messages";

// Long enough to read what has to be done before the app can run; the close button ends it sooner.
const REFUSAL_TOAST_DURATION_MS = 15_000;

/**
 * Inputs and submission for a run of the app in the current page data. Sets up the
 * `AttachmentManager` the input components read, with rules that follow the app.
 *
 * The page stays when another app is opened. It needs `{#key}` on the app's id around the
 * component that calls this, so that what is entered for one app never goes to another. As long
 * as the app is open it has to keep that component, also while something else is shown.
 *
 * __NOTE__: Can only be called during component initialisation.
 */
export function createAppRun(onCreated: (run: AppRun, app: App) => void) {
  const eneo = getEneo();
  const app = $derived(page.data.app as App);

  const {
    clearUploads,
    state: { attachments, isUploading }
  } = initAttachmentManager({
    eneo,
    options: { rules: getAppAttachmentRulesStore(toStore(() => app)) }
  });
  const currentAttachments = fromStore(attachments);

  let text = $state<string | null>(null);
  const files = $derived(
    currentAttachments.current.map((a) => a.fileRef).filter((file) => file !== undefined)
  );
  const hasData = $derived(files.length > 0 || !!text);
  // Why the app cannot be run. Said instead of asking for input, so nobody records a meeting for it.
  const refusal = $derived.by(() => {
    if (app.completion_model === null) return m.no_completion_model_description();
    const takesAudio = app.input_fields.some((field) => field.type.startsWith("audio"));
    return takesAudio && !app.transcription_model?.usable_in_space ? m.eneo_error_9100() : null;
  });
  const dragDropEnabled = $derived(
    refusal === null && app.input_fields.some((field) => field.type.includes("upload"))
  );

  let isDragging = $state(false);
  let isSubmitting = $state(false);
  let isOpen = true;
  onDestroy(() => {
    isOpen = false;
    // Nobody can send in what has not arrived yet, or stop it, once this is gone.
    for (const { status, remove } of currentAttachments.current)
      if (status !== "completed") remove();
  });

  async function submit() {
    if (!hasData) {
      toast.warning(m.input_required_to_run_app());
      return;
    }
    if (get(isUploading)) {
      toast.warning(m.template_uploads_in_progress());
      return;
    }

    try {
      isSubmitting = true;
      const run = await eneo.apps.runs.create({
        app,
        inputs: { files: files.map(({ id }) => ({ id })), text }
      });
      text = null;
      clearUploads();
      isSubmitting = false;
      // Whoever has left the app meanwhile stays where they are. The run is among its results.
      if (isOpen) onCreated(run, app);
    } catch (err) {
      console.error(err);
      toast.error(getErrorMessage(err), { duration: REFUSAL_TOAST_DURATION_MS });
      isSubmitting = false;
    }
  }

  return {
    get app() {
      return app;
    },
    get text() {
      return text;
    },
    set text(value: string | null) {
      text = value;
    },
    get hasData() {
      return hasData;
    },
    get refusal() {
      return refusal;
    },
    get isSubmitting() {
      return isSubmitting;
    },
    get isDragging() {
      return isDragging;
    },
    set isDragging(value: boolean) {
      isDragging = value;
    },
    /** `dragenter` handler for the view: shows the drop area when the app takes uploads. */
    onDragEnter(event: DragEvent) {
      if (!dragDropEnabled) return;
      event.preventDefault();
      isDragging = true;
    },
    submit
  };
}
