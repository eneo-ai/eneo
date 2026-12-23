import { Node } from "@tiptap/core";
import Paragraph from "@tiptap/extension-paragraph";
import { UndoRedo } from "@tiptap/extensions";
import { EditorContent, useEditor } from "@tiptap/react";
import { useNonce } from "@/components/providers/nonce";

type ActiveFieldProps = {
  label: string;
  value: string;
  /** The id of a message about the field, such as why its text was not saved. */
  describedBy?: string;
  onEdit: (value: string) => void;
  onSave?: () => void;
};

// A placeholder owns the formatting. Only paragraphs and text cross this boundary.
const extensions = [
  Node.create({ name: "doc", topNode: true, content: "paragraph+" }),
  Paragraph,
  Node.create({ name: "text", group: "inline" }),
  UndoRedo
];

function ActiveField({ label, value, describedBy, onEdit, onSave }: ActiveFieldProps) {
  const nonce = useNonce();
  const editor = useEditor({
    extensions,
    injectNonce: nonce,
    autofocus: "end",
    content: {
      type: "doc",
      content: value.split("\n").map((line) => ({
        type: "paragraph",
        content: line ? [{ type: "text", text: line }] : []
      }))
    },
    editorProps: {
      attributes: {
        role: "textbox",
        "aria-label": label,
        "aria-multiline": "true",
        ...(describedBy ? { "aria-describedby": describedBy } : {}),
        class:
          "min-h-11 p-2 whitespace-pre-wrap wrap-anywhere rounded-ax-element focus:outline-ring focus:outline-2"
      },
      handleKeyDown: (_, event) => {
        if (!(event.ctrlKey || event.metaKey) || event.key.toLowerCase() !== "s") return false;
        event.preventDefault();
        onSave?.();
        return true;
      }
    },
    onUpdate: ({ editor }) => {
      const lines: string[] = [];
      editor.state.doc.forEach((paragraph) => lines.push(paragraph.textContent));
      onEdit(lines.join("\n"));
    }
  });
  return <EditorContent editor={editor} />;
}

type Props = ActiveFieldProps & {
  editable: boolean;
  /** Open for typing. The presentation editor keeps at most one field active. */
  isActive: boolean;
  onActivate: () => void;
};

/**
 * Text of a slide: a paragraph to read, a button that opens it, or its editor.
 * At most one editor is mounted, even on a slide with hundreds of cells.
 * Change on activation, not on blur, to keep the next click target in place.
 */
export function PresentationField({ editable, isActive, onActivate, ...field }: Props) {
  const { label, value, describedBy } = field;
  if (!editable) return <p className="p-2 wrap-anywhere whitespace-pre-wrap">{value}</p>;
  if (isActive) return <ActiveField {...field} />;
  return (
    <button
      type="button"
      className="rounded-ax-element hover:bg-ax-hover focus-visible:outline-ring min-h-11 w-full p-2 text-start wrap-anywhere whitespace-pre-wrap focus-visible:outline-2"
      aria-label={label + " " + value}
      aria-describedby={describedBy}
      onClick={onActivate}
    >
      {value || label}
    </button>
  );
}
