import { afterEach, expect, it, vi } from "vitest";
import { copyAssistantAnswer } from "./copyAssistantAnswer";

afterEach(() => vi.restoreAllMocks());

it("copies formatted answer text and links without citation markers or embedded styles", async () => {
  const write = vi.spyOn(navigator.clipboard, "write").mockResolvedValue(undefined);
  const answer =
    '**Handbok** <inref id="aaaaaaaa"/>[Rapport](https://example.test/rapport)\n\n<style>p { color: red }</style>';

  await copyAssistantAnswer(answer, "richtext");

  const item = write.mock.calls[0]![0][0]!;
  const html = await (await item.getType("text/html")).text();
  const plain = await (await item.getType("text/plain")).text();
  const document = new DOMParser().parseFromString(html, "text/html");
  expect(document.querySelector("strong")?.textContent).toBe("Handbok");
  expect(document.querySelector("a")?.getAttribute("href")).toBe("https://example.test/rapport");
  expect(document.querySelector("style,inref")).toBeNull();
  expect(plain).toContain("Handbok");
  expect(plain).toContain("Rapport");
});
