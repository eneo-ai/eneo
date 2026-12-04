import { describe, expect, it } from "vitest";
import { messageDocuments, type McpRefLike } from "@eneo/eneo-js/chat/reference-documents";

function ref(id: string, overrides: Partial<McpRefLike> = {}) {
  return {
    id,
    uri: `eneo://info-blob/${id}#chunk-0`,
    content: "passage",
    mime_type: "text/plain",
    meta: {},
    ...overrides
  };
}

const inref = (id: string) => `<inref id="${id.slice(0, 8)}"/>`;

function indexed(refs: McpRefLike[], answer: string) {
  return messageDocuments({ answer, mcp_tool_references: refs }, "none");
}

function listed(refs: McpRefLike[], answer: string) {
  return indexed(refs, answer).documents.map(({ primary }) => primary.ref);
}

describe("cited documents", () => {
  it("keeps only references cited inline in the answer", () => {
    const cited = ref("11111111-aaaa-4aaa-8aaa-aaaaaaaaaaaa");
    const uncited = ref("22222222-bbbb-4bbb-8bbb-bbbbbbbbbbbb");

    const result = listed([uncited, cited], `A fact.${inref(cited.id)} And an uncited claim.`);

    expect(result).toEqual([cited]);
  });

  it("orders references by first citation appearance", () => {
    const first = ref("11111111-aaaa-4aaa-8aaa-aaaaaaaaaaaa");
    const second = ref("22222222-bbbb-4bbb-8bbb-bbbbbbbbbbbb");

    const result = listed([first, second], `B first.${inref(second.id)} Then A.${inref(first.id)}`);

    expect(result).toEqual([second, first]);
  });

  it("returns one entry per reference regardless of repeated citations", () => {
    const cited = ref("11111111-aaaa-4aaa-8aaa-aaaaaaaaaaaa");

    const result = listed([cited], `Twice.${inref(cited.id)} Again.${inref(cited.id)}`);

    expect(result).toEqual([cited]);
  });

  it("ignores citation ids that match no reference", () => {
    const result = listed(
      [ref("11111111-aaaa-4aaa-8aaa-aaaaaaaaaaaa")],
      'Cites nothing real.<inref id="deadbeef"/>'
    );

    expect(result).toEqual([]);
  });

  it("never returns image references even when their id is cited", () => {
    const image = ref("33333333-cccc-4ccc-8ccc-cccccccccccc", {
      uri: "https://example.test/chart.png",
      mime_type: "image/png",
      content: null
    });

    const result = listed([image], `See chart.${inref(image.id)}`);

    expect(result).toEqual([]);
  });

  it("returns nothing for an answer without citations", () => {
    expect(listed([ref("11111111-aaaa-4aaa-8aaa-aaaaaaaaaaaa")], "Plain answer.")).toEqual([]);
  });
});

describe("adjacent passage citations", () => {
  const DOC = "eneo://info-blob/a858607e-d7f7-424d-9c98-4706bd2c11a0";
  const OTHER = "eneo://info-blob/b0000000-d7f7-424d-9c98-4706bd2c11a0";

  const passage = (id: string, uri: string, chunk: number) =>
    ref(id, { uri: `${uri}#chunk-${chunk}`, content: `passage ${chunk}` });

  const first = passage("11111111-aaaa-4aaa-8aaa-aaaaaaaaaaaa", DOC, 1);
  const second = passage("22222222-bbbb-4bbb-8bbb-bbbbbbbbbbbb", DOC, 10);
  const elsewhere = passage("33333333-cccc-4ccc-8ccc-cccccccccccc", OTHER, 2);

  const shortId = (id: string) => id.slice(0, 8);

  it("suppresses a neighbouring citation of the same document", () => {
    const { find } = indexed(
      [first, second],
      `Server-side API:er.${inref(first.id)} ${inref(second.id)}`
    );

    expect(find(shortId(first.id))?.index).toBe(0);
    expect(find(shortId(second.id))).toBeUndefined();
  });

  it("hands the suppressed passage to the chip that survives", () => {
    const { absorbedBy } = indexed(
      [first, second],
      `Server-side API:er.${inref(first.id)} ${inref(second.id)}`
    );

    expect(absorbedBy.get(shortId(first.id))).toEqual([second]);
  });

  it("keeps neighbouring citations of different documents", () => {
    const { find, absorbedBy } = indexed(
      [first, elsewhere],
      `Two sources.${inref(first.id)} ${inref(elsewhere.id)}`
    );

    expect(find(shortId(first.id))?.index).toBe(0);
    expect(find(shortId(elsewhere.id))?.index).toBe(1);
    expect(absorbedBy.size).toBe(0);
  });

  it("keeps a later citation of the same document separated by prose", () => {
    const { find, absorbedBy } = indexed(
      [first, second],
      `One claim.${inref(first.id)} A separate claim.${inref(second.id)}`
    );

    expect(find(shortId(second.id))?.index).toBe(0);
    expect(absorbedBy.size).toBe(0);
  });

  it("neither suppresses nor absorbs a citation that also stands alone", () => {
    const { find, absorbedBy } = indexed(
      [first, second],
      `Together.${inref(first.id)} ${inref(second.id)} Alone.${inref(second.id)}`
    );

    expect(find(shortId(second.id))?.index).toBe(0);
    expect(absorbedBy.size).toBe(0);
  });

  it("folds a run of three passages into the first, in citation order", () => {
    const third = passage("44444444-dddd-4ddd-8ddd-dddddddddddd", DOC, 4);
    const { find, absorbedBy } = indexed(
      [first, second, third],
      `Everything.${inref(first.id)} ${inref(second.id)} ${inref(third.id)}`
    );

    expect(find(shortId(second.id))).toBeUndefined();
    expect(find(shortId(third.id))).toBeUndefined();
    expect(absorbedBy.get(shortId(first.id))).toEqual([second, third]);
  });

  it("absorbs a repeated passage only once", () => {
    const { absorbedBy } = indexed(
      [first, second],
      `A.${inref(first.id)} ${inref(second.id)} B.${inref(first.id)} ${inref(second.id)}`
    );

    expect(absorbedBy.get(shortId(first.id))).toEqual([second]);
  });

  it("never suppresses a citation id that matches no reference", () => {
    const { find } = indexed([first], `Claim.${inref(first.id)} <inref id="deadbeef"/>`);

    expect(find(shortId(first.id))?.index).toBe(0);
    expect(find("deadbeef")).toBeUndefined();
  });

  it("reports nothing for an answer without citations", () => {
    const { find, absorbedBy } = indexed([first], "Plain answer.");

    expect(find(shortId(first.id))).toBeUndefined();
    expect(absorbedBy.size).toBe(0);
  });
});
