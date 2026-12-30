import { expect, it } from "vitest";
import { EneoApiError } from "@/lib/api/errors";
import { saveFailureKindOf } from "./document-saver";

const refusal = (details: Record<string, unknown>, status = 400) =>
  new EneoApiError("Refused", { status, reason: "document_version_rejected", details });

it("names the slides whose content does not fit", () => {
  const problems = [
    { slide: 4, slot: 1, kind: "text_too_long" },
    { slide: 4, slot: "notes", kind: "text_too_long" }
  ];
  expect(saveFailureKindOf(refusal({ reason: "presentation_content_too_long", problems }))).toEqual(
    { kind: "content_too_long", problems }
  );
});

it("reads a refusal without usable slides as the server's own words", () => {
  for (const problems of [undefined, [], [{ slide: "4", slot: 1, kind: "text_too_long" }]])
    expect(
      saveFailureKindOf(refusal({ reason: "presentation_content_too_long", problems }))
    ).toEqual({ kind: "refused" });
  expect(saveFailureKindOf(refusal({}))).toEqual({ kind: "refused" });
});

it("tells a newer version apart from a save that may work if tried again", () => {
  expect(saveFailureKindOf(refusal({ reason: "presentation_newer_version" }))).toEqual({
    kind: "newer_version"
  });
  // Another window's save took the place of the version edited here.
  expect(saveFailureKindOf(refusal({}, 404), "readers_version")).toEqual({ kind: "newer_version" });
  // A file of an answer just stopped, which the server has not stored yet.
  expect(saveFailureKindOf(refusal({}, 404), "assistants_file")).toEqual({ kind: "unavailable" });
  expect(saveFailureKindOf(refusal({}, 404))).toEqual({ kind: "refused" });
  expect(saveFailureKindOf(refusal({ reason: "presentation_rendering_unavailable" }))).toEqual({
    kind: "unavailable"
  });
  expect(saveFailureKindOf(refusal({}, 503))).toEqual({ kind: "unavailable" });
  // The request never reached the server.
  expect(saveFailureKindOf(new TypeError("Failed to fetch"))).toEqual({ kind: "unavailable" });
});
