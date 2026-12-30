import assert from "node:assert/strict";
import test from "node:test";

import { createClient, EneoError } from "../client/client.js";
import { initAssistants } from "./assistants.js";

/** @param {string[]} frames */
function answering(frames) {
  /** @type {string[]} */
  const urls = [];
  const assistants = initAssistants(
    createClient({
      baseUrl: "https://eneo.example",
      fetch: async (url) => {
        urls.push(String(url));
        return new Response(frames.join(""), { headers: { "Content-Type": "text/event-stream" } });
      }
    })
  );
  return { assistants, urls };
}

const partial = [
  'data: {"session_id":"s","answer":"An exit "}\n\n',
  'data: {"session_id":"s","answer":"strategy"}\n\n'
];
const failure =
  'event: error\ndata: {"session_id":"s","error":"The connection to the AI provider was ' +
  'interrupted.","error_code":503,"code":"provider_connection_lost"}\n\n';

for (const { session, path } of [
  { session: undefined, path: "/api/v1/assistants/a/sessions/?version=2" },
  { session: { id: "s" }, path: "/api/v1/assistants/a/sessions/s/?version=2" }
]) {
  const ask = { assistant: { id: "a" }, session, question: "Hello", files: [] };

  test(`a complete answer from ${path} is assembled`, async () => {
    const { assistants, urls } = answering(partial);

    const response = await assistants.ask(ask);

    assert.equal(response.answer, "An exit strategy");
    assert.equal(response.session_id, "s");
    assert.deepEqual(urls, [`https://eneo.example${path}`]);
  });

  for (const { frames, code, message, expected } of [
    {
      frames: [...partial, failure],
      code: "provider_connection_lost",
      message: "The connection to the AI provider was interrupted.",
      expected: ["An exit ", "strategy"]
    },
    {
      frames: [
        'data: {"session_id":"s","answer":"Only if"}\n\n',
        'event: error\ndata: {"session_id":"s","error":"The AI provider\'s content filter stopped the answer.","error_code":400,"code":"provider_rejected_request"}\n\n'
      ],
      code: "provider_rejected_request",
      message: "The AI provider's content filter stopped the answer.",
      expected: ["Only if"]
    }
  ]) {
    test(`${code} from ${path} rejects after the text it gave`, async () => {
      const { assistants } = answering(frames);
      /** @type {string[]} */
      const received = [];

      await assert.rejects(
        assistants.ask({ ...ask, onAnswer: (data) => received.push(data.answer) }),
        (error) => {
          assert.ok(error instanceof EneoError);
          assert.equal(error.response.code, code);
          assert.equal(error.response.session_id, "s");
          assert.equal(error.getReadableMessage(), message);
          assert.equal(error.request.endpoint, `STREAM@https://eneo.example${path}`);
          return true;
        }
      );
      assert.deepEqual(received, expected);
    });
  }
}

test("an error in the caller's callback neither ends the answer nor hides why it failed", async () => {
  const ask = {
    assistant: { id: "a" },
    question: "Hello",
    files: [],
    onAnswer: () => {
      throw new Error("The text cannot be drawn.");
    }
  };

  const response = await answering(partial).assistants.ask(ask);
  assert.equal(response.answer, "An exit strategy");

  await assert.rejects(answering([...partial, failure]).assistants.ask(ask), (error) => {
    assert.ok(error instanceof EneoError);
    assert.equal(error.response.code, "provider_connection_lost");
    return true;
  });
});

test("a failure before any text names the conversation it belongs to", async () => {
  const { assistants } = answering([failure]);

  await assert.rejects(
    assistants.ask({ assistant: { id: "a" }, question: "Hello", files: [] }),
    (error) => {
      assert.ok(error instanceof EneoError);
      assert.equal(error.status, 200);
      assert.equal(error.response.session_id, "s");
      assert.equal(error.response.error_code, 503);
      return true;
    }
  );
});
