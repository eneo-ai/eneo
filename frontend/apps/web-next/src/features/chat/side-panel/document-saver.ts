import { browserApi } from "@/lib/api/browser";
import { EneoApiError, unwrap } from "@/lib/api/errors";
import type { Schema } from "@/lib/api/models";
import type { SlideProblem } from "@/features/workspace/preview/presentation";

export type SavedDocumentVersion = Schema<"FilePublic">;

/**
 * Why a save did not happen, in the terms the panel has words for:
 * - `content_too_long`: text or a table does not fit its slide, or the
 *   speaker notes are too long;
 * - `newer_version`: the presentation has moved on from the version edited,
 *   which a save in another window can also have taken the place of;
 * - `unavailable`: nothing is wrong with the document (the network, the
 *   server or the service that builds the file), so saving again may work;
 * - `refused`: any other refusal, said in the server's own words.
 */
export type SaveFailureKind =
  | { kind: "content_too_long"; problems: SlideProblem[] }
  | { kind: "newer_version" }
  | { kind: "unavailable" }
  | { kind: "refused" };

/** A save that failed: why, the error itself and the content that was not saved. */
export type SaveFailure = SaveFailureKind & { error: unknown; content: string };

const PROBLEM_KINDS: readonly unknown[] = ["text_too_long", "table_too_large"];

function problemsOf(value: unknown): SlideProblem[] {
  if (!Array.isArray(value)) return [];
  return value.filter(
    (entry): entry is SlideProblem =>
      typeof entry === "object" &&
      entry !== null &&
      Number.isInteger((entry as SlideProblem).slide) &&
      ((entry as SlideProblem).slot === "notes" ||
        Number.isInteger((entry as SlideProblem).slot)) &&
      PROBLEM_KINDS.includes((entry as SlideProblem).kind)
  );
}

/**
 * Sorts a failed save by the reason the backend gave, else by its status.
 * `edited` is the version of a presentation the save was made from. One that the
 * reader saved and that is gone has been replaced by a newer. A file the
 * assistant made is never replaced: after an answer that was stopped, the server
 * may only not have stored it yet.
 */
export function saveFailureKindOf(
  error: unknown,
  edited: "readers_version" | "assistants_file" | null = null
): SaveFailureKind {
  // No answer at all: the request never reached the server.
  if (!(error instanceof EneoApiError)) return { kind: "unavailable" };
  const details =
    typeof error.details === "object" && error.details !== null
      ? (error.details as Record<string, unknown>)
      : {};
  if (details.reason === "presentation_content_too_long") {
    const problems = problemsOf(details.problems);
    if (problems.length > 0) return { kind: "content_too_long", problems };
  }
  if (details.reason === "presentation_newer_version") return { kind: "newer_version" };
  if (edited && error.status === 404)
    return { kind: edited === "readers_version" ? "newer_version" : "unavailable" };
  if (details.reason === "presentation_rendering_unavailable") return { kind: "unavailable" };
  if (error.status >= 500 || error.status === 408 || error.status === 429)
    return { kind: "unavailable" };
  return { kind: "refused" };
}

/** How a reader's edit of a document is kept: as the document's next version. */
export type DocumentSaver = {
  /**
   * Saves `content` as the next version of the document. `from` is the
   * version it was edited from when that is no longer the file the saver was
   * made for: a version this saver itself saved a moment ago.
   */
  save: (content: string, from?: string) => Promise<SavedDocumentVersion>;
};

/**
 * Saves the reader's edited document content in `sessionId` as the
 * next version of `fileId`. The version joins the turn that made the document;
 * the backend hands back the version edited from when nothing changed.
 */
export function saveDocumentVersion(
  sessionId: string,
  fileId: string,
  content: string
): Promise<SavedDocumentVersion> {
  return unwrap(
    browserApi.POST("/api/v1/conversations/{session_id}/documents/{file_id}/versions/", {
      params: { path: { session_id: sessionId, file_id: fileId } },
      body: { content }
    })
  );
}
