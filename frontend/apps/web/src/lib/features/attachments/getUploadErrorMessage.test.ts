import { createEneo, EneoError } from "@eneo/eneo-js";
import { describe, expect, it } from "vitest";
import { m } from "$lib/paraglide/messages";
import { getUploadErrorMessage } from "./getUploadErrorMessage";

/** The failure of a request that a proxy in front of Eneo answers with its own page. */
async function refusedByProxy(status: number): Promise<unknown> {
  const eneo = createEneo({
    baseUrl: "https://eneo.example.se",
    fetch: async () => new Response("<html><h1>Request refused</h1></html>", { status })
  });
  return eneo.version.get().catch((error: unknown) => error);
}

describe("why an upload failed", () => {
  it("is the size when a proxy does not let that much through", async () => {
    expect(getUploadErrorMessage(await refusedByProxy(413))).toBe(m.failure_reason_too_large());
  });

  it("is told in general terms, never with the page of a proxy", async () => {
    expect(getUploadErrorMessage(await refusedByProxy(502))).toBe(m.request_failed());
  });

  it("is what the backend says about the file", () => {
    const refusal = new EneoError("The file is empty", "RESPONSE", 400, 9007, {});
    expect(getUploadErrorMessage(refusal)).toBe("The file is empty");
  });
});
