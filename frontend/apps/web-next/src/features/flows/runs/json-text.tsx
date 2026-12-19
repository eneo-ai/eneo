import { memo } from "react";

// Only complete JSON.stringify output reaches this renderer. Keep punctuation
// and whitespace verbatim, including escapes inside keys and string values.
const token = /("(?:[^"\\]|\\.)*"|-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?|true|false|null)/g;
const maxTokens = 160;

export const JsonText = memo(function JsonText({ text }: { text: string }) {
  if (!text || text.length > 4000) return text;

  // split alternates plain text and tokens. Bound the number of elements
  // even for a short, dense array of numbers.
  const parts = text.split(token, 2 * maxTokens + 2);
  if (parts.length > 2 * maxTokens + 1) return text;
  return parts.map((part, index) => {
    if (index % 2 === 0) return part;
    const color = parts[index + 1]?.startsWith(":")
      ? "text-ax-blue font-semibold"
      : part.startsWith('"')
        ? "text-ax-green"
        : part === "true" || part === "false" || part === "null"
          ? "text-ax-purple"
          : "text-ax-orange";
    return (
      <span key={index} className={color}>
        {part}
      </span>
    );
  });
});
