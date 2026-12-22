import type { Nodes, Root } from "hast";
import { toText } from "hast-util-to-text";
import rehypeStringify from "rehype-stringify";
import remarkParse from "remark-parse";
import remarkRehype from "remark-rehype";
import { unified, type Pluggable } from "unified";
import { holdsMath, katexStore, remarkLlmMath } from "./math";
import { answerRehypePlugins, answerRemarkPlugins } from "./answer-markdown";

const clipboardParser = unified()
  .use(remarkParse)
  .use(answerRemarkPlugins)
  .use(remarkLlmMath)
  .use(remarkRehype, { allowDangerousHtml: true })
  .use(answerRehypePlugins);

/**
 * An answer for the clipboard: its plain text at once, its HTML on demand.
 * Clipboard HTML cannot depend on the app's CSS, so formulas become MathML;
 * consumers without MathML support still get the plain-text twin.
 */
export function renderAnswerForClipboard(markdown: string): {
  plainText: string;
  html: () => Promise<string>;
} {
  const tree = clipboardParser.runSync(clipboardParser.parse(markdown), markdown) as Root;
  dropTableLayoutSpace(tree);
  const textTree = structuredClone(tree);
  addTableLineBreaks(textTree);
  return {
    // Read before formulas are typeset, so a plain-text paste holds each once.
    plainText: toText(textTree).trim(),
    html: async () => {
      const finish = unified()
        .use(await mathmlSteps(tree))
        .use(rehypeStringify);
      return finish.stringify(finish.runSync(structuredClone(tree)) as Root);
    }
  };
}

const TABLE_PARTS = new Set(["table", "thead", "tbody", "tfoot", "tr"]);

/**
 * Removes the line breaks between a table's rows and cells. A browser ignores
 * them, but `toText` writes each as a space, which would put one before every
 * cell but the first in a pasted table.
 */
function dropTableLayoutSpace(node: Nodes): void {
  if (!("children" in node)) return;
  if (node.type === "element" && TABLE_PARTS.has(node.tagName)) {
    node.children = node.children.filter(
      (child) => child.type !== "text" || child.value.trim() !== ""
    );
  }
  node.children.forEach(dropTableLayoutSpace);
}

const ROW_GROUPS = new Set(["thead", "tbody", "tfoot"]);

/**
 * Starts each group of table rows on a new line, for `toText` only: it breaks
 * the line between rows of the same group but not between groups, and does not
 * count a table as a block. Without this the header runs into the first row,
 * and a caption (bare content once sanitized) into the header.
 */
function addTableLineBreaks(node: Nodes): void {
  if (!("children" in node)) return;
  node.children.forEach(addTableLineBreaks);
  if (node.type !== "element" || node.tagName !== "table") return;
  node.tagName = "div";
  node.children = node.children.flatMap((part, index) =>
    index > 0 && part.type === "element" && ROW_GROUPS.has(part.tagName)
      ? [{ type: "element", tagName: "br", properties: {}, children: [] }, part]
      : [part]
  );
}

/**
 * MathML typesetting for an answer that holds a formula. It waits for KaTeX
 * and fails without it, so a copy never silently carries formulas as code; an
 * answer without one (money, the word "math") copies without KaTeX.
 */
async function mathmlSteps(tree: Root): Promise<Pluggable[]> {
  if (!holdsMath(tree)) return [];
  await katexStore.load();
  const mathml = katexStore.mathml();
  if (!mathml) throw new Error("KaTeX could not be loaded for the copied formulas");
  return [mathml];
}
