import { describe, expect, it } from "vitest";
import BROKEN_CITATIONS from "../../../../../../backend/tests/fixtures/broken_citations.json";
import CITATION_FORMS from "../../../../../../backend/tests/fixtures/citation_forms.json";
import UNFINISHED_CITATIONS from "../../../../../../backend/tests/fixtures/unfinished_citations.json";
import { citedSourceIndices, resolveInrefs, stripInrefs, trimPartialInref } from "./inref";

const SOURCES = ["a5477f85-1111-4111-8111-111111111111", "b3291cc0-2222-4222-8222-222222222222"];

describe.each([
  ...CITATION_FORMS.map((form) => form.replace("{}", "b3291cc0")),
  '<inref id="B3291CC0"/>'
])("a citation written as %j", (tag) => {
  const answer = `Tio veckor${tag}.`;

  it("cites its source", () => {
    expect(citedSourceIndices(answer, SOURCES)).toEqual([1]);
    expect(resolveInrefs(answer, SOURCES)).toBe("Tio veckor\uE0002\uE001.");
    expect(stripInrefs(answer)).toBe("Tio veckor.");
  });

  it("never shows as raw markup, wherever a piece of the stream ends", () => {
    for (let end = 0; end <= answer.length; end++) {
      const shown = resolveInrefs(trimPartialInref(answer.slice(0, end)), SOURCES);
      expect("Tio veckor\uE0002\uE001.".startsWith(shown), shown).toBe(true);
    }
  });
});

describe.each(UNFINISHED_CITATIONS.map((form) => form.replace("{}", "a5477f85")))(
  "a citation that goes no further than %j",
  (unfinished) => {
    it.each(["\n\nSista dagen är 31 mars.", " i mars."])("keeps the text after it: %j", (text) => {
      const answer = `Ansök ${unfinished}${text}`;
      expect(stripInrefs(answer)).toBe(answer);
      expect(resolveInrefs(answer, SOURCES)).toBe(answer.replace("<", "&lt;"));
    });

    it.each(["31/03.", " om 5 > 3.", ""])("hides nothing after the next one: %j", (text) => {
      const answer = `Ansök ${unfinished}<inref id="b3291cc0"/>${text}`;
      expect(stripInrefs(answer)).toBe(`Ansök ${unfinished}${text}`);
      expect(resolveInrefs(answer, SOURCES)).toBe(
        `Ansök ${unfinished.replace("<", "&lt;")}\uE0002\uE001${text}`
      );
    });

    it("is hidden while it can be finished, and left out where the answer ends", () => {
      expect(trimPartialInref(`Ansök.${unfinished}`)).toBe("Ansök.");
      expect(stripInrefs(`Ansök.${unfinished}`)).toBe("Ansök.");
    });
  }
);

describe("resolveInrefs", () => {
  it("rewrites tags to private 1-based markers by id prefix", () => {
    expect(resolveInrefs('Fakta.<inref id="b3291cc0"/> Mer.<inref id="a5477f85"/>', SOURCES)).toBe(
      "Fakta.\uE0002\uE001 Mer.\uE0001\uE001"
    );
  });

  it("drops tags that match no source", () => {
    expect(resolveInrefs('Fakta.<inref id="deadbeef"/>', SOURCES)).toBe("Fakta.");
  });

  it("leaves text without tags untouched", () => {
    const text = "5 < 6 and [1] stays";
    expect(resolveInrefs(text, SOURCES)).toBe(text);
  });

  it("never converts raw numeric brackets in the model's answer", () => {
    expect(resolveInrefs('Text [1] [3]<inref id="a5477f85"/>', SOURCES)).toBe(
      "Text [1] [3]\uE0001\uE001"
    );
  });

  it("does not number a tag that the answer was stopped in", () => {
    expect(resolveInrefs('Fakta.<inref id="a5477f85"', SOURCES)).toBe("Fakta.");
  });
});

describe("citedSourceIndices", () => {
  it("orders distinct known sources by first complete citation and ignores repeats", () => {
    expect(
      citedSourceIndices(
        'A<inref id="b3291cc0"/> B<inref id="a5477f85"/> C<inref id="b3291cc0"/>',
        SOURCES
      )
    ).toEqual([1, 0]);
  });

  it("ignores incomplete and unknown tags", () => {
    expect(citedSourceIndices('A<inref id="deadbeef"/> B<inref id="a5477f85"', SOURCES)).toEqual(
      []
    );
  });
});

describe("stripInrefs", () => {
  it("removes tags without replacement", () => {
    expect(stripInrefs('Fakta.<inref id="a5477f85"/> Mer.')).toBe("Fakta. Mer.");
  });

  it("removes the spaces before a tag, and keeps a line break", () => {
    expect(stripInrefs('Öppet 9–17 <inref id="a5477f85"/>. Ring oss.')).toBe(
      "Öppet 9–17. Ring oss."
    );
    expect(stripInrefs('Öppet.\n<inref id="a5477f85"/>\nRing oss.')).toBe("Öppet.\n\nRing oss.");
  });

  // [1] stands for a tag.
  it.each([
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
  ])("keeps the space that a word needs: %s", (answer, copied) => {
    expect(stripInrefs(answer.replaceAll("[1]", '<inref id="a5477f85"/>'))).toBe(copied);
  });

  it("removes a tag with a space in it in full, also right before a word", () => {
    expect(stripInrefs('Läs policyn <inref id="a5477f85"> </inref>innan.')).toBe(
      "Läs policyn innan."
    );
  });

  it("removes a tag that the answer was stopped in", () => {
    const tag = '<inref id="a5477f85"/>';
    for (let end = "<inref".length; end < tag.length; end++) {
      expect(stripInrefs(`Fakta.${tag.slice(0, end)}`)).toBe("Fakta.");
    }
  });

  it.each(["<", "1 <<", "</", "a < b"])("keeps an answer that ends with %j in full", (answer) => {
    expect(stripInrefs(answer)).toBe(answer);
  });
});

describe("trimPartialInref", () => {
  it.each(BROKEN_CITATIONS)("keeps %j while streaming and when finished", (broken) => {
    const answer = `Ansök ${broken}`;
    expect(trimPartialInref(answer)).toBe(answer);
    expect(resolveInrefs(answer, SOURCES)).toBe(answer.replace("<", "&lt;"));
    expect(stripInrefs(answer)).toBe(answer);
  });

  it("removes complete unknown tags without making them sources", () => {
    const answer = 'Se <inref id="Taxa 20"/><inref id="abc.def"/><inref id="doc:42"/>.';
    expect(stripInrefs(answer)).toBe("Se.");
    expect(resolveInrefs(answer, SOURCES)).toBe("Se .");
    expect(citedSourceIndices(answer, SOURCES)).toEqual([]);
  });

  it("shows the text after a tag as soon as it can be no part of it", () => {
    for (const broken of [
      "<inref",
      "<inref id=",
      '<inref id="a5477f85"',
      '<inref id="a5477f85"/'
    ]) {
      const answer = `Ansök ${broken}\n\nSista dagen är 31 mars.`;
      expect(trimPartialInref(answer)).toBe(answer);
    }
  });

  it("hides an incomplete trailing tag", () => {
    expect(trimPartialInref("Svar <in")).toBe("Svar ");
    expect(trimPartialInref('Svar <inref id="a54')).toBe("Svar ");
  });

  it("keeps complete tags and ordinary angle brackets", () => {
    expect(trimPartialInref('Svar <inref id="a5477f85"/>')).toBe('Svar <inref id="a5477f85"/>');
    expect(trimPartialInref("5 < 6")).toBe("5 < 6");
  });
});
