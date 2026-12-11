import { readEvents } from "../client/stream.js";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";

import {
  displayAnswer,
  displayCallbacks,
  displaySession,
  PARTS_FORMAT
} from "../chat/answer-content.js";
import { citationMatches, replaceCitations, sourceIndex } from "../chat/citation-markers.js";
import { messageDocuments } from "../chat/reference-documents.js";
import { mixedMessage } from "./mixed-citation.fixture.js";
import { messageSources, referenceIndexer } from "../chat/widget-sources.js";
import { initConversations } from "./conversations.js";

const corpus = JSON.parse(
  readFileSync(
    new URL("../../../../../backend/tests/fixtures/inline_citations/cases.json", import.meta.url),
    "utf8"
  )
);
const fixture = { ...corpus, ...corpus.cases.find((item) => item.name === "mixed") };
const source = { id: fixture.id, kind: "knowledge", title: fixture.title };
const content = { parts: fixture.parts, sources: [source] };
test("widget inline numbers and source list share the order of a mixed answer", () => {
  const index = referenceIndexer(mixedMessage);
  assert.deepEqual(
    Array.from(citationMatches(mixedMessage.answer), ({ id }) => index(id) + 1),
    [1, 2, 1]
  );
  assert.deepEqual(
    messageSources(mixedMessage).map(({ title }) => title),
    ["Rapporten", "Handboken"]
  );
});

const session_id = "11111111-1111-4111-8111-111111111111";

test("groups equivalent PDF page locations and keeps distinct pages addressable", () => {
  const uri = "https://example.test/download?file=plan";
  const first = {
    id: "11111111-1111-4111-8111-111111111111",
    uri: uri + "#page=2",
    mime_type: "application/pdf"
  };
  const second = {
    ...first,
    id: "22222222-2222-4222-8222-222222222222",
    uri: uri + "#page=7"
  };
  const samePage = {
    ...second,
    id: "33333333-3333-4333-8333-333333333333",
    uri,
    meta: { pageRange: "7" }
  };
  const answer = displayAnswer({
    parts: [first, second, samePage].map(({ id }) => ({ type: "citation", source_id: id })),
    sources: []
  });
  const grouped = messageDocuments({ answer, mcp_tool_references: [first, second, samePage] });

  assert.deepEqual(
    grouped.documents.map((entry) => entry.captures.map(({ ref }) => ref.id)),
    [[first.id], [second.id, samePage.id]]
  );
  assert.equal(grouped.find(first.id)?.index, 0);
  assert.equal(grouped.find(second.id)?.index, 1);
});

test("the display adapter preserves a legacy opening and renders a negotiated opening", () => {
  const received = [];
  const callbacks = displayCallbacks({ onFirstChunk: (chunk) => received.push(chunk) });
  const legacy = { session_id, answer: "Tidigare svar.", references: [] };
  callbacks.onFirstChunk(legacy);
  callbacks.onFirstChunk({
    session_id,
    answer_format: PARTS_FORMAT,
    answer_content: content,
    references: []
  });
  assert.equal(received[0], legacy);
  assert.equal(received[1].answer, displayAnswer(content));
  assert.equal("answer_content" in received[1], false);
});

test("the negotiated SDK delivers each occurrence once, in order, and history uses the same content", async () => {
  const calls = [];
  const first = {
    session_id,
    answer_format: PARTS_FORMAT,
    answer_content: { parts: [], sources: [] }
  };
  const api = initConversations({
    stream: async (endpoint, request, callbacks) => {
      calls.push(request.params.query);
      const send = (event, data) => callbacks.onMessage({ event, data: JSON.stringify(data) });
      send("first_chunk", first);
      let announced = false;
      for (const part of fixture.parts) {
        if (part.type === "text") send("text", { session_id, answer: part.text, references: [] });
        else {
          send("citation", {
            session_id,
            source_id: part.source_id,
            ...(!announced && { source })
          });
          announced = true;
        }
      }
    },
    fetch: async (endpoint, request) => {
      calls.push(request.params.query);
      return {
        id: session_id,
        answer_format: PARTS_FORMAT,
        messages: [{ answer_content: content }]
      };
    }
  });
  const received = [];
  const result = await api.ask({
    chatPartner: { id: "assistant", type: "assistant" },
    question: "?",
    files: [],
    answerFormat: PARTS_FORMAT,
    callbacks: { onCitation: (event) => received.push(event.source_id) }
  });
  assert.deepEqual(result.answer_content, content);
  assert.deepEqual(received, [source.id, source.id]);
  assert.equal("answer" in result, false);
  const reopened = displaySession(
    await api.get({ id: session_id }, { answerFormat: PARTS_FORMAT })
  );
  const markdown = displayAnswer(result.answer_content);
  assert.equal(reopened.messages[0].answer, markdown);
  assert.deepEqual(
    [...citationMatches(markdown)].map((hit) => hit.id),
    received
  );
  assert.equal(
    replaceCitations(markdown, () => ""),
    fixture.parts
      .filter((part) => part.type === "text")
      .map((part) => part.text)
      .join("")
  );
  assert.deepEqual(calls, [
    { version: 2, answer_format: PARTS_FORMAT },
    { answer_format: PARTS_FORMAT }
  ]);
});

test("a structured-only caller detects an old server without replaying the question", async () => {
  let posts = 0;
  const api = initConversations({
    stream: async (_endpoint, _request, callbacks) => {
      posts++;
      callbacks.onMessage({
        event: "first_chunk",
        data: JSON.stringify({ session_id, answer: "" })
      });
    }
  });
  await assert.rejects(
    api.ask({
      chatPartner: { id: "assistant", type: "assistant" },
      question: "?",
      files: [],
      answerFormat: PARTS_FORMAT
    }),
    /confirm/
  );
  assert.equal(posts, 1);
});

test("historical ambiguous prefixes never choose an arbitrary source", () => {
  const other = fixture.id.slice(0, -1) + "4";
  assert.equal(sourceIndex(fixture.id.slice(0, 8), [other, fixture.id]), -1);
  assert.equal(sourceIndex(fixture.id, [other, fixture.id]), 1);
});

test("ordinary text in parts-v1 cannot make an extra chip by spelling a similar tag", () => {
  const text = '<INREF id="abcde123"/> <inref  id="abcde123"/> <inref id="' + source.id + '"/>';
  const markdown = displayAnswer({
    parts: [
      { type: "text", text },
      { type: "citation", source_id: source.id }
    ],
    sources: [source]
  });
  assert.deepEqual(
    [...citationMatches(markdown)].map((hit) => hit.id),
    [source.id]
  );
});

test("the structured SDK result retains the tool record for a cited source", async () => {
  const api = initConversations({
    stream: async (_endpoint, _request, callbacks) => {
      const send = (event, data) => callbacks.onMessage({ event, data: JSON.stringify(data) });
      send("first_chunk", {
        session_id,
        answer_format: PARTS_FORMAT,
        answer_content: { parts: [], sources: [] }
      });
      send("tool_call", {
        mcp_tool_references: [
          { id: source.id, uri: "https://example.test/policy" },
          { id: session_id, uri: "https://example.test/unused" }
        ]
      });
      send("citation", { session_id, source_id: source.id, source: { ...source, kind: "mcp" } });
    }
  });
  const result = await api.ask({
    chatPartner: { id: "a", type: "assistant" },
    question: "?",
    files: [],
    answerFormat: PARTS_FORMAT
  });
  assert.deepEqual(
    result.mcp_tool_references.map((ref) => ref.uri),
    ["https://example.test/policy"]
  );
});

for (const example of corpus.cases) {
  test("every SSE byte split preserves the projected answer: " + example.name, async () => {
    const expected = {
      parts: example.parts,
      sources: example.parts.some((part) => part.type === "citation") ? [source] : []
    };
    const events = [
      [
        "first_chunk",
        { session_id, answer_format: PARTS_FORMAT, answer_content: { parts: [], sources: [] } }
      ]
    ];
    let announced = false;
    for (const part of expected.parts) {
      if (part.type === "text")
        events.push(["text", { session_id, answer: part.text, references: [] }]);
      else {
        events.push([
          "citation",
          { session_id, source_id: part.source_id, ...(!announced && { source }) }
        ]);
        announced = true;
      }
    }
    const wire = new TextEncoder().encode(
      events
        .map(([event, data]) => "event: " + event + "\ndata: " + JSON.stringify(data) + "\n\n")
        .join("")
    );
    const markdown = displayAnswer(expected);
    assert.deepEqual(
      [...citationMatches(markdown)].map((hit) => hit.id),
      example.parts.filter((part) => part.type === "citation").map((part) => part.source_id)
    );
    for (let split = 0; split <= wire.length; split++) {
      const api = initConversations({
        stream: async (_endpoint, _request, callbacks) => {
          const bytes = new ReadableStream({
            start(controller) {
              controller.enqueue(wire.subarray(0, split));
              controller.enqueue(wire.subarray(split));
              controller.close();
            }
          });
          await readEvents(
            new Response(bytes, { headers: { "Content-Type": "text/event-stream" } }),
            callbacks
          );
        }
      });
      const answer = await api.ask({
        chatPartner: { id: "a", type: "assistant" },
        question: "?",
        files: [],
        answerFormat: PARTS_FORMAT
      });
      assert.deepEqual(answer.answer_content, expected, "byte split " + split);
    }
  });
}
