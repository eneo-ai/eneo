import { describe, expect, it } from "vitest";
import { makeAssistant } from "./editor/testing/fixtures";
import {
  checkDraft,
  problemAnchor,
  problemCount,
  stepWithoutInput,
  runInputReads,
  type DraftFacts
} from "./flow-draft-check";
import { makeFlow, makeStep } from "./flow-fixtures";
import type { FlowStep } from "./flows-api";

const none: DraftFacts = {
  assistants: new Map(),
  toolOptions: null,
  classification: null,
  transcription: { models: [], services: [] }
};

describe("checkDraft", () => {
  it("finds nothing in a draft the core would publish", () => {
    const flow = makeFlow();
    expect(checkDraft(flow, none)).toEqual({ flow: [], steps: [] });
  });

  it("says a draft without steps cannot be published", () => {
    expect(checkDraft(makeFlow({ steps: [] }), none).flow).toEqual([{ code: "no_steps" }]);
  });

  it("names, per step, the settings publishing needs", () => {
    const flow = makeFlow({
      steps: [
        makeStep(1, {
          input_source: "http_get",
          input_config: { url: " ", auth: { mode: "none" } }
        }),
        makeStep(2, {
          output_mode: "template_fill",
          output_type: "docx",
          output_config: {
            template_asset_id: "t-1",
            placeholders: ["namn", "datum"],
            bindings: { namn: "{{step_1.output.text}}", gammal: "x" }
          }
        }),
        makeStep(3, { user_description: " ", input_source: "tool", input_config: {} })
      ]
    });
    const check = checkDraft(flow, none);
    expect(check.steps.map(({ step, problems }) => [step.step_order, problems])).toEqual([
      [1, [{ code: "http_url_missing", anchor: "input_config.http" }]],
      [2, [{ code: "template_unbound", names: ["datum"] }, { code: "template_orphaned" }]],
      [3, [{ code: "name_missing" }, { code: "tool_missing" }]]
    ]);
    expect(problemCount(check)).toBe(5);
  });

  it("says a connection still waits for its credential", () => {
    const flow = makeFlow({
      steps: [
        makeStep(1, {
          input_source: "http_get",
          input_config: {
            url: "https://api.example.se/cases",
            auth: { mode: "api_key", header_name: "X-API-Key", key: "" }
          }
        }),
        makeStep(2, {
          output_mode: "http_post",
          output_config: {
            url: "https://hooks.example.se/in",
            auth: { mode: "bearer_token", token: { $secret: "stored" } }
          }
        })
      ]
    });
    expect(
      checkDraft(flow, none).steps.map(({ step, problems }) => [step.step_order, problems])
    ).toEqual([[1, [{ code: "http_credential_missing", anchor: "input_config.http" }]]]);
  });

  it("judges with what the core answered: models, tools and the classification", () => {
    const flow = makeFlow({
      steps: [
        makeStep(1, {
          input_source: "tool",
          input_config: { tool: { mcp_server_id: "s-1", tool_id: "search", arguments: {} } }
        }),
        makeStep(2)
      ]
    });
    const check = checkDraft(flow, {
      assistants: new Map([
        ["assistant-2", makeAssistant({ id: "assistant-2", completion_model: null })]
      ]),
      toolOptions: [
        {
          mcp_server_id: "s-1",
          mcp_server_name: "Arkiv",
          mcp_server_security_level: null,
          tool_id: "search",
          tool_name: "Sök",
          tool_description: null,
          refusal: null,
          input_schema: { properties: { query: { type: "string" } }, required: ["query"] }
        }
      ],
      classification: [
        {
          step_id: "step-2",
          step_order: 2,
          input_level: 2,
          reads: [1],
          knowledge_level: null,
          external_source_level: null,
          model_level: null,
          required_model_level: 2,
          qualifying_model_ids: [],
          effective_output_level: 2,
          output_floor: null,
          violation: {
            cause: "input",
            code: "flow_step_security_classification_mismatch",
            current_level: 1,
            message: "Below.",
            required_level: 2,
            source_step_orders: [1]
          }
        }
      ] as never,
      transcription: { models: [], services: [] }
    });
    expect(check.steps.map(({ problems }) => problems.map((problem) => problem.code))).toEqual([
      ["tool_arguments_missing"],
      ["model_missing", "classification"]
    ]);
  });

  it("blocks an AI step without an instruction, as the editor warns, but not a speaker step", () => {
    const flow = makeFlow({
      steps: [makeStep(1), makeStep(2, { output_mode: "speaker_mapping", output_type: "json" })]
    });
    const blank = (id: string) =>
      makeAssistant({ id, prompt: { text: "  ", description: null } } as never);
    const check = checkDraft(flow, {
      ...none,
      assistants: new Map([
        ["assistant-1", blank("assistant-1")],
        ["assistant-2", blank("assistant-2")]
      ])
    });
    const first = check.steps.find(({ step }) => step.step_order === 1)?.problems ?? [];
    expect(first).toEqual([{ code: "prompt_missing" }]);
    expect(problemAnchor(first[0]!)).toBe("prompt");
    expect(
      check.steps
        .find(({ step }) => step.step_order === 2)
        ?.problems.some((problem) => problem.code === "prompt_missing") ?? false
    ).toBe(false);
  });

  it("asks no instruction or model of a step that sends the run's result", () => {
    const outbound = (mode: string) =>
      makeStep(2, {
        output_mode: "http_post",
        output_config: {
          url: "https://receiver.example.org/eneo",
          auth: { mode: "none" },
          body: { mode }
        }
      });
    const blank = makeAssistant({
      id: "assistant-2",
      prompt: { text: "", description: null },
      completion_model: null
    } as never);
    const problemsOf = (mode: string) =>
      checkDraft(makeFlow({ steps: [makeStep(1), outbound(mode)] }), {
        ...none,
        assistants: new Map([["assistant-2", blank]])
      })
        .steps.find(({ step }) => step.step_order === 2)
        ?.problems.map((problem) => problem.code) ?? [];
    expect(problemsOf("auto")).toEqual(["prompt_missing", "model_missing"]);
    expect(problemsOf("run_result")).toEqual([]);
  });

  it("says nothing is chosen to send when the step that sends has nothing before it", () => {
    const sender = (order: number) =>
      makeStep(order, {
        user_description: "Skicka",
        output_mode: "http_post",
        output_config: {
          url: "https://receiver.example.org/eneo",
          auth: { mode: "none" },
          body: { mode: "run_result" }
        }
      });
    const json = makeStep(2, { output_type: "json" });
    const sendsNothing = makeFlow({ steps: [makeStep(1), json, sender(3)] });
    const check = checkDraft(sendsNothing, none);
    expect(check.steps).toEqual([
      { step: sendsNothing.steps[2], problems: [{ code: "run_result_no_deliverables" }] }
    ]);
    expect(problemAnchor({ code: "run_result_no_deliverables" })).toBeNull();

    // A text kept before the JSON, or text right before the send, is something to send.
    const kept = makeStep(1, { output_config: { deliverable: { label: "Svar" } } });
    expect(checkDraft(makeFlow({ steps: [kept, json, sender(3)] }), none).steps).toEqual([]);
    expect(checkDraft(makeFlow({ steps: [makeStep(1), sender(2)] }), none).steps).toEqual([]);
  });

  it("does not judge underlag the step that sends the run's result never reads", () => {
    const sender = makeStep(2, {
      output_mode: "http_post",
      input_bindings: { question: "{{step_99.output.text}}" },
      output_config: {
        url: "https://receiver.example.org/eneo",
        auth: { mode: "none" },
        body: { mode: "run_result" },
        custom_headers: [{ name: "X-Case", value: "{{flow_input.okand}}", secret: false }]
      }
    });
    const problems =
      checkDraft(makeFlow({ steps: [makeStep(1), sender] }), none).steps[0]?.problems ?? [];
    expect(problems.map((problem) => problem.code === "reference" && problem.anchor)).toEqual([
      "output_config.http.more"
    ]);
  });

  it("counts a Word field filled from a source the flow no longer has as unfilled", () => {
    const template = (bindings: Record<string, string>) =>
      makeFlow({
        metadata_json: {
          form_schema: { fields: [{ name: "namn", label: "Namn", type: "text" }] }
        },
        steps: [
          makeStep(1, {
            output_mode: "template_fill",
            output_type: "docx",
            output_config: { template_asset_id: "t-1", placeholders: ["namn", "datum"], bindings }
          })
        ]
      });
    const codes = (bindings: Record<string, string>) =>
      checkDraft(template(bindings), none).steps.flatMap(({ problems }) =>
        problems.map((problem) => problem.code)
      );
    expect(codes({ namn: "{{flow_input.namn}}", datum: "{{datum}}" })).toEqual([]);
    expect(codes({ namn: "{{flow_input.arende}}", datum: "" })).toEqual(["template_unbound"]);
  });

  it("reads a Word field's binding as the run does, not as the picker writes it", () => {
    const codes = (binding: string) =>
      checkDraft(
        makeFlow({
          metadata_json: {
            form_schema: {
              fields: [
                { name: "namn", label: "Namn", type: "text" },
                { name: "deltagare", label: "Deltagare", type: "list" },
                { name: "val", label: "Val", type: "multiselect" }
              ]
            }
          },
          steps: [
            makeStep(1, { user_description: "Beslut" }),
            makeStep(2, {
              output_mode: "template_fill",
              output_type: "docx",
              output_config: {
                template_asset_id: "t-1",
                placeholders: ["innehall"],
                bindings: { innehall: binding }
              }
            })
          ]
        }),
        none
      )
        .steps.find(({ step }) => step.step_order === 2)
        ?.problems.map((problem) => problem.code) ?? [];
    // Spaces inside the braces, the previous step's alias and the run's text input all read a value.
    for (const binding of [
      "{{ datum }}",
      " {{ step_1.output.text }} ",
      "{{föregående_steg}}",
      "{{flow_input.text}}",
      "{{flow_input.namn}}"
    ]) {
      expect(codes(binding), binding).toEqual([]);
    }
    // A step that is gone, or that is not earlier, fills nothing.
    expect(codes("{{step_9.output.text}}")).toEqual(["template_unbound"]);
    expect(codes("{{ step_2.output.text }}")).toEqual(["template_unbound"]);
    // A list or several choices hold more than one value; a Word field takes one.
    expect(codes("{{flow_input.deltagare}}")).toEqual(["template_unbound"]);
    expect(codes("{{ flow_input.val }}")).toEqual(["template_unbound"]);
  });

  it("opens each problem at the field that fixes it", () => {
    expect(problemAnchor({ code: "template_missing" })).toBe("output_config.template");
    // At the Word field that needs a value, not at the template picker.
    expect(problemAnchor({ code: "template_unbound", names: ["Deltagare"] })).toBe(
      "output_config.template.fields"
    );
    expect(problemAnchor({ code: "template_structured" })).toBe("output_config.template.fields");
    expect(problemAnchor({ code: "model_missing" })).toBe("completion_model");
    expect(problemAnchor({ code: "tool_missing" })).toBe("input_config.tool");
    expect(problemAnchor({ code: "name_missing" })).toBe("user_description");
    expect(problemAnchor({ code: "http_url_missing", anchor: "output_config.http" })).toBe(
      "output_config.http"
    );
  });

  it("checks source refs separately from the question even when both use the same token", () => {
    const problems = (stepRef: string, question = "") => {
      const step = makeStep(2, {
        output_mode: "compose_text",
        input_bindings: { question, source_refs: [{ step_ref: stepRef, output: "text" }] }
      });
      return checkDraft(makeFlow({ steps: [makeStep(1), step] }), none).steps;
    };
    expect(problems("step_01")).toEqual([]);
    expect(problems("step_٠١")).toEqual([]);
    expect(problems("step_01", "{{step_01}}")).toMatchObject([
      { problems: [{ code: "reference", reads: [{ token: "step_01" }] }] }
    ]);
    expect(problems("flow_input", "{{flow_input}}")).toMatchObject([
      { problems: [{ code: "reference", reads: [{ token: "flow_input" }] }] }
    ]);
  });

  it("finds a read of a removed step in the underlag, the tool arguments and the prompt", () => {
    const flow = makeFlow({
      steps: [
        makeStep(1, {
          input_bindings: { source_refs: [{ step_ref: "step_3_deleted", output: "text" }] }
        }),
        makeStep(2, {
          input_source: "tool",
          input_config: {
            tool: { mcp_server_id: "s-1", tool_id: "t", arguments: { q: "{{ step_3_deleted }}" } }
          }
        }),
        makeStep(3)
      ]
    });
    const check = checkDraft(flow, {
      ...none,
      assistants: new Map([
        [
          "assistant-3",
          makeAssistant({
            id: "assistant-3",
            prompt: { text: "Läs {{step_4_deleted.output.text}}", description: null }
          } as never)
        ]
      ])
    });
    expect(
      check.steps.map(({ step, problems }) => [
        step.step_order,
        problems.flatMap((problem) =>
          problem.code === "reference"
            ? [[problemAnchor(problem), problem.reads.map((read) => read.token)]]
            : []
        )
      ])
    ).toEqual([
      [1, [["input_bindings", ["step_3_deleted"]]]],
      [2, [["input_config.tool", ["step_3_deleted"]]]],
      [3, [["prompt", ["step_4_deleted.output.text"]]]]
    ]);
  });

  it("names every reference of an instruction that reads nothing, as publish refuses them", () => {
    const flow = makeFlow({
      steps: [makeStep(1), makeStep(2), makeStep(3), makeStep(4)]
    });
    const prompt = (text: string, order = 2, overrides = {}) =>
      checkDraft(
        makeFlow({
          steps: flow.steps.map((step) =>
            step.step_order === order ? { ...step, ...overrides } : step
          )
        }),
        {
          ...none,
          assistants: new Map([
            [
              `assistant-${order}`,
              makeAssistant({
                id: `assistant-${order}`,
                prompt: { text, description: null }
              } as never)
            ]
          ])
        }
      ).steps.flatMap(({ problems }) => problems);

    const text = [
      "Skriv {{datun}} och {{steg_9.output.text}}.",
      "Läs {{step_4.output.text}}, {{ step_9.output.text }} och {{step_1_deleted.output.text}}.",
      "Det här läses: {{datum}}, {{step_1.output.text}}, {{datun}} igen och en lös {{ klammer."
    ].join("\n");
    expect(prompt(text)).toEqual([
      {
        code: "reference",
        anchor: "prompt",
        reads: [
          { token: "datun", meaning: { kind: "other", token: "datun" } },
          { token: "steg_9.output.text", meaning: { kind: "other", token: "steg_9.output.text" } },
          { token: "step_4.output.text", meaning: { kind: "later", order: 4 } },
          { token: "step_9.output.text", meaning: { kind: "no_step", order: 9 } },
          { token: "step_1_deleted.output.text", meaning: { kind: "removed" } }
        ]
      }
    ]);
    // A step that runs no model has no instruction publish reads.
    expect(prompt(text, 2, { output_mode: "template_fill", output_type: "docx" })).toEqual(
      expect.not.arrayContaining([expect.objectContaining({ code: "reference" })])
    );
  });

  it("leaves the reads publish resolves though the editor has no name for them", () => {
    const flow = makeFlow({
      steps: [makeStep(1), makeStep(2)],
      metadata_json: {
        form_schema: { fields: [{ name: "arende", label: "Ärende", type: "text" }] }
      }
    });
    const problems = checkDraft(flow, {
      ...none,
      assistants: new Map([
        [
          "assistant-2",
          makeAssistant({
            id: "assistant-2",
            prompt: {
              text: "{{arende}} {{flow.input.arende}} {{step_1.status}} {{step_1.error_message}} {{indata_json}} {{datun}}",
              description: null
            }
          } as never)
        ]
      ])
    }).steps.flatMap(({ problems }) => problems);
    expect(problems).toEqual([
      {
        code: "reference",
        anchor: "prompt",
        reads: [{ token: "datun", meaning: { kind: "other", token: "datun" } }]
      }
    ]);
  });

  it("flags a document text reference if the author removes the upload or switches to AI", () => {
    const references = (step: Partial<FlowStep>) => {
      const flow = makeFlow({
        steps: [
          makeStep(1, {
            output_mode: "compose_text",
            input_bindings: { question: "{{ step_input.document_text }}" },
            input_config: { runtime_input: { enabled: true, input_format: "document" } },
            ...step
          })
        ]
      });
      return checkDraft(flow, none).steps.flatMap(({ problems }) =>
        problems.filter((problem) => problem.code === "reference")
      );
    };
    expect(references({})).toEqual([]);
    for (const step of [{ input_config: null }, { output_mode: "pass_through" as const }]) {
      expect(references(step)).toMatchObject([
        { anchor: "input_bindings", reads: [{ meaning: { kind: "document_text_unavailable" } }] }
      ]);
    }
  });

  it("checks the texts of an HTTP call, a webhook reading its own step's answer", () => {
    const problems = (step: Partial<FlowStep>) =>
      checkDraft(makeFlow({ steps: [makeStep(1), makeStep(2, step)] }), none)
        .steps.flatMap(({ problems }) => problems)
        .filter((problem) => problem.code === "reference");

    expect(
      problems({
        output_mode: "http_post",
        output_config: {
          url: "https://hooks.example.se/{{flow_input.arende}}",
          auth: { mode: "basic_auth", username: "{{step_2.output.text}}", password: "x" },
          custom_headers: [
            { name: "X-Fall", value: "{{okand}}" },
            { name: "X-Hemlig", value: "{{hemlig}}", secret: true }
          ],
          body: {
            mode: "json_template",
            template: '{"svar": "{{step_2.output.text}}", "x": "{{datun}}"}'
          }
        }
      }).map((problem) =>
        problem.code === "reference"
          ? [problem.anchor, problem.reads.map((read) => read.token)]
          : null
      )
    ).toEqual([
      ["output_config.http", ["flow_input.arende"]],
      ["output_config.http.more", ["okand"]],
      ["output_config.http.body", ["datun"]]
    ]);
    // An HTTP source is read before the step answers: its own answer is not there yet.
    expect(
      problems({
        input_source: "http_get",
        input_config: {
          url: "https://api.example.se/{{step_2.output.text}}",
          auth: { mode: "none" }
        }
      }).map((problem) => problem.code === "reference" && problem.anchor)
    ).toEqual(["input_config.http"]);
  });

  it("refuses a fixed tool value its input schema refuses, and leaves a reference to the run", () => {
    const codes = (args: Record<string, unknown>) =>
      checkDraft(
        makeFlow({
          steps: [
            makeStep(1, {
              input_source: "tool",
              input_config: { tool: { mcp_server_id: "s-1", tool_id: "search", arguments: args } }
            })
          ]
        }),
        {
          ...none,
          toolOptions: [
            {
              mcp_server_id: "s-1",
              mcp_server_name: "Arkiv",
              mcp_server_security_level: null,
              tool_id: "search",
              tool_name: "Sök",
              tool_description: null,
              refusal: null,
              input_schema: {
                properties: {
                  query: { type: "string" },
                  tags: { type: "array" },
                  order: { enum: ["asc", "desc"] },
                  limit: { type: "integer", minimum: 1, maximum: 50 },
                  extra: {}
                },
                required: ["query"]
              }
            }
          ]
        }
      ).steps.flatMap(({ problems }) =>
        problems.flatMap((problem) =>
          problem.code === "tool_arguments_invalid" ? [problem.names] : []
        )
      );

    expect(codes({ query: "beslut", tags: ["a"], order: "asc", limit: 10, extra: 5 })).toEqual([]);
    expect(codes({ query: 5, tags: "a", order: "upp", limit: 51 })).toEqual([
      ["query", "tags", "order", "limit"]
    ]);
    expect(codes({ query: "x", limit: 0 })).toEqual([["limit"]]);
    expect(codes({ query: "x", limit: 2.5 })).toEqual([["limit"]]);
    // A reference is read when the step runs, and judged then.
    expect(
      codes({ query: "x", tags: "{{flow_input.taggar}}", limit: "{{ step_1.output.text }}" })
    ).toEqual([]);
    expect(problemAnchor({ code: "tool_arguments_invalid", names: ["limit"] })).toBe(
      "input_config.tool"
    );
  });

  it("refuses a form field whose value the tool argument cannot take", () => {
    const invalid = (args: Record<string, unknown>) =>
      checkDraft(
        makeFlow({
          metadata_json: {
            form_schema: {
              fields: [
                { name: "deltagare", label: "Deltagare", type: "list" },
                { name: "antal", label: "Antal", type: "number" }
              ]
            }
          },
          steps: [
            makeStep(1, {
              input_source: "tool",
              input_config: { tool: { mcp_server_id: "s-1", tool_id: "sum", arguments: args } }
            })
          ]
        }),
        {
          ...none,
          toolOptions: [
            {
              mcp_server_id: "s-1",
              mcp_server_name: "Räknare",
              mcp_server_security_level: null,
              tool_id: "sum",
              tool_name: "Summera",
              tool_description: null,
              refusal: null,
              input_schema: {
                properties: {
                  values: { type: "array", items: { type: "number" } },
                  count: { type: "integer" }
                }
              }
            }
          ]
        }
      ).steps.flatMap(({ problems }) =>
        problems.flatMap((problem) =>
          problem.code === "tool_arguments_invalid" ? [problem.names] : []
        )
      );

    // A list holds text: it cannot be a list of numbers.
    expect(invalid({ values: "{{flow_input.deltagare}}", count: "{{flow_input.antal}}" })).toEqual([
      ["values"]
    ]);
    expect(invalid({ count: "{{ flow_input.antal }}" })).toEqual([]);
  });

  it("asks an audio flow for its transcription model and the service its speakers need", () => {
    const flow = makeFlow({
      steps: [
        makeStep(1, { input_type: "audio", output_mode: "transcribe_only" }),
        makeStep(2, {
          output_mode: "speaker_mapping",
          output_type: "json",
          output_config: {
            speaker_mapping: { infer_names: true }
          }
        })
      ],
      metadata_json: { wizard: { transcription_enabled: true } }
    });
    expect(checkDraft(flow, none).flow).toEqual([
      { code: "transcription_model_missing" },
      { code: "speaker_service_missing" }
    ]);
  });

  describe("speakers labelled by the flow's own setting, with no step that needs them", () => {
    const usable = {
      id: "svc-1",
      name: "Talare",
      available: true,
      meets_security_classification: true,
      is_default: true
    };
    const offering = (services: (typeof usable)[]) => ({
      ...none,
      transcription: { models: [], services }
    });
    const audioFlow = (wizard: Record<string, unknown>, inputType: "audio" | "text" = "audio") =>
      makeFlow({
        steps: [makeStep(1, { input_type: inputType, output_mode: "transcribe_only" })],
        metadata_json: {
          wizard: { transcription_enabled: true, transcription_model: { id: "m-1" }, ...wizard }
        }
      });
    const speakerProblems = (flow: ReturnType<typeof makeFlow>, facts: DraftFacts) =>
      checkDraft(flow, facts).flow.filter((problem) => problem.code === "speaker_service_missing");

    it("asks for a service when speakers are on, none is chosen and the space has one", () => {
      expect(speakerProblems(audioFlow({}), offering([usable]))).toEqual([
        { code: "speaker_service_missing", switchable: true }
      ]);
      expect(
        speakerProblems(audioFlow({ transcription_diarization: true }), offering([usable]))
      ).toEqual([{ code: "speaker_service_missing", switchable: true }]);
      // The core asks whenever the flow transcribes, with or without an audio step.
      expect(speakerProblems(audioFlow({}, "text"), offering([usable]))).toEqual([
        { code: "speaker_service_missing", switchable: true }
      ]);
    });

    it("asks nothing with a service chosen, speakers off, no usable service or transcription off", () => {
      const facts = offering([usable]);
      expect(
        speakerProblems(audioFlow({ transcription_speaker_service: { id: "svc-1" } }), facts)
      ).toEqual([]);
      expect(speakerProblems(audioFlow({ transcription_diarization: false }), facts)).toEqual([]);
      expect(speakerProblems(audioFlow({ transcription_speaker_service: null }), facts)).toEqual(
        []
      );
      expect(
        speakerProblems(
          audioFlow({}),
          offering([
            { ...usable, available: false },
            { ...usable, id: "svc-2", meets_security_classification: false }
          ])
        )
      ).toEqual([]);
      expect(speakerProblems(audioFlow({}), offering([]))).toEqual([]);
      // The core asks only while the flow transcribes.
      expect(speakerProblems(audioFlow({ transcription_enabled: false }), facts)).toEqual([]);
      expect(speakerProblems(audioFlow({ transcription_enabled: false }, "text"), facts)).toEqual(
        []
      );
    });

    it("keeps a step's need for speakers as the problem it was, whatever the space offers", () => {
      const flow = makeFlow({
        steps: [
          makeStep(1, { input_type: "audio", output_mode: "transcribe_only" }),
          makeStep(2, {
            output_mode: "speaker_mapping",
            output_type: "json",
            output_config: { speaker_mapping: { infer_names: true } }
          })
        ],
        metadata_json: {
          wizard: { transcription_enabled: true, transcription_model: { id: "m-1" } }
        }
      });
      expect(speakerProblems(flow, offering([usable]))).toEqual([
        { code: "speaker_service_missing" }
      ]);
    });

    it("asks a flow without audio for the service its steps need while it transcribes", () => {
      const flow = (transcribes: boolean) =>
        makeFlow({
          steps: [
            makeStep(1, { input_type: "text", output_mode: "transcribe_only" }),
            makeStep(2, {
              output_mode: "speaker_mapping",
              output_type: "json",
              output_config: { speaker_mapping: { infer_names: true } }
            })
          ],
          metadata_json: {
            wizard: { transcription_enabled: transcribes, transcription_model: { id: "m-1" } }
          }
        });
      expect(speakerProblems(flow(true), offering([]))).toEqual([
        { code: "speaker_service_missing" }
      ]);
      expect(speakerProblems(flow(false), offering([]))).toEqual([]);
    });
  });

  it("asks for another live model when the space can no longer stream through the chosen one", () => {
    const whisper = { id: "whisper", name: "kb-whisper-large", streams_live: false };
    const live = { id: "live", name: "pianissimo-sv-live", streams_live: true };
    const flow = makeFlow({
      steps: [makeStep(1, { input_type: "audio", output_mode: "transcribe_only" })],
      metadata_json: {
        wizard: {
          transcription_enabled: true,
          transcription_model: { id: "whisper" },
          transcription_speaker_service: null,
          transcription_live_model: { id: "live" }
        }
      }
    });
    const offering = (models: (typeof whisper)[]) => ({
      ...none,
      transcription: { models, services: [] }
    });

    expect(checkDraft(flow, offering([whisper, live])).flow).toEqual([]);
    expect(checkDraft(flow, offering([whisper])).flow).toEqual([
      { code: "live_model_unavailable" }
    ]);
    expect(checkDraft(flow, offering([whisper, { ...live, streams_live: false }])).flow).toEqual([
      { code: "live_model_unavailable" }
    ]);
  });
});

describe("optional uploads as the only material", () => {
  const upload = { enabled: true, required: false, input_format: "document" };
  const file = makeStep(1, { input_type: "document", input_config: { runtime_input: upload } });
  const form = { form_schema: { fields: [{ name: "note", type: "text" }] } };
  const assistants = new Map([["assistant-1", makeAssistant()]]);

  it("counts material the run can supply, including text or JSON requested by another step", () => {
    const flow = makeFlow({ steps: [file] });
    expect(runInputReads(flow, assistants).uploadOnly).toEqual([file]);
    expect(runInputReads({ ...flow, metadata_json: form }, assistants).uploadOnly).toEqual([]);
    for (const question of ["{{flow_input.text}}", "{{flow_input.json.value}}"]) {
      const later = makeStep(2, { input_bindings: { question } });
      expect(runInputReads(makeFlow({ steps: [file, later] }), assistants).uploadOnly).toEqual([]);
    }
  });

  it("checks what a custom question and the instruction actually read", () => {
    const step = makeStep(2, {
      input_config: file.input_config,
      input_bindings: { question: "Bilaga {{ datum }}: {{ step_input . text }}" }
    });
    const check = (prompt: string, patch: Partial<FlowStep> = {}) => {
      const flow = makeFlow({ steps: [makeStep(1), { ...step, ...patch }], metadata_json: form });
      const assistant = makeAssistant({ id: step.assistant_id });
      return runInputReads(
        flow,
        new Map([[assistant.id, { ...assistant, prompt: { ...assistant.prompt!, text: prompt } }]])
      ).uploadOnly;
    };
    expect(check("Sammanfatta")).toEqual([step]);
    expect(check("{{flow_input.note}}")).toEqual([]);
    expect(check("{{step_1.output.text}}")).toEqual([]);
    expect(check("{{flow_input.")).toEqual([]);
    expect(check("", { input_bindings: null })).toEqual([]);
    expect(
      check("", {
        input_bindings: {
          ...step.input_bindings,
          source_refs: [{ step_ref: "step_1", output: "text" }]
        }
      })
    ).toEqual([]);
  });

  it("leaves other execution modes and required files alone", () => {
    const steps: FlowStep[] = [
      { ...file, input_type: "text" },
      { ...file, output_mode: "compose_text" },
      ...[
        { required: true },
        { enabled: false },
        { execution_mode: "per_source" },
        { input_format: "audio" }
      ].map((patch) => ({ ...file, input_config: { runtime_input: { ...upload, ...patch } } }))
    ];
    for (const step of steps) {
      expect(runInputReads(makeFlow({ steps: [step] }), assistants).uploadOnly).toEqual([]);
    }
  });
});

describe("stepWithoutInput", () => {
  const uploads = { runtime_input: { enabled: true } };
  const first = makeStep(1, { input_source: "flow_input", input_type: "text" });
  const later = makeStep(2, { input_source: "previous_step", input_config: uploads });

  it("names the first step when only a later one takes what the person gives", () => {
    const flow = makeFlow({ steps: [first, later], metadata_json: null });
    expect(stepWithoutInput(flow)?.step_order).toBe(1);
    expect(checkDraft(flow, none).steps).toEqual([]);
  });

  it.each(["text", "json", "any"] as const)(
    "distinguishes the default %s source from explicit mixed bindings",
    (input_type) => {
      const input_bindings = { question: "{{indata_text}} {{flow_input.structured}}" };
      const source = { ...first, input_type };
      const flow = makeFlow({ steps: [source, { ...later, input_bindings }] });
      expect(runInputReads(flow, none.assistants)).toMatchObject({
        explicitInput: true,
        textDefault: source
      });
      const bound = makeFlow({ steps: [{ ...source, input_bindings }, later] });
      expect(runInputReads(bound, none.assistants).textDefault).toBeUndefined();
    }
  );

  it("is quiet when the step can get something", () => {
    const form = { form_schema: { fields: [{ name: "arende", type: "text" }] } };
    for (const flow of [
      // Without uploads anywhere the run form offers a free text.
      makeFlow({ steps: [first, makeStep(2)], metadata_json: null }),
      makeFlow({ steps: [{ ...first, input_config: uploads }, later], metadata_json: null }),
      makeFlow({ steps: [{ ...first, input_source: "http_get" }, later], metadata_json: null }),
      makeFlow({ steps: [first, later], metadata_json: form })
    ]) {
      expect(stepWithoutInput(flow)).toBeNull();
    }
  });
});
