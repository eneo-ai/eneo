import { describe, expect, it } from "vitest";
import type { EneoUIMessage } from "@/lib/chat/types";
import { addGeneratedFile, messageGeneratedFiles } from "./message-tool-calls";

const md = "text/markdown";
const plan1 = {
  id: "11111111-1111-1111-1111-111111111111",
  name: "Plan.md",
  mimetype: md,
  size: 10
};
const plan2 = {
  id: "22222222-2222-2222-2222-222222222222",
  name: "Plan.md",
  mimetype: md,
  size: 12
};

const question: EneoUIMessage = { id: "q", role: "user", parts: [{ type: "text", text: "Hej" }] };
const answer = (id: string, files: (typeof plan1)[]): EneoUIMessage => ({
  id,
  role: "assistant",
  parts: [{ type: "text", text: "Här" }],
  metadata: { generatedFiles: files }
});

describe("a version the reader saved", () => {
  it("joins the answer that holds the version it was edited from", () => {
    const messages = [question, answer("a1", [plan1]), question, answer("a2", [])];
    const saved = { ...plan2, revises_file_id: plan1.id };
    const updated = addGeneratedFile(messages, saved);
    expect(messageGeneratedFiles(updated[1]!).map((file) => file.id)).toEqual([plan1.id, plan2.id]);
    expect(messageGeneratedFiles(updated[3]!)).toEqual([]);
    // The other messages are the same objects.
    expect(updated[0]).toBe(messages[0]);
    expect(updated[3]).toBe(messages[3]);
  });

  it("joins the last answer when no answer holds the version edited from", () => {
    const messages = [question, answer("a1", [])];
    const updated = addGeneratedFile(messages, { ...plan2, revises_file_id: null });
    expect(messageGeneratedFiles(updated[1]!).map((file) => file.id)).toEqual([plan2.id]);
  });

  it("takes the place of the reader's last save when it revises an earlier version", () => {
    const plan3 = { ...plan2, id: "44444444-4444-4444-4444-444444444444" };
    const messages = [
      question,
      { ...answer("a1", []), metadata: { generatedFiles: [plan1, { ...plan2 }] } }
    ];
    const ids = (revises: string) =>
      messageGeneratedFiles(
        addGeneratedFile(messages, { ...plan3, revises_file_id: revises }, plan2.id)[1]!
      ).map((file) => file.id);
    expect(ids(plan1.id)).toEqual([plan1.id, plan3.id]);
    expect(ids(plan2.id)).toEqual([plan1.id, plan2.id, plan3.id]);
  });

  it("changes nothing when the answer has it already", () => {
    const messages = [question, answer("a1", [plan1, plan2])];
    expect(addGeneratedFile(messages, { ...plan2, revises_file_id: plan1.id })).toBe(messages);
  });
});

describe("a version the assistant made", () => {
  const revised = { ...plan2, revises_file_id: plan1.id };
  const readers = {
    ...plan2,
    id: "33333333-3333-3333-3333-333333333333",
    revises_file_id: plan2.id
  };

  it("is not taken for the reader's edit, from history or live", () => {
    const history: EneoUIMessage = {
      ...answer("a1", [revised, readers]),
      parts: [
        {
          type: "dynamic-tool",
          toolCallId: "c1",
          toolName: "create_presentation",
          state: "output-available",
          input: {},
          output: "",
          callProviderMetadata: { eneo: { generated_file_ids: [revised.id] } }
        }
      ]
    };
    expect(messageGeneratedFiles(history).map((file) => file.revises_file_id)).toEqual([
      null,
      plan2.id
    ]);

    const live: EneoUIMessage = {
      id: "a2",
      role: "assistant",
      parts: [
        {
          type: "file",
          mediaType: md,
          url: "",
          providerMetadata: { eneo: { ...revised, tool_call_id: "c1" } }
        }
      ]
    };
    expect(messageGeneratedFiles(live)[0]!.revises_file_id).toBeNull();
  });
});
