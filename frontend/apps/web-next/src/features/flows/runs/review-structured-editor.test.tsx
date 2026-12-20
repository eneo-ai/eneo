// @vitest-environment jsdom
import { cleanup, fireEvent, screen } from "@testing-library/react";
import { useState } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import messages from "@/lib/i18n/messages/sv.json";
import { expectNoAxeViolations } from "@/test/axe";
import { renderInApp } from "@/test/render";
import type { StructuredDraft } from "./review-draft";
import type { ReviewValue } from "./review-structured";
import { StructuredReviewEditor } from "./review-structured-editor";

const LONG_HELP =
  "Skriv beslutet så som det ska stå i protokollet, med paragraf, datum och vem som fattade det. " +
  "Använd hela meningar och inga förkortningar som läsaren inte känner till.";

const contract = {
  type: "object",
  properties: {
    beslut: { type: "string", title: "Beslut", description: LONG_HELP },
    ort: { type: "string", title: "Ort", description: "Var mötet hölls." },
    punkter: { type: "array", items: { type: "object", properties: { text: { type: "string" } } } }
  }
};

const original = { beslut: "Bifall", ort: "Sundsvall", punkter: [{ text: "a" }] };

function Editor({
  start,
  onChange
}: {
  start: ReviewValue;
  onChange?: (draft: StructuredDraft) => void;
}) {
  const [draft, setDraft] = useState<StructuredDraft>({
    kind: "structured",
    schema: contract,
    value: start
  });
  return (
    <StructuredReviewEditor
      id="editor"
      draft={draft}
      original={original}
      problem={null}
      onChange={(next) => {
        setDraft(next);
        onChange?.(next);
      }}
    />
  );
}

afterEach(cleanup);

describe("StructuredReviewEditor", () => {
  it("distinguishes a missing answer from an explicit empty option", () => {
    const schema = { type: "object", properties: { val: { type: "string", enum: ["", "Ja"] } } };
    const field = (value: ReviewValue) => (
      <StructuredReviewEditor
        id="choice"
        draft={{ kind: "structured", schema, value }}
        original={{}}
        problem={null}
        onChange={vi.fn()}
      />
    );
    const { rerender } = renderInApp(field({}));
    expect(screen.getByRole("combobox").textContent).toContain(
      messages.flow_run_extras_review_choose
    );
    rerender(field({ val: "" }));
    expect(screen.getByRole("combobox").textContent).toContain(messages.flow_runs_value_empty);
  });

  it("marks the fields that differ from the step's output, with what they were", async () => {
    const { container } = renderInApp(
      <Editor start={{ beslut: "Avslag", ort: "Sundsvall", punkter: [{ text: "a" }] }} />
    );

    expect(screen.getAllByText(messages.flow_run_review_changed)).toHaveLength(1);
    fireEvent.click(screen.getByRole("button", { name: messages.flow_run_review_previous_value }));
    expect(screen.getByText("Bifall")).toBeTruthy();
    await expectNoAxeViolations(container);
  });

  it("shows the step's own output read-only and goes back to the review", () => {
    renderInApp(<Editor start={{ beslut: "Avslag", ort: "Umeå", punkter: [] }} />);

    fireEvent.click(screen.getByRole("button", { name: messages.flow_run_review_show_original }));
    expect(screen.getByText(messages.flow_run_review_original_help)).toBeTruthy();
    expect(screen.queryByRole("textbox", { name: /Beslut/ })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: messages.flow_run_review_back_to_edit }));
    expect(screen.getByRole("textbox", { name: /Ort/ })).toBeTruthy();
  });

  it("keeps incomplete JSON in the draft and allows fields again after repair", () => {
    const changed = vi.fn();
    renderInApp(<Editor start={original} onChange={changed} />);

    fireEvent.click(screen.getByRole("button", { name: messages.flow_run_review_show_json }));
    const json = screen.getByRole("textbox", { name: messages.flow_run_review_json_payload });
    fireEvent.change(json, { target: { value: '{"beslut": "Avslag"' } });
    expect(screen.getByText(messages.flow_run_review_payload_invalid)).toBeTruthy();
    expect(changed).toHaveBeenLastCalledWith({
      kind: "structured",
      schema: contract,
      jsonText: '{"beslut": "Avslag"'
    });
    fireEvent.click(screen.getByRole("button", { name: messages.flow_run_review_show_fields }));
    expect(json.isConnected).toBe(true);
    fireEvent.click(screen.getByRole("button", { name: messages.flow_run_review_show_original }));
    fireEvent.click(screen.getByRole("button", { name: messages.flow_run_review_back_to_edit }));
    const restored = screen.getByRole<HTMLTextAreaElement>("textbox", {
      name: messages.flow_run_review_json_payload
    });
    expect(restored.value).toBe('{"beslut": "Avslag"');

    const jsonText = '{"beslut": "Avslag", "ort": "Sundsvall", "punkter": [{"text": "a"}]}';
    fireEvent.change(restored, { target: { value: jsonText } });
    expect(changed).toHaveBeenLastCalledWith({ kind: "structured", schema: contract, jsonText });
    fireEvent.click(screen.getByRole("button", { name: messages.flow_run_review_show_fields }));
    expect((screen.getByRole("textbox", { name: /Beslut/ }) as HTMLTextAreaElement).value).toBe(
      "Avslag"
    );
  });

  it("shows a newer saved value in an open JSON view without producing an edit", () => {
    const changed = vi.fn();
    const editor = (beslut: string) => (
      <StructuredReviewEditor
        id="editor"
        draft={{ kind: "structured", schema: contract, value: { ...original, beslut } }}
        problem={null}
        onChange={changed}
      />
    );
    const { rerender } = renderInApp(editor("Bifall"));
    fireEvent.click(screen.getByRole("button", { name: messages.flow_run_review_show_json }));
    rerender(editor("Avslag"));
    const json = screen.getByRole<HTMLTextAreaElement>("textbox", {
      name: messages.flow_run_review_json_payload
    });
    expect(JSON.parse(json.value)).toEqual({ ...original, beslut: "Avslag" });
    expect(changed).not.toHaveBeenCalled();
  });

  it("puts a long description behind a help button and keeps a short one under its field", () => {
    renderInApp(<Editor start={original} />);

    expect(screen.getByText("Var mötet hölls.")).toBeTruthy();
    expect(screen.queryByText(LONG_HELP)).toBeNull();
    const help = screen.getByRole("button", {
      name: messages.flow_run_review_field_help.replace("{label}", "Beslut")
    });
    expect(help.getAttribute("aria-expanded")).toBe("false");
    fireEvent.click(help);
    expect(screen.getByText(LONG_HELP)).toBeTruthy();
    expect(help.getAttribute("aria-expanded")).toBe("true");
  });
});
