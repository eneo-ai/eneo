import { describe, expect, it } from "vitest";
import messages from "@/lib/i18n/messages/sv.json";
import { testTranslator } from "@/test/i18n";
import { EneoApiError } from "@/lib/api/errors";
import { inputSizeRefusal, refusalText, runErrorText } from "./run-messages";

const t = testTranslator();

describe("inputSizeRefusal", () => {
  function refusal(context: Record<string, unknown>, reason = "flow_run_input_exceeds_limit") {
    return inputSizeRefusal(new EneoApiError("Refused", { status: 400, reason, context }), t, "sv");
  }

  it("keeps a one-byte overrun visible and distinguishes audio from other files", () => {
    const facts = { kind: "binary", measured: 1048577, ceiling: 1048576 };
    const audio = refusal({ ...facts, file_group: "audio" });
    expect(audio?.message).toMatch(/Ljudfilerna.*1\s048\s577 B.*1\s048\s576 B/);
    expect(refusal({ ...facts, file_group: "other" })?.message).toContain("Ljud och ren text");
    expect(refusal(facts)?.message).not.toContain("ljud");
  });

  it("mentions answers only when they were submitted with the files", () => {
    const error = new EneoApiError("Refused", {
      status: 400,
      reason: "flow_run_input_exceeds_limit",
      context: { kind: "inline_text", measured: 12288, ceiling: 8192 }
    });
    expect(inputSizeRefusal(error, t, "sv", { text: "Beskrivning" })?.message).toContain(
      "Svaren och texten"
    );
    expect(inputSizeRefusal(error, t, "sv", {})?.message).toContain("Texten från filerna");
  });

  it("does not infer a size from incomplete or contradictory evidence", () => {
    expect(refusal({ kind: "inline_text", ceiling: 1024 })).toBeNull();
    expect(refusal({ kind: "inline_text", ceiling: 1024, measured: 100 })).toBeNull();
    expect(refusal({ kind: "unknown", ceiling: 1024, measured: 1025 })).toBeNull();
  });

  it("keeps an answer-only limit independent of any file IDs in the response", () => {
    const result = refusal(
      { max_inline_text_bytes: 4096, counted_file_ids: ["doc"] },
      "flow_run_input_payload_too_large"
    );
    expect(result?.message).toContain("4 kB");
    expect(result?.budget).toBe("answers");
    expect(result?.countedFileIds).toBeUndefined();
  });

  it("distinguishes no counted files from an older response without that information", () => {
    const facts = { kind: "inline_text", measured: 12288, ceiling: 8192 };
    expect(refusal({ ...facts, counted_file_ids: [] })?.budget).toBe("answers");
    expect(refusal(facts)?.budget).toBe("inline_text");
    expect(refusal({ ...facts, counted_file_ids: [null] })?.countedFileIds).toBeUndefined();
  });
});

it("warns before a new run when the external tool may already have acted", () => {
  const error = new EneoApiError("Refused", {
    status: 409,
    reason: "flow_run_retry_prefix_unsupported",
    context: { reason: "tool_call_possible", step_order: 2 }
  });
  expect(refusalText(error, t)).toBe(messages.flow_runs_retry_tool_unknown);
});

describe("runErrorText", () => {
  it("only attributes a format error to a side the run identified", () => {
    const code = "typed_io_contract_violation";
    const text = (side: "input" | "output") =>
      runErrorText(
        { code, details: { contract_violation: { side, schema_rule: "type", json_pointer: "" } } },
        t
      );
    expect(text("input")).toBe(messages.flow_run_contract_input);
    expect(text("output")).toBe(messages.flow_run_contract_output);
    expect(runErrorText({ code, details: null }, t)).toBe(
      messages.flow_error_typed_io_contract_violation
    );
  });

  it("names the service and its status when an HTTP step was answered with an error", () => {
    const http = (status: number) =>
      runErrorText(
        {
          code: "typed_io_http_non_success",
          details: { http_status: status, http_host: "api.example.org" }
        },
        t
      );
    expect(http(401)).toBe(
      "Tjänsten api.example.org nekade anropet (status 401). Kontrollera inloggningen i steget."
    );
    expect(http(403)).toContain("nekade anropet (status 403)");
    expect(http(404)).toBe(
      "Adressen finns inte hos api.example.org (status 404). Kontrollera adressen i steget."
    );
    expect(http(500)).toBe(
      "Tjänsten api.example.org svarade med ett fel (status 500). Be en flödesredigerare kontrollera tjänsten."
    );
    // A stored error from before the facts existed keeps the code's own sentence.
    expect(runErrorText({ code: "typed_io_http_non_success", details: null }, t)).toBe(
      messages.flow_error_typed_io_http_non_success
    );
  });

  it("says why a step's tool was refused and, when the space turned it off, who can turn it on", () => {
    const refused = (refusal: string) =>
      runErrorText(
        { code: "typed_io_tool_not_allowed", details: { tool_refusal: refusal } } as Parameters<
          typeof runErrorText
        >[0],
        t
      );
    expect(refused("tool_switched_off_in_space")).toBe(
      `${messages.flow_step_editor_tool_refusal_tool_switched_off_in_space} ${messages.flow_run_tool_refused_ask_space_admin}`
    );
    expect(refused("server_not_in_space")).toBe(
      `${messages.flow_step_editor_tool_refusal_server_not_in_space} ${messages.flow_run_tool_refused_ask_space_admin}`
    );
    expect(refused("server_disabled")).toBe(messages.flow_step_editor_tool_refusal_server_disabled);
    expect(runErrorText({ code: "typed_io_tool_not_allowed", details: null }, t)).toBe(
      messages.flow_error_typed_io_tool_not_allowed
    );
  });

  it("does not tell a person to simplify their text when the Word runtime refused the template", () => {
    const text = runErrorText(
      {
        code: "typed_io_template_render_failed",
        details: { template_fill: { reason: "render_refused" } }
      },
      t
    );
    expect(text).toBe(messages.flow_run_template_fill_render_refused);
    expect(text).not.toMatch(/Förenkla/);
  });
});
