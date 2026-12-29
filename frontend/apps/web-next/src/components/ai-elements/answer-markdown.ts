import type { Element, ElementContent, Root } from "hast";
import { defaultRehypePlugins, defaultRemarkPlugins } from "streamdown";
import { hasMathClass } from "./math";

// Keep Streamdown's GFM and sanitize/harden defaults in both the interactive
// answer and its clipboard representation. Math runs after sanitization.
export const answerRemarkPlugins = Object.values(defaultRemarkPlugins);
export const answerRehypePlugins = Object.values(defaultRehypePlugins);

declare module "hast" {
  interface ElementData {
    answerControl?: string;
  }
}

// Only our plugins create controls, after Streamdown has sanitized the HTML
// and rewritten fragment links. HAST data stays off the DOM: a heading id,
// an authored href or a data-* attribute cannot turn a link into a control.
export function answerControl(marker: string, label: string): Element {
  return {
    type: "element",
    tagName: "a",
    properties: {},
    data: { answerControl: marker },
    children: [{ type: "text", value: label }]
  };
}

export function controlMarker(node: Element | undefined): string | undefined {
  return node?.data?.answerControl;
}

/** Split prose only. Keep existing links, code and formula sources intact. */
export function linkAnswerText(
  parent: Root | Element,
  split: (value: string) => ElementContent[] | undefined
): void {
  for (let i = 0; i < parent.children.length; i++) {
    const child = parent.children[i]!;
    if (child.type === "text") {
      const parts = split(child.value);
      if (parts) {
        parent.children.splice(i, 1, ...parts);
        i += parts.length - 1;
      }
    } else if (
      child.type === "element" &&
      child.tagName !== "a" &&
      child.tagName !== "pre" &&
      child.tagName !== "code" &&
      !hasMathClass(child)
    ) {
      linkAnswerText(child, split);
    }
  }
}
