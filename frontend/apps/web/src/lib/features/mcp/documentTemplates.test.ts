import { expect, test } from "vitest";
import { wordTemplates } from "./documentTemplates";

test("an assistant's choices are the Word templates only", () => {
  const word = { id: "1", name: "Rapport", is_default: false, family: "word" };
  const slides = { id: "2", name: "Bilder", is_default: true, family: "powerpoint" };
  // An older backend names no family: every template is then a Word file.
  const unnamed = { id: "3", name: "Brev", is_default: false };
  expect(wordTemplates([word, slides, unnamed])).toEqual([word, unnamed]);
});

test("the admin library, which names no family, is told by the file", () => {
  const files = ["Rapport.docx", "Bilder.potx", "Bilder.PPTX"].map((filename) => ({
    filename,
    is_default: false
  }));
  expect(wordTemplates(files)).toEqual([files[0]]);
});
