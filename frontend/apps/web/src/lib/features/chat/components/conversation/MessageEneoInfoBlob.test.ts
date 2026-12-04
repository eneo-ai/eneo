import { mixedMessage } from "../../../../../../../../packages/eneo-js/src/endpoints/mixed-citation.fixture.js";
import { messageDocuments } from "@eneo/eneo-js/chat/reference-documents";
import type { ConversationMessage, InfoBlob } from "@eneo/eneo-js";
import { render } from "svelte/server";
import { expect, it, vi } from "vitest";
import { Markdown } from "$lib/components/markdown/index";
import MessageEneoInfoBlob from "./MessageEneoInfoBlob.svelte";

const message = vi.hoisted(() => ({
  references: [] as ConversationMessage["references"],
  mcp_tool_references: [] as ConversationMessage["mcp_tool_references"],
  answer: ""
}));

vi.mock("../../MessageContext.svelte", () => ({
  getMessageContext: () => ({
    current: () => message,
    citations: messageDocuments(message)
  })
}));
vi.mock("$lib/features/knowledge/FaviconUrlService.svelte", () => ({
  getFaviconUrlService: () => ({ getFavicon: () => "" })
}));

function reference(url: string | null): InfoBlob {
  return {
    id: "aaaaaaaa-1",
    metadata: { url, title: "Riktlinje" },
    source_metadata: []
  } as unknown as InfoBlob;
}

function citation(url: string | null): string {
  Object.assign(message, { answer: "", references: [reference(url)], mcp_tool_references: [] });
  return render(Markdown, {
    props: {
      source: 'Se <inref id="aaaaaaaa"/>',
      references: message.references as InfoBlob[],
      customRenderers: { inref: MessageEneoInfoBlob }
    }
  }).body;
}

it("renders each mixed citation with the number and title of its document", () => {
  Object.assign(message, mixedMessage);
  const html = render(Markdown, {
    props: {
      source: message.answer,
      references: mixedMessage.references,
      customRenderers: { inref: MessageEneoInfoBlob }
    }
  }).body;
  const labels = Array.from(html.matchAll(/<a\b[^>]*>([\s\S]*?)<\/a>/g), ([, inner]) =>
    inner!.replace(/<[^>]*>/g, "").trim()
  );
  expect(labels).toEqual(["1: Rapporten", "2: Handboken", "1: Rapporten"]);
});

it("links a citation to a stored http(s) address", () => {
  expect(citation("https://kommun.se/riktlinje")).toContain('href="https://kommun.se/riktlinje"');
});

it.each([
  "javascript:alert(document.cookie)",
  "JaVaScRiPt:alert(1)",
  "vbscript:msgbox(1)",
  "mailto:registrator@kommun.se",
  "//annan.example/sida",
  "https:/spaces/1/settings",
  "https:settings",
  "ht tps://kommun.se/riktlinje",
  "https://"
])("previews a citation to %j instead of linking it", (url) => {
  const body = citation(url);

  expect(body).not.toMatch(/<a\b/);
  expect(body).toContain('type="button"');
  expect(body.toLowerCase()).not.toContain("script:");
});
