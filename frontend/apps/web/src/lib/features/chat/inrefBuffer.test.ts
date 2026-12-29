import { describe, expect, it } from "vitest";
import BROKEN_CITATIONS from "../../../../../../../backend/tests/fixtures/broken_citations.json";
import CITATION_FORMS from "../../../../../../../backend/tests/fixtures/citation_forms.json";
import UNFINISHED_CITATIONS from "../../../../../../../backend/tests/fixtures/unfinished_citations.json";
import { splitPendingInref, stripInrefs, withoutCutOffInref } from "./inrefBuffer";

const A = '<inref id="aaaaaaaa"/>';
const B = '<inref id="bbbbbbbb"></inref>';

describe("splitPendingInref", () => {
  it("releases text without a possible tag", () => {
    expect(splitPendingInref("plain text")).toEqual(["plain text", ""]);
    expect(splitPendingInref("1 < 2 and 3 > 2")).toEqual(["1 < 2 and 3 > 2", ""]);
  });

  it("withholds an unfinished tag, however short", () => {
    expect(splitPendingInref("Se <")).toEqual(["Se ", "<"]);
    expect(splitPendingInref("Se <inr")).toEqual(["Se ", "<inr"]);
    expect(splitPendingInref('Se <inref id="aaaa')).toEqual(["Se ", '<inref id="aaaa']);
  });

  it("releases text that starts like a tag but cannot become one", () => {
    // The renderer needs whitespace after the tag name.
    expect(splitPendingInref("<inreference prose")).toEqual(["<inreference prose", ""]);
    expect(splitPendingInref("Se <inrefs och mer")).toEqual(["Se <inrefs och mer", ""]);
    // "<inref" at the end of a chunk is still a possible tag.
    expect(splitPendingInref("Se <inref")).toEqual(["Se ", "<inref"]);
    expect(splitPendingInref("Se <inref ")).toEqual(["Se ", "<inref "]);
    expect(splitPendingInref("Se <inref/prose")).toEqual(["Se <inref/prose", ""]);
    expect(splitPendingInref("Se <inref\n")).toEqual(["Se ", "<inref\n"]);
    // A malformed restart releases the earlier fragment and keeps the new "<".
    expect(splitPendingInref("<inref <")).toEqual(["<inref ", "<"]);
  });

  it("releases a complete tag", () => {
    expect(splitPendingInref(`Se ${A} mer`)).toEqual([`Se ${A} mer`, ""]);
    expect(splitPendingInref('<inref id="x"></inref>')).toEqual(['<inref id="x"></inref>', ""]);
  });

  it.each(CITATION_FORMS)("keeps %j intact through every split", (form) => {
    const tag = form.replace("{}", "A5477f85");
    for (let cut = 0; cut <= tag.length; cut++) {
      const [first, held] = splitPendingInref(tag.slice(0, cut));
      const [rest, pending] = splitPendingInref(held + tag.slice(cut));
      expect(first === "" || first.endsWith(">")).toBe(true);
      expect([first + rest, pending]).toEqual([tag, ""]);
    }
  });

  it("releases earlier complete citations but not a trailing unfinished one", () => {
    expect(splitPendingInref(`${A} mer <inref id="bbbb`)).toEqual([`${A} mer `, '<inref id="bbbb']);
    expect(splitPendingInref(`a < b ${A}<`)).toEqual([`a < b ${A}`, "<"]);
  });

  it("never shows a partial tag, whichever way the stream is split", () => {
    const answer = `Se ${A} och ${B} för mer.`;
    for (let cut = 1; cut < answer.length; cut++) {
      for (let cut2 = cut + 1; cut2 <= answer.length; cut2++) {
        const chunks = [answer.slice(0, cut), answer.slice(cut, cut2), answer.slice(cut2)];
        let pending = "";
        let shown = "";
        for (const chunk of chunks) {
          const [ready, rest] = splitPendingInref(pending + chunk);
          pending = rest;
          shown += ready;
          // What is shown so far must not end inside a tag.
          expect(shown.lastIndexOf("<"), `after chunks ${JSON.stringify(chunks)}`).toBeLessThan(
            shown.lastIndexOf(">") + 1
          );
        }
        expect(shown + pending).toBe(answer);
      }
    }
  });
});

describe.each(UNFINISHED_CITATIONS.map((form) => form.replace("{}", "aaaaaaaa")))(
  "a citation that goes no further than %j",
  (unfinished) => {
    it.each(["\n\nSista dagen är 31 mars.", " i mars."])("keeps the text after it: %j", (text) => {
      const answer = `Ansök ${unfinished}${text}`;
      expect(stripInrefs(answer)).toBe(answer);
      expect(withoutCutOffInref(answer)).toBe(answer);
    });

    it.each(["31/03.", " om 5 > 3.", ""])("hides nothing after the next one: %j", (text) => {
      const answer = `Ansök ${unfinished}${A}${text}`;
      expect(stripInrefs(answer)).toBe(`Ansök ${unfinished}${text}`);
      expect(withoutCutOffInref(answer)).toBe(answer);
    });

    it("is held back while it can be finished, and left out where the answer ends", () => {
      expect(splitPendingInref(`Ansök.${unfinished}`)).toEqual(["Ansök.", unfinished]);
      expect(stripInrefs(`Ansök.${unfinished}`)).toBe("Ansök.");
    });
  }
);

describe("a stream with a citation that is never finished", () => {
  it("goes on as soon as the text can be no part of one", () => {
    const text = "\n\nSista dagen är 31 mars.";
    for (const broken of [
      "<inref",
      "<inref id=",
      '<inref id="aaaaaaaa"',
      '<inref id="aaaaaaaa"/'
    ]) {
      const answer = `Ansök ${broken}${text}`;
      for (let cut = 0; cut <= answer.length; cut++) {
        const [first, held] = splitPendingInref(answer.slice(0, cut));
        const [rest, pending] = splitPendingInref(held + answer.slice(cut));
        expect([first + rest, pending], `${broken} cut at ${cut}`).toEqual([answer, ""]);
      }
    }
  });

  it.each(BROKEN_CITATIONS)("releases %j at every chunk boundary", (broken) => {
    const answer = `Ansök ${broken}`;
    for (let cut = 0; cut <= answer.length; cut++) {
      const [first, held] = splitPendingInref(answer.slice(0, cut));
      const [rest, pending] = splitPendingInref(held + answer.slice(cut));
      expect([first + rest, pending]).toEqual([answer, ""]);
    }
    expect(stripInrefs(answer)).toBe(answer);
    expect(withoutCutOffInref(answer)).toBe(answer);
  });

  it("releases a non-hex id but removes a complete unknown tag from a copy", () => {
    const text = 'Se <inref id="Taxa 20';
    expect(splitPendingInref(text)).toEqual([text, ""]);
    expect(stripInrefs(`${text}"/><inref id="doc-z"/>.`)).toBe("Se.");
  });
});

describe("stripInrefs", () => {
  // [1] stands for a tag.
  it.each([
    ["Öppet 9–17 [1]. Ring oss.", "Öppet 9–17. Ring oss."],
    ["Öppet.\n[1]\nRing oss.", "Öppet.\n\nRing oss."],
    ["Läs policyn [1]innan du ansöker.", "Läs policyn innan du ansöker."],
    ["Läs policyn [1][1]innan du ansöker.", "Läs policyn innan du ansöker."],
    ["Läs policyn [1]**innan** du ansöker.", "Läs policyn **innan** du ansöker."],
    ["Läs policyn [1](se bilagan).", "Läs policyn (se bilagan)."],
    ["- [1]Öppet 9–17", "- Öppet 9–17"],
    ["1. Ring oss.\n   [1]Öppet 9–17", "1. Ring oss.\n   Öppet 9–17"],
    ["**Öppet 9–17 [1]** på vardagar", "**Öppet 9–17** på vardagar"],
    ["Det heter ”öppet [1]” och", "Det heter ”öppet” och"],
    ["Det heter [1]”öppet” och", "Det heter ”öppet” och"],
    ["(öppet 9–17 [1] [1]).", "(öppet 9–17)."],
    ["Öppet 9–17 [1]", "Öppet 9–17"]
  ])("takes the space before a tag, unless a word needs it: %s", (answer, copied) => {
    expect(stripInrefs(answer.replaceAll("[1]", A))).toBe(copied);
  });

  it("removes a tag with a space in it in full, also right before a word", () => {
    expect(stripInrefs('Läs policyn <inref id="aaaaaaaa"> </inref>innan.')).toBe(
      "Läs policyn innan."
    );
  });
});
