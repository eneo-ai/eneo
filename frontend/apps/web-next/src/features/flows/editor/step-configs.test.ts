import { describe, expect, it } from "vitest";
import {
  argumentValue,
  contentTypeHeaderPart,
  documentContract,
  httpUrlProblemKey,
  longMaterialEligibility,
  newSourceRef,
  oneLineStart,
  perSourceProblem,
  readHttpConfig,
  readInputBindings,
  readLongMaterial,
  readRuntimeInput,
  readStepUpload,
  readDeliverable,
  readTemplateFill,
  runResultHost,
  runResultUrlFixed,
  stepCanBeDeliverable,
  stepDeliversArtifact,
  toolArguments,
  withDeliverable,
  withHttpConfig,
  withLongMaterial,
  withReviewChoice,
  withRuntimeInput,
  withTemplate,
  withToolConfig,
  writeInputBindings
} from "./step-configs";
import { stepConfigOf } from "./step-types";
import { makeStep } from "./testing/fixtures";

describe("underlag", () => {
  it("keeps what a chosen result stores beyond what the editor shows", () => {
    const stored = {
      question: "Jämför",
      source_refs: [
        { step_ref: "step_1", output: "text", label: "Ansökan", item_template: "{{item}}" }
      ]
    };
    const state = readInputBindings(stored);
    if (state.status !== "valid") throw new Error("expected valid bindings");
    const next = writeInputBindings(state.question, [
      ...state.sourceRefs,
      newSourceRef(2, "structured", "beslut")
    ]);
    expect(next).toEqual({
      question: "Jämför",
      source_refs: [
        { step_ref: "step_1", output: "text", label: "Ansökan", item_template: "{{item}}" },
        { step_ref: "step_2", output: "structured", field_path: "beslut" }
      ]
    });
    expect(writeInputBindings("  ", [])).toBeNull();
  });

  it("leaves bindings with keys it does not know alone", () => {
    expect(readInputBindings({ question: "x", unknown: 1 }).status).toBe("unsupported");
  });
});

describe("uploads", () => {
  it.each([
    ["document", true],
    ["file", true],
    ["text", false],
    ["any", false]
  ] as const)("shows the effective per-file requirement for %s", (input_type, required) => {
    const input_config = { runtime_input: { enabled: true, execution_mode: "per_source" } };
    expect(readStepUpload({ input_type, input_config }).required).toBe(required);
  });

  it("keeps a legacy audio restriction when editing the field label", () => {
    const input = { runtime_input: { enabled: true, accepted_mimetypes_override: ["audio/wav"] } };
    const renamed = withRuntimeInput(input, "audio", { label: "Samråd" });
    expect(readRuntimeInput(renamed).acceptedMimetypes).toEqual(["audio/wav"]);
  });

  it("resets MIME restrictions only when crossing between audio and documents", () => {
    const stored = withRuntimeInput(null, "document", {
      enabled: true,
      acceptedMimetypes: ["application/pdf", "text/x-custom"]
    });
    const file = withRuntimeInput(stored, "file", {});
    expect(readRuntimeInput(file).acceptedMimetypes).toEqual(["application/pdf", "text/x-custom"]);
    const audio = withRuntimeInput(file, "text", { inputFormat: "audio" });
    expect(readRuntimeInput(audio).acceptedMimetypes).toEqual([]);
    const wav = withRuntimeInput(audio, "audio", { acceptedMimetypes: ["audio/wav"] });
    expect(readRuntimeInput(withRuntimeInput(wav, "document", {})).acceptedMimetypes).toEqual([]);
  });

  it("offers per-source processing only for compatible inputs and JSON model steps", () => {
    const step = stepConfigOf(
      makeStep({
        input_type: "document",
        input_config: withRuntimeInput(null, "document", { enabled: true, maxFiles: 3 }),
        output_type: "json",
        output_contract: documentContract()
      })
    );
    const runtime = readRuntimeInput(step.input_config);
    expect(runtime.executionMode).toBe("single_call");
    expect(perSourceProblem(step, runtime)).toBeNull();
    expect(perSourceProblem({ ...step, input_type: "text" }, runtime)).toBe("input");
    expect(perSourceProblem({ ...step, output_mode: "compose_text" }, runtime)).toBe("output");
    expect(perSourceProblem({ ...step, output_type: "text" }, runtime)).toBe("output");
    expect(perSourceProblem(step, { ...runtime, maxFiles: null })).toBe("limit");
    expect(perSourceProblem(step, { ...runtime, inputFormat: "audio" })).toBe("input");
    for (const extra of [
      { item_map: true },
      { item_map: { max_items: 3 } },
      { text_processing: { mode: "summarize" } },
      { long_material: { mode: "digest" } }
    ]) {
      const input_config = { ...step.input_config, ...extra };
      expect(perSourceProblem({ ...step, input_config }, runtime)).toBe("processing");
    }
    const later = { ...step, input_source: "previous_step", input_type: "text" } as const;
    expect(perSourceProblem(later, runtime)).toBeNull();
    expect(perSourceProblem({ ...later, input_type: "json" }, runtime)).toBe("input");
    expect(
      perSourceProblem({ ...later, input_source: "all_previous_steps", input_type: "any" }, runtime)
    ).toBeNull();
  });

  it("requires the mapped documents list and its runtime-managed source fields", () => {
    const output_contract = documentContract();
    const step = stepConfigOf(
      makeStep({ input_type: "document", output_type: "json", output_contract })
    );
    const runtime = readRuntimeInput({ runtime_input: { enabled: true, max_files: 2 } });
    const item = output_contract.properties.documents.items;
    expect(perSourceProblem(step, runtime)).toBeNull();
    item.required = ["summary", "source_file_id", "source_label"];
    expect(perSourceProblem(step, runtime)).toBe("contract");
    item.required.push("extraction_warnings");
    item.properties.extraction_warnings.items.enum = ["unknown"];
    expect(perSourceProblem(step, runtime)).toBe("contract");
    const extra = { properties: { ...documentContract().properties, notes: { type: "string" } } };
    expect(perSourceProblem({ ...step, output_contract: extra }, runtime)).toBe("contract");
  });

  it("writes manual upload formats and MIME limits without changing other input configuration", () => {
    const stored = {
      future: 1,
      runtime_input: {
        enabled: true,
        required: true,
        max_files: 3,
        label: "Underlag",
        execution_mode: "per_source"
      }
    };
    const changed = withRuntimeInput(stored, "text", {
      inputFormat: "audio",
      acceptedMimetypes: ["audio/mpeg", "audio/ogg"]
    });
    expect(changed).toEqual({
      future: 1,
      runtime_input: {
        ...stored.runtime_input,
        input_format: "audio",
        accepted_mimetypes_override: ["audio/mpeg", "audio/ogg"]
      }
    });
    expect(
      readRuntimeInput(withRuntimeInput(changed, "text", { label: "Inspelning" }))
    ).toMatchObject({
      inputFormat: "audio",
      acceptedMimetypes: ["audio/mpeg", "audio/ogg"],
      required: true,
      maxFiles: 3
    });
    const defaults = withRuntimeInput(changed, "text", { acceptedMimetypes: [] });
    expect(defaults.runtime_input).not.toHaveProperty("accepted_mimetypes_override");
    expect(readRuntimeInput(defaults).acceptedMimetypes).toEqual([]);
    expect(stored.runtime_input).not.toHaveProperty("input_format");
  });

  it("keeps file-based steps tied to their input type", () => {
    expect(
      readRuntimeInput(withRuntimeInput(null, "document", { inputFormat: "audio" })).inputFormat
    ).toBe("document");
  });

  it("turning uploads off keeps their stored settings for later", () => {
    const stored = {
      runtime_input: {
        enabled: true,
        required: true,
        label: "Ansökan",
        execution_mode: "per_source"
      }
    };
    const next = withRuntimeInput(stored, "document", { enabled: false });
    expect(next.runtime_input).toEqual({
      enabled: false,
      required: true,
      label: "Ansökan",
      execution_mode: "per_source",
      input_format: "document"
    });
    expect(readRuntimeInput(next)).toMatchObject({ enabled: false, label: "Ansökan" });
  });
});

describe("HTTP", () => {
  it("keeps a body that sends the run's result as stored", () => {
    const stored = {
      url: "https://hook.example.org",
      auth: { mode: "none" },
      timeout_seconds: 30,
      body: { mode: "run_result" },
      custom_headers: [],
      response_format: null
    };
    const config = readHttpConfig(stored, "output");
    expect(config.body).toEqual({ mode: "run_result", template: null });
    expect(withHttpConfig(stored, { ...config, timeout_seconds: 45 })).toEqual({
      ...stored,
      timeout_seconds: 45
    });
  });

  it("writes no template for a body that sends the run's result", () => {
    const stored = {
      url: "https://hook.example.org",
      auth: { mode: "none" },
      timeout_seconds: 30,
      body: { mode: "json_template", template: '{"a": 1}' },
      custom_headers: [],
      response_format: null
    };
    const config = readHttpConfig(stored, "output");
    expect(
      withHttpConfig(stored, { ...config, body: { ...config.body, mode: "run_result" } }).body
    ).toEqual({ mode: "run_result" });
  });

  it("names the host the run's result goes to, only for an address it can be sent to", () => {
    const sender = (url: string) => ({ output_config: { url, body: { mode: "run_result" } } });
    expect(runResultHost(sender(" https://Mottagare.example.org/in?x=1 "))).toBe(
      "mottagare.example.org"
    );
    for (const url of ["", "http://mottagare.example.org/in", "https://{{ flow_input.host }}/in"]) {
      expect(runResultHost(sender(url))).toBeNull();
    }
  });

  it("holds a body that sends the run's result to the core's address and header rules", () => {
    expect(runResultUrlFixed("https://receiver.example.org/eneo/results")).toBe(true);
    expect(runResultUrlFixed("https://receiver.example.org/{{ flow_input.path }}")).toBe(false);
    expect(runResultUrlFixed("http://receiver.example.org/eneo/results")).toBe(false);
    // A sender names its own rule for any address it cannot send to: the general advice
    // (http:// when the step does not sign in) does not hold for it.
    for (const url of [
      "ftp://receiver.example.org/eneo",
      "https://anna:hemligt@receiver.example.org/eneo",
      "http://receiver.example.org/eneo",
      "https://receiver.example.org/{{ flow_input.path }}"
    ]) {
      expect(httpUrlProblemKey(url, true)).toBe("flow_step_editor_http_run_result_url_fixed");
    }
    expect(httpUrlProblemKey("ftp://receiver.example.org/eneo", false)).toBe(
      "flow_step_editor_http_url_invalid"
    );
    expect(httpUrlProblemKey("http://receiver.example.org/eneo", false)).toBeNull();
    expect(httpUrlProblemKey(" ", true)).toBe("flow_step_editor_http_url_missing");
    expect(httpUrlProblemKey("https://receiver.example.org/eneo", true)).toBeNull();
    const config = readHttpConfig(
      { url: "https://receiver.example.org", auth: { mode: "none" }, body: { mode: "run_result" } },
      "output"
    );
    expect(contentTypeHeaderPart(config)).toBeNull();
    expect(
      contentTypeHeaderPart({
        ...config,
        custom_headers: [
          { name: "X-Trace", value: "1", secret: false },
          { name: "content-type", value: "text/plain", secret: false }
        ]
      })
    ).toBe("more");
    expect(
      contentTypeHeaderPart({
        ...config,
        auth: { mode: "api_key", header_name: "Content-Type", key: "k" }
      })
    ).toBe("auth");
  });

  it("round-trips a stored secret as its sentinel and never as a value", () => {
    const stored = {
      url: "https://api.example.org",
      auth: { mode: "bearer_token", token: { $secret: "stored" } },
      timeout_seconds: 20,
      body: { mode: "none" },
      custom_headers: [{ name: "X-Key", value: { $secret: "stored" }, secret: true }],
      response_format: "json",
      text_processing: { mode: "summarize" }
    };
    const config = readHttpConfig(stored, "input");
    expect(config.auth).toEqual({ mode: "bearer_token", token: { $secret: "stored" } });
    expect(withHttpConfig(stored, config)).toEqual(stored);
  });
});

describe("tools", () => {
  it("writes the three keys of a tool and keeps the step's other input settings", () => {
    expect(
      withToolConfig(
        { text_processing: { mode: "summarize" } },
        { mcp_server_id: "s1", tool_id: "t1", arguments: { q: "{{flow_input.namn}}" } }
      )
    ).toEqual({
      text_processing: { mode: "summarize" },
      tool: { mcp_server_id: "s1", tool_id: "t1", arguments: { q: "{{flow_input.namn}}" } }
    });
  });

  it("reads an argument's text as its schema type, a reference always as text", () => {
    expect(argumentValue("5", "integer")).toEqual({ ok: true, value: 5 });
    expect(argumentValue("{{step_1.output.structured.antal}}", "integer")).toEqual({
      ok: true,
      value: "{{step_1.output.structured.antal}}"
    });
    expect(argumentValue("fem", "integer")).toEqual({ ok: false });
    expect(argumentValue("", "string")).toEqual({ ok: true, value: undefined });
    // Without a type, text that is valid JSON is stored as its value.
    expect(argumentValue("[\n 1,\n 2\n]", null)).toEqual({ ok: true, value: [1, 2] });
    // A text that is only a line break is empty: the argument is left out.
    expect(argumentValue("\n", "string")).toEqual({ ok: true, value: undefined });
    // Leading empty lines are part of a text and are kept.
    expect(argumentValue("\n\nSELECT 1", "string")).toEqual({ ok: true, value: "\n\nSELECT 1" });
  });
});

describe("toolArguments", () => {
  it("keeps what the approved schema says about an argument, for information", () => {
    const [list, limit, day, plain] = toolArguments({
      required: ["list"],
      properties: {
        limit: { type: "integer", minimum: 1, maximum: 50, default: 10 },
        day: { type: "string", format: "date" },
        list: { type: "array", items: { type: "string" } },
        plain: { type: "string", description: "Fri text" }
      }
    });
    expect(list).toMatchObject({ name: "list", required: true, type: "array", items: "string" });
    expect(limit).toMatchObject({ minimum: 1, maximum: 50, default: 10 });
    expect(day).toMatchObject({ format: "date" });
    expect(plain).toMatchObject({
      description: "Fri text",
      items: null,
      format: null,
      minimum: null,
      maximum: null,
      default: undefined
    });
  });
});

describe("templates", () => {
  it("keeps the bindings of placeholders the new template still has", () => {
    const stored = {
      template_asset_id: "a1",
      template_checksum: "abc",
      placeholders: ["namn", "datum"],
      bindings: { namn: "{{flow_input.namn}}", datum: "{{datum}}" },
      future: 1
    };
    const next = withTemplate(stored, {
      assetId: "a2",
      name: "Beslut.docx",
      placeholders: ["namn"]
    });
    expect(next).toEqual({
      template_asset_id: "a2",
      template_name: "Beslut.docx",
      placeholders: ["namn"],
      bindings: { namn: "{{flow_input.namn}}" },
      future: 1
    });
    expect(readTemplateFill(next).templateAssetId).toBe("a2");
  });
});

describe("review", () => {
  it("keeps the stored expiry when only the mode changes", () => {
    expect(withReviewChoice({ mode: "view", expires_after_seconds: 7200 }, "edit")).toEqual({
      mode: "edit",
      expires_after_seconds: 7200
    });
    expect(withReviewChoice({ mode: "view" }, "none")).toBeNull();
  });
});

describe("long material", () => {
  it("is set and cleared without touching the step's other input settings", () => {
    const stored = { runtime_input: { enabled: true, input_format: "document" } };
    const on = withLongMaterial(stored, true);
    expect(on).toEqual({ ...stored, long_material: { mode: "digest" } });
    expect(readLongMaterial(on)).toBe(true);
    expect(withLongMaterial(on, false)).toEqual(stored);
    expect(withLongMaterial({ long_material: { mode: "digest" } }, false)).toBeNull();
  });

  it("is offered only on a completion step that reads its material whole", () => {
    expect(
      longMaterialEligibility({
        output_mode: "pass_through",
        input_config: null,
        output_config: null
      })
    ).toBe("eligible");
    expect(
      longMaterialEligibility({ output_mode: "http_post", input_config: null, output_config: null })
    ).toBe("eligible");
    expect(
      longMaterialEligibility({
        output_mode: "compose_text",
        input_config: null,
        output_config: null
      })
    ).toBe("output");
    expect(
      longMaterialEligibility({
        output_mode: "pass_through",
        input_config: { text_processing: { mode: "summarize" } },
        output_config: null
      })
    ).toBe("text_processing");
    expect(
      longMaterialEligibility({
        output_mode: "pass_through",
        input_config: { item_map: { enabled: true } },
        output_config: null
      })
    ).toBe("mapped");
    expect(
      longMaterialEligibility({
        output_mode: "pass_through",
        input_config: { runtime_input: { enabled: true, execution_mode: "per_source" } },
        output_config: null
      })
    ).toBe("mapped");
  });
});

describe("deliverable", () => {
  it("makes a name one line and cuts it to the core's bound", () => {
    expect(oneLineStart("  Möte\n med\u200B  styrelsen\t ")).toBe("Möte med styrelsen");
    expect(oneLineStart(`${"a".repeat(119)} bcd`)).toBe("a".repeat(119));
    expect(oneLineStart("ä".repeat(121))).toBe("ä".repeat(120));
    expect(oneLineStart("   ")).toBe("");
  });

  it("can be text or a document of the step's own", () => {
    expect(stepCanBeDeliverable({ output_type: "text", output_mode: "pass_through" })).toBe(true);
    expect(stepCanBeDeliverable({ output_type: "text", output_mode: "compose_text" })).toBe(true);
    expect(stepCanBeDeliverable({ output_type: "docx", output_mode: "template_fill" })).toBe(true);
    expect(stepCanBeDeliverable({ output_type: "json", output_mode: "pass_through" })).toBe(false);
    expect(stepCanBeDeliverable({ output_type: "text", output_mode: "http_post" })).toBe(false);
    expect(stepCanBeDeliverable({ output_type: "json", output_mode: "speaker_mapping" })).toBe(
      false
    );
  });

  const stored = {
    template_asset_id: "asset-1",
    bindings: { namn: "{{flow_input.namn}}" },
    future: { kept: true }
  };

  it("is set and cleared without touching the step's other output settings", () => {
    const on = withDeliverable(stored, {
      label: "Till webbplatsen",
      file_name: "Standup {{flow_input.team}}"
    });
    expect(on).toEqual({
      ...stored,
      deliverable: { label: "Till webbplatsen", file_name: "Standup {{flow_input.team}}" }
    });
    expect(readDeliverable(on)).toEqual({
      label: "Till webbplatsen",
      file_name: "Standup {{flow_input.team}}"
    });
    expect(withDeliverable(on, null)).toEqual(stored);
    expect(withDeliverable({ deliverable: { label: "Eneo" } }, null)).toBeNull();
  });

  it("leaves an empty file name out, so the run's own naming applies", () => {
    expect(withDeliverable(null, { label: "Eneo", file_name: "" })).toEqual({
      deliverable: { label: "Eneo" }
    });
    expect(readDeliverable({ deliverable: { label: "Eneo" } })).toEqual({ label: "Eneo" });
    expect(readDeliverable({ future: 1 })).toBeNull();
    expect(readDeliverable(null)).toBeNull();
  });

  it("is something only a step that delivers a file can be", () => {
    expect(stepDeliversArtifact({ output_type: "docx", output_mode: "template_fill" })).toBe(true);
    expect(stepDeliversArtifact({ output_type: "pdf", output_mode: "render_verbatim" })).toBe(true);
    expect(stepDeliversArtifact({ output_type: "pdf", output_mode: "pass_through" })).toBe(true);
    expect(stepDeliversArtifact({ output_type: "text", output_mode: "pass_through" })).toBe(false);
    expect(stepDeliversArtifact({ output_type: "json", output_mode: "copy_input" })).toBe(false);
    // Outbound delivery sends the result away: it is never a file of the run.
    expect(stepDeliversArtifact({ output_type: "pdf", output_mode: "http_post" })).toBe(false);
  });
});
