import DOMPurify from "dompurify";
import { marked } from "marked";

import type { Settings } from "@eneo/eneo-js";
import { stripInrefs } from "./inrefBuffer";

export type AssistantCopyFormat = "markdown" | "richtext";

const DEFAULT_COPY_FORMAT: AssistantCopyFormat = "markdown";
const COPY_FORMAT_SETTING_KEY = "preferred_text_format";

function getSanitizedRichTextHtml(markdown: string): string {
  const rendered = marked.parse(markdown, {
    gfm: true,
    breaks: true
  }) as string;
  return DOMPurify.sanitize(rendered, { FORBID_TAGS: ["style"] });
}

function getPlainTextFromHtml(html: string): string {
  const container = document.createElement("div");
  container.innerHTML = html;
  return container.innerText.trim();
}

export function getPreferredAssistantCopyFormat(
  settings?: Pick<Settings, "chatbot_widget"> | null
): AssistantCopyFormat {
  const preferred = settings?.chatbot_widget?.[COPY_FORMAT_SETTING_KEY];
  return preferred === "richtext" || preferred === "markdown" ? preferred : DEFAULT_COPY_FORMAT;
}

export function setPreferredAssistantCopyFormat(
  settings: Pick<Settings, "chatbot_widget">,
  format: AssistantCopyFormat
) {
  return {
    ...(settings.chatbot_widget ?? {}),
    [COPY_FORMAT_SETTING_KEY]: format
  };
}

export async function copyAssistantAnswer(answer: string, format: AssistantCopyFormat) {
  const markdown = stripInrefs(answer);
  if (format === "markdown") {
    await navigator.clipboard.writeText(markdown);
    return;
  }

  const html = getSanitizedRichTextHtml(markdown);
  const plainText = getPlainTextFromHtml(html);

  if (typeof ClipboardItem !== "undefined" && navigator.clipboard.write) {
    await navigator.clipboard.write([
      new ClipboardItem({
        "text/plain": new Blob([plainText], { type: "text/plain" }),
        "text/html": new Blob([html], { type: "text/html" })
      })
    ]);
    return;
  }

  await navigator.clipboard.writeText(plainText);
}
