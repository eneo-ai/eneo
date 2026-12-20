import { useAnnounce } from "@astryxdesign/core/hooks";
import {
  createFlowRuntimeUploadTimeoutController,
  type FlowRuntimeUploadTimeoutEvent
} from "@eneo/eneo-js/flows/runtime-upload-policy";
import { useLocale, useTranslations } from "use-intl";
import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import { API_BASE, onBrowserApiRequest, onRawRefusal } from "@/lib/api/base";
import { apiErrorFromResponse, EneoApiError } from "@/lib/api/errors";
import { formatBytes } from "@/lib/format";
import type { Schema } from "@/lib/api/models";
import { measureAudioSeconds } from "./audio-length";
import { formatSeconds } from "./run-format";
import { UploadRetries } from "./recording/upload-retry";
import {
  documentTextIssue,
  excludedRecordingParts,
  matchesUpload,
  stays,
  uploadCapacity,
  type RecordingPartInfo,
  type UploadEntry,
  type UploadsByStep
} from "./run-contract";
import { refusalText, type Translator } from "./run-messages";
import {
  deleteRuntimeFile,
  type RunCreateRequest,
  type RuntimeInput,
  type UploadedFile
} from "./runs-api";

type UploadPolicy = Schema<"FlowRuntimeUploadPolicyPublic">;

/** Whether a file's type is one the step takes (`type/*` covers the family). */
export function acceptsType(accepted: readonly string[], mimetype: string): boolean {
  if (accepted.length === 0) return true;
  const type = mimetype.split(";", 1)[0]?.trim().toLowerCase() ?? "";
  if (!type) return false;
  return accepted.some((entry) => {
    const allowed = entry.toLowerCase();
    return allowed.endsWith("/*") ? type.startsWith(allowed.slice(0, -1)) : type === allowed;
  });
}

/**
 * Sends one file to a step's runtime upload endpoint with the app's session,
 * reporting progress. XHR rather than fetch, because the core's timeout policy
 * keeps an upload alive while its bytes keep moving, and only XHR reports them.
 */
async function sendFile(
  flowId: string,
  stepId: string,
  file: File,
  policy: UploadPolicy | undefined,
  onProgress: (share: number) => void,
  abort: AbortController
): Promise<UploadedFile> {
  const url = `${API_BASE}/api/v1/flows/${encodeURIComponent(flowId)}/steps/${encodeURIComponent(stepId)}/runtime-files/`;
  const prepared = new Request(new URL(url, window.location.href), {
    method: "POST",
    headers: { accept: "application/json" },
    signal: abort.signal
  });
  let request: Request;
  try {
    request = await onBrowserApiRequest({ request: prepared });
  } catch (error) {
    // The session check did not get through (fetch's network error, its time limit, a busy
    // server): the file did not reach the server and may be sent again. The session gate checks
    // again when it is next sent with the browser online. A refusal (4xx) and the page's end stay
    // as they are.
    const onTheWay =
      error instanceof TypeError || (error instanceof EneoApiError && error.status >= 500);
    throw onTheWay ? new UploadNetworkError() : error;
  }
  request.signal.throwIfAborted();
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    const timeout = createFlowRuntimeUploadTimeoutController({
      fileSizeBytes: file.size,
      policy,
      abortController: abort,
      onTimeout: (event) => reject(new UploadTimeoutError(event))
    });
    const cancel = () => xhr.abort();
    const clear = () => {
      timeout.clear();
      request.signal.removeEventListener("abort", cancel);
    };
    request.signal.addEventListener("abort", cancel, { once: true });
    xhr.upload.onprogress = (event) => {
      timeout.onProgress(event);
      if (event.lengthComputable && event.total > 0) onProgress(event.loaded / event.total);
    };
    xhr.onload = () => {
      clear();
      let body: unknown = null;
      try {
        body = JSON.parse(xhr.responseText);
      } catch {
        // A body that is not JSON leaves only the status to go on.
      }
      const response = new Response(xhr.responseText || null, {
        status: xhr.status,
        headers: new Headers(
          xhr
            .getAllResponseHeaders()
            .trim()
            .split(/[\r\n]+/)
            .filter(Boolean)
            .map((line): [string, string] => {
              const separator = line.indexOf(":");
              return [line.slice(0, separator).trim(), line.slice(separator + 1).trim()];
            })
        )
      });
      void onRawRefusal(response, url)
        .then(() => {
          if (response.ok) resolve(body as UploadedFile);
          else reject(apiErrorFromResponse(response, body));
        })
        .catch(reject);
    };
    xhr.onerror = () => {
      clear();
      reject(new UploadNetworkError());
    };
    xhr.onabort = () => {
      clear();
      reject(request.signal.reason ?? new DOMException("Upload aborted", "AbortError"));
    };
    const body = new FormData();
    body.append("upload_file", file);
    try {
      xhr.open("POST", url);
      request.headers.forEach((value, name) => xhr.setRequestHeader(name, value));
      xhr.send(body);
    } catch (error) {
      clear();
      reject(error);
    }
  });
}

function usedFileIds(uploads: UploadsByStep) {
  const ids = new Set<string>();
  for (const entries of Object.values(uploads)) {
    for (const entry of entries) if (entry.fileId) ids.add(entry.fileId);
  }
  return ids;
}

/** Recordings stay with their recorder, including its local copy and live transcript. */
export function reusableFiles(
  inputs: readonly RuntimeInput[],
  uploads: UploadsByStep,
  target: RuntimeInput,
  reserved = 0
) {
  const selected = uploads[target.step_id] ?? [];
  if (target.max_files != null && selected.filter(stays).length + reserved >= target.max_files)
    return [];
  const seen = new Set(selected.map((entry) => entry.fileId));
  return inputs.flatMap((source) => {
    if (
      source.step_id === target.step_id ||
      (source.input_format === "audio") !== (target.input_format === "audio") ||
      (target.max_duration_seconds != null &&
        (source.max_duration_seconds ?? Infinity) > target.max_duration_seconds)
    )
      return [];
    return (uploads[source.step_id] ?? []).flatMap((entry, index) => {
      if (
        entry.state !== "done" ||
        !entry.fileId ||
        entry.recording ||
        !matchesUpload(entry, source) ||
        documentTextIssue(target, entry) === "error" ||
        seen.has(entry.fileId) ||
        !acceptsType(target.accepted_mimetypes ?? [], entry.mimetype) ||
        (target.max_file_size_bytes != null && entry.size > target.max_file_size_bytes)
      )
        return [];
      seen.add(entry.fileId);
      return [{ entry, source, position: index + 1 }];
    });
  });
}

function forgetRuntimeFile(flowId: string, fileId: string) {
  void deleteRuntimeFile(flowId, fileId).catch(() => {});
}

/** Which of the core's upload timeouts ran out (`event.reason`), and after how long. */
class UploadTimeoutError extends Error {
  readonly event: FlowRuntimeUploadTimeoutEvent;
  constructor(event: FlowRuntimeUploadTimeoutEvent) {
    super(`The upload timed out (${event.reason})`);
    this.name = "UploadTimeoutError";
    this.event = event;
  }
}

/** Svelte's three timeout messages: never started, stalled midway, sent but unanswered. */
const TIMEOUT_KEYS: Record<FlowRuntimeUploadTimeoutEvent["reason"], string> = {
  not_started: "flow_runs_upload_not_started",
  stalled: "flow_runs_upload_stalled",
  server_not_responding: "flow_runs_upload_server_not_responding"
};

class UploadNetworkError extends Error {
  constructor() {
    super("The upload could not reach the server");
    this.name = "UploadNetworkError";
  }
}

/** A failure that may pass: the same file can be sent again (the network, a timeout, a busy server). */
function passes(error: unknown): boolean {
  if (error instanceof UploadTimeoutError || error instanceof UploadNetworkError) return true;
  return (
    error instanceof EneoApiError &&
    (error.status === 408 || error.status === 429 || error.status >= 500)
  );
}

function uploadProblem(error: unknown, input: RuntimeInput, t: Translator, locale: string) {
  if (error instanceof UploadTimeoutError) {
    return t(TIMEOUT_KEYS[error.event.reason], {
      seconds: Math.round(error.event.timeoutMs / 1000)
    });
  }
  if (error instanceof UploadNetworkError) return t("flow_runs_upload_network");
  if (error instanceof EneoApiError && error.status === 413 && input.max_file_size_bytes) {
    return t("flow_runs_upload_too_large", {
      max: formatBytes(input.max_file_size_bytes, locale)
    });
  }
  return refusalText(error, t);
}

/** What else a file added to the form is: a recording's part, with the name the form shows. */
export type AddedFileInfo = {
  recording?: RecordingPartInfo;
  label?: string;
  selectedFor?: RuntimeInput;
};

type LocalFile = {
  input: RuntimeInput;
  file: File;
  duration?: "measuring" | "valid";
};

/**
 * The files of a run form, per step, from the moment they are picked until
 * the run starts. Each file uploads as soon as it is picked; one the step
 * cannot take (type, size, count) is refused before any byte is sent. A file
 * removed from the form, or left behind when the form closes without
 * starting a run, is deleted again, since nothing else would ever use it.
 * Files the started run took (`claim`) stay.
 *
 * A failed upload keeps its file, so it can be sent again (`retry`); a
 * recording made in the form exists nowhere else, so a part whose upload
 * failed for a reason that passes is sent again by itself after growing
 * waits, and at once when the browser is back online (`UploadRetries`).
 */
export function useRuntimeUploads(
  flowId: string,
  policy: UploadPolicy | undefined,
  inputs?: readonly RuntimeInput[]
) {
  const t = useTranslations();
  const locale = useLocale();
  const announce = useAnnounce();
  const [uploads, setUploads] = useState<UploadsByStep>({});
  const current = useRef(uploads);
  // Async metadata checks must see a microphone start before React paints the next frame.
  const [reserved, setReserved] = useState<Record<string, number>>({});
  const reservations = useRef(reserved);
  const waitingForRecorder = useRef(new Map<string, () => void>());
  const reserve = useCallback((stepId: string, count: number) => {
    const previous = reservations.current[stepId] ?? 0;
    if (count === previous) return;
    reservations.current = { ...reservations.current, [stepId]: count };
    setReserved(reservations.current);
    if (count < previous) waitingForRecorder.current.get(stepId)?.();
  }, []);
  const inFlight = useRef(new Map<string, AbortController>());
  const files = useRef(new Map<string, LocalFile>());
  const claimed = useRef(new Set<string>());
  const mounted = useRef(true);
  const latestInputs = useRef(inputs);
  // Created once; an automatic attempt sends through the latest render's `send`.
  const latestSend = useRef<(stepId: string, key: string) => void>(() => undefined);
  const [retries] = useState(
    () =>
      new UploadRetries((key) => {
        const kept = files.current.get(key);
        if (kept) latestSend.current(kept.input.step_id, key);
      })
  );

  function replace(next: UploadsByStep) {
    current.current = next;
    if (mounted.current) setUploads(next);
  }

  function update(stepId: string, key: string, change: Partial<UploadEntry>) {
    const entries = current.current[stepId] ?? [];
    if (!mounted.current || !entries.some((entry) => entry.key === key)) return false;
    replace({
      ...current.current,
      [stepId]: entries.map((entry) => (entry.key === key ? { ...entry, ...change } : entry))
    });
    return true;
  }

  function forget(fileId: string) {
    if (!usedFileIds(current.current).has(fileId)) forgetRuntimeFile(flowId, fileId);
  }

  useEffect(() => {
    mounted.current = true;
    const controllers = inFlight.current;
    const entriesNow = current;
    const taken = claimed.current;
    return () => {
      mounted.current = false;
      retries.dispose();
      for (const controller of controllers.values()) controller.abort();
      controllers.clear();
      for (const id of usedFileIds(entriesNow.current)) {
        if (!taken.has(id)) forgetRuntimeFile(flowId, id);
      }
    };
  }, [flowId, retries]);

  async function upload(input: RuntimeInput, entry: UploadEntry, file: File) {
    const abort = new AbortController();
    inFlight.current.set(entry.key, abort);
    try {
      const stored = await sendFile(
        flowId,
        input.step_id,
        file,
        policy,
        (progress) => update(input.step_id, entry.key, { progress }),
        abort
      );
      retries.reset(entry.key);
      // Publication can tighten the limits while the replacement is in flight.
      // Check the current step before discarding the previous file.
      const target = latestInputs.current?.find((step) => step.step_id === input.step_id) ?? input;
      const problem = entry.replaces && target !== input ? refusalOf(target, file) : null;
      const hasText = problem ? undefined : stored.has_text;
      const issue = documentTextIssue(target, { state: "done", hasText });
      const refused =
        problem !== null ||
        (issue === "error" &&
          entry.replaces !== undefined &&
          current.current[input.step_id]?.some(
            (row) => row.key === entry.replaces && documentTextIssue(target, row) !== "error"
          ));
      if (
        update(input.step_id, entry.key, {
          state: refused ? "failed" : "done",
          refused,
          replaces: undefined,
          fileId: refused ? undefined : stored.id,
          hasText,
          progress: 1,
          problem: problem ?? undefined,
          retryable: undefined,
          nextRetryAt: undefined
        })
      ) {
        if (refused) forget(stored.id);
        else if (entry.replaces) remove(input.step_id, entry.replaces);
        // Stored: nothing will send it again. A recording's part stays, so it
        // can still be saved as a file: it exists nowhere else on the device.
        if (!entry.recording) files.current.delete(entry.key);
        announce(
          problem
            ? `${entry.name}. ${problem}`
            : t(issue ? "flow_runs_upload_text_missing" : "flow_runs_upload_finished", {
                name: entry.name
              })
        );
      } else {
        // Removed while it was uploading: the stored file is not wanted.
        forget(stored.id);
      }
    } catch (error) {
      if (abort.signal.aborted && !(error instanceof UploadTimeoutError)) return;
      const retryable = passes(error);
      // A recorded part goes again by itself; a picked file waits for the person.
      const nextRetryAt = entry.recording && retryable ? retries.failed(entry.key) : undefined;
      const problem = uploadProblem(error, input, t, locale);
      const failed = update(input.step_id, entry.key, {
        state: "failed",
        problem,
        retryable,
        nextRetryAt
      });
      // Why, too: which timeout ran out, or what the server said, as the row shows it.
      if (failed) announce(`${t("flow_runs_upload_failed", { name: entry.name })} ${problem}`);
      else retries.reset(entry.key);
    } finally {
      inFlight.current.delete(entry.key);
    }
  }

  async function checkAudio(entry: UploadEntry, kept: LocalFile, max: number) {
    kept.duration = "measuring";
    const seconds = await measureAudioSeconds(kept.file).catch(() => null);
    if (!mounted.current || !files.current.has(entry.key)) return;
    if (seconds != null && Math.floor(seconds) > max) {
      const problem = t("flow_run_extras_audio_too_long", {
        name: entry.name,
        length: formatSeconds(seconds, t),
        max: formatSeconds(max, t)
      });
      files.current.delete(entry.key);
      update(kept.input.step_id, entry.key, { state: "failed", problem, refused: true });
      announce(problem);
    } else {
      kept.duration = "valid";
    }
    // A microphone part may have taken a place while the browser read the metadata.
    checkPendingAudio(kept.input.step_id);
  }

  /** Reserve the first free places in picker order. A long clip frees its place for the next one. */
  function checkPendingAudio(stepId: string) {
    waitingForRecorder.current.delete(stepId);
    if (!mounted.current) return;
    const rows = current.current[stepId] ?? [];
    const pending = rows.filter((entry) => entry.state === "checking");
    const first = pending[0];
    if (!first) return;
    const candidate = files.current.get(first.key);
    if (!candidate) return;
    const { input } = candidate;
    if (input.max_duration_seconds == null) return;
    const occupied = first.replaces ? rows.filter((entry) => entry.key !== first.replaces) : rows;
    const { remaining: slots } = uploadCapacity(input, occupied, reservations.current[stepId]);
    let admitted = 0;
    // Measure in parallel. A faster check must not take an earlier clip's place.
    for (const [index, entry] of pending.entries()) {
      if (index >= slots) break;
      const kept = files.current.get(entry.key);
      if (!kept || kept.duration === "measuring") continue;
      if (kept.duration === "valid") {
        if (index !== admitted) continue;
        admitted++;
        update(stepId, entry.key, { state: "uploading" });
        void upload(input, entry, kept.file);
      } else {
        void checkAudio(entry, kept, input.max_duration_seconds);
      }
    }

    if (admitted < slots || admitted === pending.length || input.max_files == null) return;
    // A microphone reservation can end without a file, even after permission is granted.
    if (reservations.current[stepId]) {
      waitingForRecorder.current.set(stepId, () => checkPendingAudio(stepId));
      return;
    }
    const problem = t("flow_runs_upload_too_many", { count: input.max_files });
    const excess = pending.slice(admitted);
    for (const entry of excess) files.current.delete(entry.key);
    replace({
      ...current.current,
      [stepId]: (current.current[stepId] ?? []).map((entry) =>
        entry.state === "checking" ? { ...entry, state: "failed", problem, refused: true } : entry
      )
    });
    announce(`${excess[0]!.name}. ${problem}`);
  }

  /** Why the step cannot take a file, before sending it; null when it can (room aside). */
  function refusalOf(input: RuntimeInput, file: File): string | null {
    if (file.size === 0) return t("flow_error_flow_runtime_file_empty");
    if (!acceptsType(input.accepted_mimetypes ?? [], file.type)) {
      return t("flow_runs_upload_wrong_type");
    }
    if (input.max_file_size_bytes != null && file.size > input.max_file_size_bytes) {
      return t("flow_runs_upload_too_large", {
        max: formatBytes(input.max_file_size_bytes, locale)
      });
    }
    return null;
  }

  /**
   * Takes picked files for a step: uploads those it can take, refuses the rest at once. A step
   * that takes one file swaps a picked file for a new one it can take: a second pick is a change
   * of mind. A recorded part is never swapped out: it exists nowhere else.
   */
  function add(input: RuntimeInput, picked: readonly File[], info: AddedFileInfo = {}) {
    const [only] = picked;
    const durationLimit =
      !info.recording && input.input_format === "audio" ? input.max_duration_seconds : null;
    const replacing =
      input.max_files === 1 && !info.recording && only && refusalOf(input, only) === null;
    let replaces: string | undefined;
    if (replacing) {
      const previous = current.current[input.step_id] ?? [];
      for (const entry of previous) {
        if (entry.recording) continue;
        // A newer choice supersedes an unfinished replacement, never the original.
        if (
          !replaces &&
          (entry.state === "uploading" || entry.state === "done" || entry.retryable)
        ) {
          replaces = entry.key;
        } else remove(input.step_id, entry.key);
      }
    }
    const existing = current.current[input.step_id] ?? [];
    const reservedHere = reservations.current[input.step_id] ?? 0;
    let slots = info.recording
      ? uploadCapacity(input, existing).recordingSlots
      : (input.max_files ?? Infinity) -
        reservedHere -
        existing.filter((e) => e.key !== replaces && stays(e)).length;
    const started: { entry: UploadEntry; file: File }[] = [];
    const added = picked.map((file): UploadEntry => {
      const base = {
        selectedFor: info.selectedFor ?? input,
        key: crypto.randomUUID(),
        name: info.label ?? file.name,
        size: file.size,
        mimetype: file.type,
        ...(info.recording ? { recording: info.recording } : {})
      };
      // A recording's part is kept even when it is refused: it exists nowhere else.
      if (info.recording) files.current.set(base.key, { input, file });
      // A refused recording's part still holds the run back: it is the person's audio.
      const refuse = (problem: string): UploadEntry => ({
        ...base,
        state: "failed",
        problem,
        ...(info.recording ? {} : { refused: true })
      });
      // Keep a recording local if the step changed while the microphone was open.
      if (!matchesUpload(base, input)) return refuse(t("flow_runs_recording_excluded"));
      const refusal = refusalOf(input, file);
      if (refusal) return refuse(refusal);
      if (slots <= 0 && durationLimit == null) {
        return refuse(
          !info.recording && reservedHere
            ? t("flow_runs_recording_reserved")
            : t("flow_runs_upload_too_many", { count: input.max_files ?? 0 })
        );
      }
      slots -= 1;
      const entry: UploadEntry = {
        ...base,
        replaces,
        state: durationLimit == null ? "uploading" : "checking",
        progress: 0
      };
      files.current.set(entry.key, { input, file });
      if (durationLimit == null) started.push({ entry, file });
      return entry;
    });
    replace({ ...current.current, [input.step_id]: [...existing, ...added] });
    if (durationLimit != null) checkPendingAudio(input.step_id);
    for (const { entry, file } of started) void upload(input, entry, file);
    const firstRefusal = added.find((entry) => entry.problem);
    if (firstRefusal) announce(`${firstRefusal.name}. ${firstRefusal.problem}`);
    return added;
  }

  /** Takes a file off the form: stops its upload, or deletes it if it was stored. */
  function remove(stepId: string, key: string) {
    const entry = current.current[stepId]?.find((candidate) => candidate.key === key);
    if (!entry) return;
    inFlight.current.get(key)?.abort();
    retries.reset(key);
    files.current.delete(key);
    replace({
      ...current.current,
      [stepId]: (current.current[stepId] ?? []).filter((candidate) => candidate.key !== key)
    });
    if (entry.fileId) forget(entry.fileId);
    checkPendingAudio(stepId);
  }

  function reuse(input: RuntimeInput, entry: UploadEntry) {
    const rows = current.current[input.step_id] ?? [];
    if (
      !entry.fileId ||
      entry.recording ||
      !usedFileIds(current.current).has(entry.fileId) ||
      rows.some((row) => row.fileId === entry.fileId) ||
      (input.max_files != null &&
        rows.filter(stays).length + (reservations.current[input.step_id] ?? 0) >= input.max_files)
    )
      return;
    replace({
      ...current.current,
      [input.step_id]: [...rows, { ...entry, selectedFor: input, key: crypto.randomUUID() }]
    });
    const reused = t("flow_runs_reused_file", { name: entry.name, step: input.step_order });
    announce(
      documentTextIssue(input, entry)
        ? `${reused} ${t("flow_runs_document_text_missing_still_included")}`
        : reused
    );
  }

  function move(stepId: string, key: string, delta: number) {
    const rows = [...(current.current[stepId] ?? [])];
    const from = rows.findIndex((row) => row.key === key);
    const to = from + delta;
    if (from < 0 || rows[from]?.recording || !rows[to] || rows.some((row) => row.state !== "done"))
      return;
    const [item] = rows.splice(from, 1);
    rows.splice(to, 0, item!);
    replace({ ...current.current, [stepId]: rows });
    announce(t("flow_runs_moved_file", { name: item!.name, position: to + 1, total: rows.length }));
  }

  /** Sends a failed file again, when the step still has room for it; its automatic waits start over. */
  function retry(stepId: string, key: string) {
    retries.reset(key);
    send(stepId, key);
  }

  function send(stepId: string, key: string) {
    const rows = current.current[stepId] ?? [];
    const entry = rows.find((candidate) => candidate.key === key);
    const kept = files.current.get(key);
    if (entry?.state !== "failed" || !entry.retryable || !kept) return;
    // Cancel a withdrawn step's scheduled retry. If it returns the person can
    // retry explicitly, without a stale promise to upload at a time in the past.
    const input = inputs ? inputs.find((candidate) => candidate.step_id === stepId) : kept.input;
    if (!input || !matchesUpload(entry, input)) {
      retries.reset(key);
      update(stepId, key, { nextRetryAt: undefined });
      return;
    }
    if (uploadCapacity(input, rows, reservations.current[stepId]).retryBlock(entry)) return;
    update(stepId, key, {
      state: "uploading",
      progress: 0,
      problem: undefined,
      nextRetryAt: undefined
    });
    void upload(input, { ...entry, state: "uploading" }, kept.file);
  }

  useLayoutEffect(() => {
    latestInputs.current = inputs;
    latestSend.current = send;
  });

  /** The file behind an entry, while the form keeps it (a recording's part, a failed upload). */
  function fileOf(key: string): File | null {
    return files.current.get(key)?.file ?? null;
  }

  // Back online: a recording's parts waiting for their next attempt go now, and so do those whose
  // timed attempts were spent.
  useEffect(() => {
    const resend = () => retries.online();
    window.addEventListener("online", resend);
    return () => window.removeEventListener("online", resend);
  }, [retries]);

  function isCurrent(snapshot: UploadsByStep): boolean {
    const latest = current.current;
    if (latest === snapshot) return true;
    if (!inputs || inputs.some(({ step_id }) => latest[step_id] !== snapshot[step_id]))
      return false;
    // The person reviewed which recordings are left behind, not their retry timers.
    const before = excludedRecordingParts(inputs, snapshot);
    const after = excludedRecordingParts(inputs, latest);
    return before.length === after.length && before.every((part, i) => part.key === after[i]?.key);
  }

  /** Files can be shared across steps, but a recorded part belongs to one step. */
  function claim(stepInputs: RunCreateRequest["step_inputs"]) {
    const parts: { stepId: string; recording: RecordingPartInfo }[] = [];
    for (const [stepId, input] of Object.entries(stepInputs ?? {})) {
      const ids = new Set(input.file_ids);
      for (const id of ids) claimed.current.add(id);
      for (const { fileId, recording } of current.current[stepId] ?? []) {
        if (recording && fileId && ids.has(fileId)) parts.push({ stepId, recording });
      }
    }
    return parts;
  }

  return {
    uploads,
    reserve,
    reserved,
    add,
    remove,
    retry,
    reuse,
    move,
    fileOf,
    claim,
    isCurrent
  };
}
