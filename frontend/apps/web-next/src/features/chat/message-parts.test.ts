import { describe, expect, it } from "vitest";
import type { Schema } from "@/lib/api/models";
import type { EneoUIMessage } from "@/lib/chat/types";
import { answeringAssistantFromParts, mcpReferencesFromParts, mergeSources } from "./message-parts";

type Part = EneoUIMessage["parts"][number];

const sessionPart: Part = {
  type: "data-session",
  data: {
    session_id: "s1",
    completion_model: null,
    files: [],
    web_search_references: [{ id: "web-1", title: "Web result", url: "https://example.com" }],
    answering_assistant: { id: "assistant-1", handle: "ops" }
  }
};

describe("message parts", () => {
  it("merges live web-search references from data-session parts", () => {
    expect(mergeSources([sessionPart])).toEqual([
      {
        key: "web-web-1",
        sourceId: "web-1",
        title: "Web result",
        url: "https://example.com"
      }
    ]);
  });

  it("links a source out only to an http(s) address", () => {
    const documentPart = (sourceId: string, url: string): Part =>
      ({
        type: "source-document",
        sourceId,
        mediaType: "text/plain",
        title: sourceId,
        providerMetadata: { eneo: { metadata: { url } } }
      }) as Part;
    const sources = mergeSources(
      [
        documentPart("safe", "https://kommun.se/riktlinje"),
        documentPart("planted", "javascript:alert(document.cookie)"),
        documentPart("malformed", "https://kommun se/riktlinje")
      ],
      [{ id: "web-2", title: "Planted result", url: "javascript:alert(1)" }]
    );

    expect(sources.map(({ sourceId, url }) => [sourceId, url])).toEqual([
      ["safe", "https://kommun.se/riktlinje"],
      ["planted", undefined],
      ["malformed", undefined],
      ["web-2", undefined]
    ]);
  });

  it("reads the live answering assistant from data-session parts", () => {
    expect(answeringAssistantFromParts([sessionPart])).toEqual({
      id: "assistant-1",
      handle: "ops"
    });
  });

  it("merges live MCP resource references into sources and excludes image references", () => {
    const textReference = {
      id: "abcd1234-0000-0000-0000-000000000000",
      uri: "mcp://files/a.md",
      mime_type: "text/markdown",
      content: "snippet",
      meta: { title: "A file", section: "Intro" },
      tool_call_id: "call-1",
      mcp_tool_name: "files__read_file"
    } satisfies Schema<"McpToolReferencePublic">;
    const imageReference = {
      id: "ffff1234-0000-0000-0000-000000000000",
      uri: "https://example.com/image.png",
      mime_type: "image/png",
      content: null,
      meta: { title: "Image" },
      tool_call_id: "call-1",
      mcp_tool_name: "files__read_file"
    } satisfies Schema<"McpToolReferencePublic">;
    const mcpPart: Part = {
      type: "data-mcp-tool-references",
      data: { mcp_tool_references: [textReference, imageReference] }
    };

    const references = mcpReferencesFromParts([mcpPart], [textReference]);
    expect(references).toEqual([textReference, imageReference]);
    expect(mergeSources([mcpPart], [], references)).toEqual([
      {
        key: "mcp-abcd1234-0000-0000-0000-000000000000",
        sourceId: "abcd1234-0000-0000-0000-000000000000",
        title: "A file -> Intro",
        mcpSnippet: {
          uri: "mcp://files/a.md",
          content: "snippet",
          pageRange: null,
          section: "Intro"
        }
      }
    ]);
  });

  it("keeps separate knowledge excerpts and removes the MCP document header from their text", () => {
    const references: Schema<"McpToolReferencePublic">[] = [0, 1, 2].map((chunk) => ({
      id: `reference-${chunk}`,
      uri: `eneo://info-blob/document-1#chunk-${chunk}`,
      content: `Title: kaffe_tips\ndocument_id: document-1\n\nPassage ${chunk + 1}`,
      meta: { title: "kaffe_tips", info_blob_id: "document-1" }
    }));

    const sources = mergeSources([], [], references);

    expect(sources.map((source) => source.sourceId)).toEqual([
      "reference-0",
      "reference-1",
      "reference-2"
    ]);
    expect(sources.map((source) => source.mcpSnippet?.excerptNumber)).toEqual([1, 2, 3]);
    expect(sources.map((source) => source.mcpSnippet?.content)).toEqual([
      "Passage 1",
      "Passage 2",
      "Passage 3"
    ]);
  });

  it("removes the values of a SharePoint document's columns with that header", () => {
    const passage = "Bygglov krävs för plank.\n\ndocument_id: står också i handboken\n\nSe kap. 9.";
    const sources = mergeSources(
      [],
      [],
      [
        {
          id: "reference-1",
          uri: "eneo://info-blob/document-1#chunk-0",
          content: `Title: Riktlinje.pdf\nDokumenttyp: Riktlinje\nFastställd: 2026-03-12\ndocument_id: document-1\n\n${passage}`,
          meta: { title: "Riktlinje.pdf", info_blob_id: "document-1" }
        }
      ]
    );

    expect(sources[0]?.mcpSnippet?.content).toBe(passage);
  });

  it.each(["\n", "\r\n"])(
    "reads saved multiline headers without relying on metadata (%j)",
    (eol) => {
      const passage = "Välj tåg.\n\ndocument_id: doc\n\nDetta ingår i dokumentet.";
      const header = [
        "Title: Reseplan",
        "Anteckning: Första raden",
        "",
        "document_id: different",
        "",
        "Sista raden",
        "document_id: doc",
        "",
        ""
      ].join(eol);
      const [source] = mergeSources(
        [],
        [],
        [
          {
            id: "reference-1",
            uri: "eneo://info-blob/doc#chunk-9",
            content: header + passage
          }
        ]
      );
      expect(source?.title).toBe("Reseplan");
      expect(source?.mcpSnippet?.content).toBe(passage);
      expect(source?.mcpSnippet?.excerptNumber).toBe(10);
    }
  );

  it("only strips Eneo's own header and keeps an unframed document's opening text", () => {
    const content = "Title: Resepolicy\ndocument_id: different\n\nInledning";
    const refs = ["eneo://info-blob/doc", "mcp://info-blob/different#chunk-0"].map((uri) => ({
      id: "reference",
      uri,
      content,
      meta: { title: "Resepolicy", info_blob_id: "doc", source_metadata_omitted: 5 }
    }));
    const sources = mergeSources([], [], refs);
    expect(sources.map((source) => source.mcpSnippet?.content)).toEqual([content, content]);
    expect(sources[1]?.mcpSnippet?.omittedProperties).toBeUndefined();
  });

  it("does not mistake an older clipped property header for an excerpt", () => {
    const [source] = mergeSources(
      [],
      [],
      [
        {
          id: "reference-1",
          uri: "eneo://info-blob/doc#chunk-0",
          content: "Title: Resepolicy\nAnteckning: " + "x".repeat(8159),
          meta: { title: "Resepolicy", info_blob_id: "doc" }
        }
      ]
    );
    expect(source?.mcpSnippet?.content).toBeNull();
  });
});
