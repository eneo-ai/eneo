import { describe, expect, it } from "vitest";
import { testTranslator } from "@/test/i18n";
import { diagramFits, flowDiagram } from "./flow-diagram";
import { makeStep } from "./flow-fixtures";
import type { FlowPublic, FlowStep } from "./flows-api";

const sv = testTranslator("sv");
const en = testTranslator("en");

function diagram(
  steps: FlowStep[],
  texts: Record<number, string> = {},
  metadataJson: FlowPublic["metadata_json"] = null
) {
  const prompts = new Map(steps.map((step) => [step.assistant_id, texts[step.step_order] ?? ""]));
  return flowDiagram(steps, prompts, sv, 7, metadataJson);
}

function toolStep(query: string, order = 2) {
  return makeStep(order, {
    input_source: "tool",
    input_config: {
      tool: {
        mcp_server_id: "private-server",
        tool_id: "private-tool",
        arguments: { query }
      }
    }
  });
}

function completeDiagram(steps: FlowStep[]) {
  const graph = diagram(steps);
  if (!graph) throw new Error("Expected a complete diagram");
  return graph;
}

const fits = (steps: FlowStep[]) => diagramFits(completeDiagram(steps));

describe("flowDiagram", () => {
  it("labels the configured revision, step types and review in both languages", () => {
    const step = makeStep(1, {
      input_type: "audio",
      output_mode: "transcribe_only",
      review_policy: { mode: "view" }
    });
    const graph = diagram([step]);
    expect(graph?.title).toBe("Konfigurerat flöde · revision 7");
    expect(graph?.description).toContain("Numren visar körordningen.");
    expect(graph?.nodes).toContainEqual({
      id: "s1",
      kind: "step",
      order: 1,
      lines: ["Steg 1", "Ljud → Text, transkriberat ljud", "Pausar för godkännande"],
      details: {
        input: "Ljud",
        output: "Text",
        operation: "Transkribera ljud",
        review: "Pausar för godkännande"
      }
    });
    const english = flowDiagram([step], new Map(), en, 8);
    expect(english?.title).toBe("Configured flow · revision 8");
    expect(english?.nodes.find((node) => node.kind === "step")?.lines).toEqual([
      "Step 1",
      "Audio → Text, transcribed audio",
      "Pauses for approval"
    ]);
    expect(english?.nodes.find((node) => node.kind === "step")?.details).toEqual({
      input: "Audio",
      output: "Text",
      operation: "Transcribe audio",
      review: "Pauses for approval"
    });
  });

  it("names configured formats, keeping intermediate JSON and file names out of the delivery", () => {
    const graph = diagram([
      makeStep(1, { input_type: "document", output_type: "json" }),
      makeStep(2, {
        output_type: "pdf",
        output_config: { deliverable: { label: "Private", file_name: "Private.pdf" } }
      }),
      makeStep(3, { output_type: "docx" })
    ]);
    expect(graph?.nodes.find((node) => node.id === "s1")?.details).toEqual({
      input: "Dokument",
      output: "JSON",
      operation: "Bearbeta med AI"
    });
    expect(graph?.nodes.find((node) => node.kind === "delivery")?.details).toEqual({
      output: "PDF, Word (.docx)"
    });
    expect(JSON.stringify(graph)).not.toMatch(/private/i);
  });

  it("keeps two reads of the same material independent and only delivers the chosen outputs", () => {
    const first = makeStep(1);
    const second = makeStep(2, { input_source: "flow_input" });
    const independent = diagram([second, first]);
    expect(independent?.nodes.filter((node) => node.kind === "source")).toEqual([
      { id: "material", kind: "source", lines: ["Det som skickas in"] }
    ]);
    expect(independent?.edges).toEqual([
      { source: "material", target: "s1" },
      { source: "material", target: "s2" },
      { source: "s2", target: "delivery" }
    ]);
    expect(diagram([first, second], { 2: "{{step_1.output.text}}" })?.edges).toContainEqual({
      source: "s1",
      target: "s2"
    });
    expect(
      diagram([makeStep(1, { output_type: "json" })])?.nodes.some(
        (node) => node.kind === "delivery"
      )
    ).toBe(false);
  });

  it("honours explicit sources and ignores a shared assistant's prompt on a deterministic step", () => {
    const graph = diagram(
      [
        makeStep(1),
        makeStep(2, {
          output_mode: "compose_text",
          assistant_id: "assistant-3",
          input_bindings: { question: "Fast text" }
        }),
        makeStep(3, { input_bindings: { question: "{{step_1.output.text}}" } })
      ],
      { 3: "{{step_1.output.text}}" }
    );
    expect(graph?.edges).toEqual([
      { source: "material", target: "s1" },
      { source: "s1", target: "s3" },
      { source: "s3", target: "delivery" }
    ]);
  });

  it("reads a saved source ref as a decimal step number or an exact name, never a prompt", () => {
    const first = makeStep(1, { user_description: "datum" });
    const second = makeStep(2, { user_description: "step_1" });
    const compose = (stepRef: string) =>
      makeStep(3, {
        output_mode: "compose_text",
        input_bindings: { source_refs: [{ step_ref: stepRef, output: "text" }] }
      });
    for (const ref of ["step_01", "step_1", " step_０١ ", "step_𝟙", "datum"]) {
      const graph = diagram([first, second, compose(ref)]);
      expect(
        graph?.edges.filter((edge) => edge.target === "s3"),
        ref
      ).toEqual([{ source: "s1", target: "s3" }]);
    }
    for (const ref of [
      "step_0",
      "step_03",
      "step_04",
      "step_1_deleted",
      "step_1.output.text",
      "step_¹",
      "step_ 1",
      "step_1x",
      "step_" + "0".repeat(4300) + "1",
      "flow_input",
      "föregående_steg",
      "unknown"
    ]) {
      expect(diagram([first, second, compose(ref)]), ref).toBeNull();
    }
    expect(diagram([makeStep(1), makeStep(2)], { 2: "{{step_01.output.text}}" })).toBeNull();
  });

  it("uses the bound upload and named step instead of also adding the implicit predecessor", () => {
    const graph = completeDiagram([
      makeStep(1),
      makeStep(2),
      makeStep(3, {
        input_config: { runtime_input: { enabled: true, required: true } },
        input_bindings: { question: "{{step_input.text}} {{step_1.output.text}}" }
      })
    ]);
    expect(graph.edges.filter((edge) => edge.target === "s3")).toEqual([
      { source: "s1", target: "s3" },
      { source: "material", target: "s3" }
    ]);
  });

  it("shows only positive resource counts for the model step's own assistant", () => {
    const shared = "private-shared-assistant";
    const empty = "private-empty-assistant";
    const steps = [
      makeStep(1, { assistant_id: empty }),
      makeStep(2, { assistant_id: shared, output_mode: "compose_text" }),
      makeStep(3, { assistant_id: shared })
    ];
    const prompts = new Map([
      [shared, "private instruction"],
      [empty, ""]
    ]);
    const counts = new Map([
      [shared, { collections: 1, sites: 2, integrations: 3, files: 4 }],
      [empty, { collections: 0, sites: 0, integrations: 0, files: 0 }]
    ]);
    const graph = flowDiagram(steps, prompts, sv, 7, null, counts);
    const details = (id: string) => graph?.nodes.find((node) => node.id === id)?.details;
    expect(details("s1")).not.toHaveProperty("resources");
    expect(details("s2")).not.toHaveProperty("resources");
    expect(details("s3")?.resources).toEqual([
      sv("flows_diagram_collections", { count: 1 }),
      sv("flows_diagram_sites", { count: 2 }),
      sv("flows_diagram_integrations", { count: 3 }),
      sv("flows_diagram_files", { count: 4 })
    ]);
    expect(graph?.edges).toEqual(diagram(steps)?.edges);
    expect(JSON.stringify(graph)).not.toContain("private");
  });

  it("keeps the sender's header reads separate from the delivery and ignores its input source", () => {
    const send = makeStep(4, {
      input_source: "all_previous_steps",
      output_mode: "http_post",
      output_config: {
        url: "https://private.example/path",
        body: { mode: "run_result" },
        custom_headers: [{ name: "X-Private", value: "{{step_2.output.text}} {{datum}}" }]
      }
    });
    const graph = diagram([
      makeStep(1, { output_config: { deliverable: { label: "Private" } } }),
      makeStep(2),
      makeStep(3),
      send
    ]);
    expect(graph?.edges.filter((edge) => edge.target === "delivery")).toEqual([
      { source: "s1", target: "delivery" },
      { source: "s3", target: "delivery" }
    ]);
    expect(graph?.edges.filter((edge) => edge.target === "s4")).toEqual([
      { source: "s2", target: "s4", label: "HTTP-huvud" },
      { source: "delivery", target: "s4" }
    ]);
    expect(graph?.nodes.find((node) => node.id === "s4")?.details).toEqual({
      input: "Leverans",
      output: "JSON",
      operation: "Skickar leveransen via HTTP",
      external: "HTTP POST"
    });
    expect(JSON.stringify(graph)).not.toMatch(/private/i);
    expect(diagram([makeStep(1, { output_type: "json" }), { ...send, step_order: 2 }])).toBeNull();
  });

  it("distinguishes an unknown sender header name from a declared field or step", () => {
    const steps = [
      makeStep(1, { user_description: "Granska" }),
      makeStep(2, {
        output_mode: "http_post",
        output_config: {
          url: "https://private.example/",
          body: { mode: "run_result" },
          custom_headers: [{ name: "X-Private", value: "{{Granska}} {{ärende}}" }]
        }
      })
    ];
    expect(diagram(steps)).toBeNull();
    const metadata = {
      form_schema: { fields: [{ name: "ärende", label: "Privat ärende" }] }
    };
    const graph = diagram(steps, {}, metadata);
    expect(graph?.edges.filter((edge) => edge.label)).toEqual([
      { source: "s1", target: "s2", label: "HTTP-huvud" },
      { source: "material", target: "s2", label: "HTTP-huvud" }
    ]);
    expect(JSON.stringify(graph)).not.toMatch(/granska|ärende/i);
  });

  it("only follows a Word template's bound fields and omits incomplete templates", () => {
    const word = makeStep(3, { output_mode: "template_fill", output_type: "docx" });
    const steps = [makeStep(1), makeStep(2)];
    expect(diagram([...steps, word])).toBeNull();
    const graph = diagram([
      ...steps,
      {
        ...word,
        output_config: {
          template_asset_id: "private-template",
          bindings: { title: "{{step_1.output.text}}" }
        }
      }
    ]);
    expect(graph?.edges.filter((edge) => edge.target === "s3")).toEqual([
      { source: "s1", target: "s3" }
    ]);
    expect(graph?.nodes.find((node) => node.id === "s3")?.details).toEqual({
      output: "Word (.docx)",
      operation: "Fyll i Word-mall"
    });
    const wordLine = graph?.nodes.find((node) => node.id === "s3")?.lines[1];
    expect(wordLine).toContain("Word");
    expect(wordLine).not.toContain("→");
    expect(JSON.stringify(graph)).not.toContain("private-template");
  });

  it("keeps the same dependency for a spaced step path and a step name", () => {
    const steps = [makeStep(1, { user_description: "Läs text" }), makeStep(2), makeStep(3)];
    for (const prompt of ["{{step_1 . output.text}}", "{{ Läs text }}"]) {
      expect(diagram(steps, { 3: prompt })?.edges.filter((edge) => edge.target === "s3")).toEqual([
        { source: "s1", target: "s3" },
        { source: "s2", target: "s3" }
      ]);
    }
    expect(diagram(steps, { 3: "{{step_1_deleted . output.text}}" })).toBeNull();
  });

  it("matches a saved step name in full even when it starts like an alias or deletion marker", () => {
    const reader = makeStep(2, { input_source: "flow_input" });
    for (const name of [
      "step_2_check",
      "step_2_deleted_check",
      "step_02",
      "step_0",
      "step_9",
      "step_1_deleted"
    ]) {
      const steps = [makeStep(1, { user_description: name }), reader];
      const graph = diagram(steps, { 2: "{{ " + name + " }}" });
      expect(
        graph?.edges.filter((edge) => edge.target === "s2"),
        name
      ).toEqual([
        { source: "s1", target: "s2" },
        { source: "material", target: "s2" }
      ]);
    }
    expect(diagram([makeStep(1), reader], { 2: "{{step_2_check}}" })).toBeNull();
  });

  it("uses the first saved name in run order and keeps real aliases and deletion markers distinct", () => {
    const first = makeStep(1, { user_description: "step_2_check" });
    const second = makeStep(2, { user_description: "step_2_check" });
    const reader = makeStep(3, { input_bindings: { question: "Fast text" } });
    const steps = [second, first, reader];
    const incoming = (name: string) =>
      diagram(steps, { 3: "{{" + name + "}}" })?.edges.filter((edge) => edge.target === "s3");
    expect(incoming("step_2_check")).toEqual([{ source: "s1", target: "s3" }]);
    expect(incoming("step_2 . output.text")).toEqual([{ source: "s2", target: "s3" }]);
    const collision = makeStep(1, { user_description: "step_2" });
    const graph = diagram([collision, second, reader], { 3: "{{step_2}}" });
    expect(graph?.edges.filter((edge) => edge.target === "s3")).toEqual([
      { source: "s2", target: "s3" }
    ]);
    expect(incoming("step_1_deleted")).toBeUndefined();
  });

  it("trims upload path segments without dropping empty or invalid indexes", () => {
    const steps = [
      makeStep(1),
      makeStep(2, { input_config: { runtime_input: { enabled: true, required: true } } })
    ];
    for (const prompt of ["{{step_input.file_ids. 0}}", "{{step_input . file_ids . 0}}"]) {
      const graph = diagram(steps, { 2: prompt });
      expect(graph?.edges.filter((edge) => edge.target === "s2")).toEqual([
        { source: "s1", target: "s2" },
        { source: "material", target: "s2" }
      ]);
    }
    for (const index of [" ", " . 0", "-1", "0.1"]) {
      expect(diagram(steps, { 2: "{{step_input.file_ids." + index + "}}" })).toBeNull();
    }
  });

  it("gives the section number precedence over a step name only in a per-section prompt", () => {
    const first = makeStep(1, { user_description: "section_index" });
    const section = makeStep(3, {
      output_type: "json",
      input_config: { text_processing: { mode: "process_each_section" } }
    });
    const incoming = (reader: FlowStep) => {
      const graph = diagram([first, makeStep(2), reader], { 3: "{{section_index}}" });
      return graph?.edges.filter((edge) => edge.target === "s3");
    };
    expect(incoming(section)).toEqual([{ source: "s2", target: "s3" }]);
    expect(incoming(makeStep(3))).toEqual([
      { source: "s1", target: "s3" },
      { source: "s2", target: "s3" }
    ]);
    expect(incoming({ ...section, input_bindings: { question: "{{section_index}}" } })).toEqual([
      { source: "s1", target: "s3" }
    ]);
    expect(diagram([first, makeStep(2), section], { 3: "{{section_index.value}}" })).toBeNull();
  });

  it("separates form paths from literal step names in source refs", () => {
    const form = { form_schema: { fields: [{ name: "case_id" }] } };
    for (const name of ["flow_input.case_id", "flow.input.case_id"]) {
      const first = makeStep(1, { user_description: name });
      const steps = [first, makeStep(2), makeStep(3)];
      const graph = diagram(steps, { 3: "{{ " + name + " }}" }, form);
      expect(graph?.edges.filter((edge) => edge.target === "s3")).toEqual([
        { source: "s2", target: "s3" },
        { source: "material", target: "s3" }
      ]);

      const direct = makeStep(3, {
        input_bindings: { source_refs: [{ step_ref: name, output: "text" }] }
      });
      expect(
        diagram([first, makeStep(2), direct], {}, form)?.edges.filter(
          (edge) => edge.target === "s3"
        )
      ).toEqual([{ source: "s1", target: "s3" }]);
    }
  });

  it("counts a document name's form fields separately from its contents", () => {
    const form = { form_schema: { fields: [{ name: "case_id" }] } };
    const file = (file_name: string) => ({ label: "Private {{flow_input.case_id}}", file_name });
    const document = (name: string) =>
      makeStep(2, {
        output_type: "pdf",
        output_mode: "render_verbatim",
        output_config: { deliverable: file(name) }
      });
    const name = "Private {{ flow_input . case_id }}";
    const word = makeStep(2, {
      output_type: "docx",
      output_mode: "template_fill",
      output_config: {
        template_asset_id: "template",
        bindings: { title: "{{step_1.output.text}}" },
        deliverable: file(name)
      }
    });
    for (const step of [document(name), word]) {
      const graph = diagram([makeStep(1), step], {}, form);
      expect(graph?.edges.filter((edge) => edge.target === "s2")).toEqual([
        { source: "s1", target: "s2" },
        { source: "material", target: "s2" }
      ]);
      expect(JSON.stringify(graph)).not.toMatch(/case_id|private/i);
    }
    expect(
      diagram([makeStep(1), document("Report")], {}, form)?.edges.filter(
        (edge) => edge.target === "s2"
      )
    ).toEqual([{ source: "s1", target: "s2" }]);
    for (const invalid of [
      "{{step_1}}",
      "{{flow_input.unknown}}",
      "{{flow_input.case_id.more}}",
      "{{flow_input.case_id"
    ]) {
      expect(diagram([makeStep(1), document(invalid)], {}, form), invalid).toBeNull();
    }
  });

  it("shows one source for speaker settings supplied by the form and keeps field names private", () => {
    const form = {
      form_schema: { fields: [{ name: "attendees" }, { name: "total", type: "number" }] }
    };
    const transcript = makeStep(1, { input_type: "audio", output_mode: "transcribe_only" });
    const mapping = (fields: Record<string, string>) =>
      makeStep(2, {
        output_type: "json",
        output_mode: "speaker_mapping",
        output_config: { speaker_mapping: { infer_names: true, ...fields } }
      });
    const names = { participants_field: "attendees" };
    const count = { speaker_count_field: "total" };
    for (const config of [names, count, { ...names, ...count }]) {
      const graph = diagram([transcript, mapping(config)], {}, form);
      expect(graph?.edges.filter((edge) => edge.target === "s2")).toEqual([
        { source: "s1", target: "s2" },
        { source: "material", target: "s2" }
      ]);
      expect(graph?.nodes.find((node) => node.id === "material")?.lines).toEqual([
        "Det som skickas in"
      ]);
      expect(JSON.stringify(graph)).not.toMatch(/attendees|total/);
    }
    expect(
      diagram([transcript, mapping({})], {}, form)?.edges.filter((edge) => edge.target === "s2")
    ).toEqual([{ source: "s1", target: "s2" }]);
    expect(diagram([transcript, mapping(names)])).toBeNull();
  });

  it("keeps the run input and previous result ahead of step names", () => {
    for (const name of ["flow", "flow_input"]) {
      const steps = [makeStep(1, { user_description: name }), makeStep(2), makeStep(3)];
      const graph = diagram(steps, { 3: "{{" + name + "}}" });
      expect(graph?.edges.filter((edge) => edge.target === "s3")).toEqual([
        { source: "s2", target: "s3" },
        { source: "material", target: "s3" }
      ]);
    }
    const steps = [makeStep(1), makeStep(2, { user_description: "föregående_steg" })];
    expect(diagram(steps, { 2: "{{föregående_steg}}" })?.edges).toContainEqual({
      source: "s1",
      target: "s2"
    });
  });

  it("allows the section number only in a per-section prompt, never in bindings", () => {
    const first = makeStep(1);
    const prompts = { 2: "{{section_index}}" };
    expect(diagram([first, makeStep(2)], prompts)).toBeNull();
    const second = makeStep(2, {
      input_config: { text_processing: { mode: "process_each_section" } },
      input_bindings: { question: "{{section_index}}" }
    });
    expect(diagram([first, second], prompts)).toBeNull();
  });

  it("reads the system date even when a step is named datum, preserving explicit step reads", () => {
    const steps = [makeStep(1, { user_description: "datum" }), makeStep(2), makeStep(3)];
    const incoming = (prompt: string) =>
      diagram(steps, { 3: prompt })?.edges.filter((edge) => edge.target === "s3");
    expect(incoming("{{datum}}")).toEqual([{ source: "s2", target: "s3" }]);
    expect(incoming("{{step_1.output.text}}")).toEqual([
      { source: "s1", target: "s3" },
      { source: "s2", target: "s3" }
    ]);
  });

  it("only attributes declared prompt fields to the submitted material", () => {
    const steps = [makeStep(1), makeStep(2)];
    const prompts = { 2: "{{datum}} {{ärende}}" };
    expect(diagram(steps, prompts)).toBeNull();
    const metadata = { form_schema: { fields: [{ name: "ärende", label: "Ärende" }] } };
    expect(diagram(steps, prompts, metadata)?.edges).toContainEqual({
      source: "material",
      target: "s2"
    });
  });

  it("distinguishes repeated external sources by the receiving step in both languages", () => {
    const steps = [
      toolStep("private query", 1),
      toolStep("private query"),
      ...Array.from({ length: 6 }, (_, index) => makeStep(index + 3)),
      ...[9, 10].map((order) =>
        makeStep(order, {
          input_source: "http_get",
          input_config: { url: "https://private.example/" }
        })
      )
    ];
    const prompts = new Map(steps.map((step) => [step.assistant_id, ""]));
    const labels = (t: typeof sv) => {
      const graph = flowDiagram(steps, prompts, t, 7);
      expect(JSON.stringify(graph)).not.toMatch(/private|https|Steg nummer/i);
      return graph?.nodes.filter((node) => node.kind === "source").map((node) => node.lines);
    };
    expect(labels(sv)).toEqual([
      ["MCP-verktyg · Steg 1"],
      ["MCP-verktyg · Steg 2"],
      ["HTTP GET · Steg 9"],
      ["HTTP GET · Steg 10"]
    ]);
    expect(labels(en)).toEqual([
      ["MCP tool · Step 1"],
      ["MCP tool · Step 2"],
      ["HTTP GET · Step 9"],
      ["HTTP GET · Step 10"]
    ]);
  });

  it("follows HTTP and tool references without exposing names, ids, prompts, settings or addresses", () => {
    const secret = 'Private"]\nclick s1 "https://private.example';
    const graph = diagram(
      [
        makeStep(1, { id: secret, user_description: secret, assistant_id: secret }),
        toolStep("{{step_1.output.text}}"),
        makeStep(3, {
          input_source: "http_get",
          input_config: {
            url: "https://private.example/{{step_1.output.text}}",
            custom_headers: [{ name: "X-Private", value: "{{step_2.output.text}}" }]
          }
        })
      ],
      { 1: secret }
    );
    expect(graph?.edges).toEqual([
      { source: "material", target: "s1" },
      { source: "s1", target: "s2" },
      { source: "tool2", target: "s2" },
      { source: "s1", target: "s3" },
      { source: "s2", target: "s3" },
      { source: "http3", target: "s3" },
      { source: "s3", target: "delivery" }
    ]);
    expect(JSON.stringify(graph)).not.toMatch(/private|click|https|step_1/i);
    expect(diagram([makeStep(1, { output_type: secret as FlowStep["output_type"] })])).toBeNull();
  });

  it("treats an unclosed tool argument as plain text but rejects composed bindings", () => {
    const withQuery = (query: string) => diagram([makeStep(1), toolStep(query)]);
    expect(withQuery("Find the delimiter {{")).toEqual(
      completeDiagram([makeStep(1), toolStep("plain text")])
    );
    expect(withQuery("prefix {{step_1.output.text}}")).toBeNull();
    expect(withQuery("{{step_1.output.text}}{{step_1.output.text}}")).toBeNull();
  });

  it("withholds the graph when a tool or HTTP template refers to an unavailable step", () => {
    const missing = "{{step_3.output.text}}";
    expect(diagram([makeStep(1), toolStep(missing)])).toBeNull();
    const url = "https://private.example/";
    expect(
      diagram([makeStep(1, { input_source: "http_get", input_config: { url: url + missing } })])
    ).toBeNull();
    expect(
      diagram([
        makeStep(1),
        makeStep(2, {
          output_mode: "http_post",
          output_config: { url, body: { mode: "text_template", template: missing } }
        })
      ])
    ).toBeNull();
  });

  it("ignores secret headers and the webhook's reference to its own completed answer", () => {
    const graph = diagram([
      makeStep(1),
      makeStep(2, {
        input_source: "flow_input",
        output_mode: "http_post",
        output_config: {
          url: "https://private.example/",
          body: { mode: "text_template", template: "{{step_2.output.text}}" },
          custom_headers: [{ name: "X-Private", secret: true, value: "{{step_1.output.text}}" }]
        }
      })
    ]);
    expect(graph?.edges).toEqual([
      { source: "material", target: "s1" },
      { source: "material", target: "s2" }
    ]);
    expect(graph?.nodes.find((node) => node.id === "s2")?.details).toEqual({
      input: "Text",
      output: "Text",
      operation: "Skicka via HTTP",
      external: "HTTP POST"
    });
  });

  it("does not infer an HTTP body format from the step result", () => {
    const graph = diagram([
      makeStep(1, {
        output_mode: "http_post",
        output_config: { url: "https://private.example/", body: { mode: "auto" } }
      })
    ]);
    expect(graph?.nodes.find((node) => node.id === "s1")?.details).toEqual({
      input: "Text",
      operation: "Skicka via HTTP",
      external: "HTTP POST"
    });
  });

  it("leaves incomplete and unsupported configurations to the step list", () => {
    expect(diagram([])).toBeNull();
    expect(diagram([makeStep(1, { input_source: "http_post" as never })])).toBeNull();
    expect(flowDiagram([makeStep(1)], new Map(), sv, 7)).toBeNull();
    const prompts = new Map([["assistant-1", ""]]);
    for (const rev of [-1, 1.5, Number.MAX_SAFE_INTEGER + 1]) {
      expect(flowDiagram([makeStep(1)], prompts, sv, rev)).toBeNull();
    }
    expect(diagram([makeStep(1), makeStep(3)])).toBeNull();
    expect(diagram([makeStep(1, { input_bindings: { unknown: true } })])).toBeNull();
    expect(diagram([makeStep(1)], { 1: "{{step_1.output.text}}" })).toBeNull();
    expect(diagram([makeStep(1), makeStep(2)], { 2: "{{step_1_deleted}}" })).toBeNull();
  });

  it("limits step count, distinct sources and dense connections independently", () => {
    const chain = Array.from({ length: 50 }, (_, i) => makeStep(i + 1));
    expect(diagram(chain)?.nodes).toHaveLength(52);
    expect(diagram([...chain, makeStep(51)])).toBeNull();

    // 50 steps, one shared input, 28 separate HTTP sources and one delivery.
    const external = (count: number) =>
      chain.map((step, index) =>
        index < count
          ? makeStep(step.step_order, {
              input_source: "http_get",
              input_config: { url: "https://private.example/" }
            })
          : index === count
            ? makeStep(step.step_order, { input_source: "flow_input" })
            : step
      );
    expect(diagram(external(28))?.nodes).toHaveLength(80);
    expect(fits(external(28))).toBe(true);
    expect(fits(external(29))).toBe(false);

    // 1 input + 1..12 earlier reads + 10 ordinary reads + 1 delivery.
    const dense = chain
      .slice(0, 23)
      .map((step, i) => (i < 13 ? makeStep(i + 1, { input_source: "all_previous_steps" }) : step));
    expect(diagram(dense)?.edges).toHaveLength(90);
    expect(fits(dense)).toBe(true);
    expect(fits([...dense, makeStep(24)])).toBe(false);
  });

  it("keeps all reads of 30 dense steps available for a partial view", () => {
    const graph = completeDiagram(
      Array.from({ length: 30 }, (_, i) => makeStep(i + 1, { input_source: "all_previous_steps" }))
    );
    expect(graph.nodes).toHaveLength(32);
    expect(graph.edges).toHaveLength(437);
    expect(graph.edges.filter((edge) => edge.target === "s30")).toHaveLength(29);
    expect(diagramFits(graph)).toBe(false);
  });

  it("allows 400 total hops but defers longer routes even with few edges", () => {
    // 1 + ... + 27 = 378 from material, 21 adjacent reads and one delivery.
    const steps = Array.from({ length: 48 }, (_, i) =>
      i < 27 ? makeStep(i + 1, { input_source: "flow_input" }) : makeStep(i + 1)
    );
    expect(fits(steps)).toBe(true);
    expect(fits([...steps, makeStep(49)])).toBe(false);
  });
});
