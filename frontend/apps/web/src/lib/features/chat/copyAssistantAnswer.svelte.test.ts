import { afterEach, describe, expect, it, vi } from "vitest";
import CITATION_FORMS from "../../../../../../../backend/tests/fixtures/citation_forms.json";
import { copyAssistantAnswer } from "./copyAssistantAnswer";

afterEach(() => vi.restoreAllMocks());

async function copied(answer: string) {
  const writeText = vi.spyOn(navigator.clipboard, "writeText").mockResolvedValue(undefined);
  const write = vi.spyOn(navigator.clipboard, "write").mockResolvedValue(undefined);
  await copyAssistantAnswer(answer, "markdown");
  await copyAssistantAnswer(answer, "richtext");
  const item = write.mock.calls[0]![0][0]!;
  const read = async (type: string) => (await item.getType(type)).text();
  return {
    markdown: writeText.mock.calls[0]![0],
    html: await read("text/html"),
    plain: await read("text/plain")
  };
}

describe("copyAssistantAnswer", () => {
  it("keeps a date after a broken citation", async () => {
    const { markdown, html, plain } = await copied('Ansök <inref id="a5477f85.31/03.');
    for (const text of [markdown, html, plain]) expect(text).toContain("31/03.");
  });

  it.each(CITATION_FORMS)("leaves out a reference written as %j", async (form) => {
    const tag = form.replace("{}", "a5477f85");

    const { markdown, html, plain } = await copied(
      `Öppet **9–17** ${tag}. Stängt i juli.${tag}${tag} Ring oss.\n\n- Måndag ${tag}\n- Tisdag`
    );

    expect(markdown).toBe("Öppet **9–17**. Stängt i juli. Ring oss.\n\n- Måndag\n- Tisdag");
    expect(html).toContain("<p>Öppet <strong>9–17</strong>. Stängt i juli. Ring oss.</p>");
    expect(plain).toBe("Öppet 9–17. Stängt i juli. Ring oss.\n\nMåndag\nTisdag");
  });

  it("leaves out a reference that the answer was stopped in", async () => {
    const { markdown, plain } = await copied('Öppet **9–17** <inref id="a54');

    expect(markdown.trim()).toBe("Öppet **9–17**");
    expect(plain).toBe("Öppet 9–17");
  });

  it("copies the character that a reference begins with when the answer ends there", async () => {
    const { markdown, plain } = await copied("Mindre än skrivs <");

    expect(markdown).toBe("Mindre än skrivs <");
    expect(plain).toBe("Mindre än skrivs <");
  });
});
