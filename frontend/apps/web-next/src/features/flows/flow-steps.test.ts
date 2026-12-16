import { describe, expect, it } from "vitest";
import { makeFlow, makeStep } from "./flow-fixtures";
import {
  orderWithMove,
  orderWithNewStep,
  orderWithout,
  readTarget,
  stepReaders,
  stepReadersByNameOrPlace,
  stepReads,
  stepsInOrder,
  templateParts,
  unclosedReference
} from "./flow-steps";

const ids = (slots: { step_id?: string | null }[] | null) => slots?.map((slot) => slot.step_id);

describe("stepReads", () => {
  const steps = [
    makeStep(1, { user_description: "Sammanfatta" }),
    makeStep(2, { user_description: "Granska" }),
    makeStep(3)
  ];

  it("follows the input source when the step has no bindings", () => {
    expect(stepReads(steps[0]!, steps)).toEqual([{ kind: "flow_input" }]);
    expect(stepReads(steps[1]!, steps)).toEqual([{ kind: "step", order: 1, step: steps[0] }]);
    expect(
      stepReads({ ...steps[2]!, input_source: "all_previous_steps" }, steps).map(
        (read) => read.kind === "step" && read.order
      )
    ).toEqual([1, 2]);
    expect(stepReads({ ...steps[2]!, input_source: "http_get" }, steps)).toEqual([
      { kind: "http" }
    ]);
  });

  it("does not attribute the system date to a step named datum on a step card", () => {
    const dated = [makeStep(1, { user_description: "datum" }), steps[1]!, steps[2]!];
    const prompts = new Map([[dated[2]!.assistant_id, "{{datum}}"]]);
    expect(stepReads(dated[2]!, dated, prompts)).toEqual([
      { kind: "step", order: 2, step: dated[1] }
    ]);
  });

  it("counts a run input once alongside all previous results, also with a prompt reference", () => {
    const reader = makeStep(3, {
      input_source: "all_previous_steps",
      input_config: { runtime_input: true }
    });
    const expected = [
      { kind: "step", order: 1, step: steps[0] },
      { kind: "step", order: 2, step: steps[1] },
      { kind: "flow_input" }
    ];
    expect(stepReads(reader, steps)).toEqual(expected);
    const prompts = new Map([[reader.assistant_id, "{{flow_input.diarienummer}}"]]);
    expect(stepReads(reader, steps, prompts)).toEqual(expected);
  });

  it("reads what the bindings name instead, by alias, by name and as the previous step", () => {
    const reader = makeStep(3, {
      input_bindings: {
        question: "Jämför {{step_1.output.text}} med {{Granska}} och {{flow_input.diarienummer}}",
        source_refs: [{ step_ref: "step_2", output: "text" }]
      }
    });
    expect(stepReads(reader, [...steps.slice(0, 2), reader])).toEqual([
      { kind: "step", order: 1, step: steps[0] },
      { kind: "step", order: 2, step: steps[1] },
      { kind: "flow_input" }
    ]);
    const previous = makeStep(2, { input_bindings: { question: "{{föregående_steg}}" } });
    expect(stepReads(previous, steps)).toEqual([{ kind: "step", order: 1, step: steps[0] }]);
  });

  it("never reads itself or a later step, and shows a read of a removed step as missing", () => {
    const reader = makeStep(2, {
      input_bindings: { question: "{{step_2}} {{step_3}} {{step_1_deleted}}" }
    });
    expect(stepReads(reader, steps)).toEqual([{ kind: "step", order: 1, step: null }]);
  });

  it("keeps the first match and leaves gaps and deleted references missing in unsorted steps", () => {
    const first = makeStep(1);
    const third = makeStep(3, { user_description: "Granska" });
    const duplicate = makeStep(3, { user_description: "Sammanfatta" });
    const reader = makeStep(5, {
      input_bindings: { question: "{{step_3}} {{step_2}} {{step_1}} {{step_4_deleted}}" }
    });
    expect(stepReads(reader, [third, first, duplicate, makeStep(4), reader])).toEqual([
      { kind: "step", order: 1, step: first },
      { kind: "step", order: 2, step: null },
      { kind: "step", order: 3, step: third },
      { kind: "step", order: 4, step: null }
    ]);
  });

  it("reads a tool step's whole-reference arguments next to the tool", () => {
    const tool = makeStep(2, {
      input_source: "tool",
      input_config: { tool: { arguments: { query: "{{step_1.output.text}}", limit: 3 } } }
    });
    expect(stepReads(tool, steps)).toEqual([
      { kind: "step", order: 1, step: steps[0] },
      { kind: "tool" }
    ]);
  });
});

describe("stepReaders", () => {
  it("lists the later steps that name a step, not those that read the step before them", () => {
    const steps = [
      makeStep(1),
      makeStep(2),
      makeStep(3, { input_bindings: { question: "{{step_1}}" } })
    ];
    expect(stepReaders(steps[0]!, steps).map((step) => step.step_order)).toEqual([3]);
    expect(stepReaders(steps[1]!, steps)).toEqual([]);
  });

  it("counts a Word step whose field reads the step, and nothing else of it", () => {
    const steps = [
      makeStep(1),
      makeStep(2),
      makeStep(3, {
        output_mode: "template_fill",
        output_type: "docx",
        output_config: {
          placeholders: ["sammanfattning"],
          bindings: { sammanfattning: "{{step_1.output.text}}" }
        }
      })
    ];
    expect(stepReaders(steps[0]!, steps).map((step) => step.step_order)).toEqual([3]);
    // The core fills a Word step from its fields alone: its input source and
    // bindings are never resolved, so the step before it is not read.
    expect(stepReads(steps[2]!, steps).map((read) => read.kind === "step" && read.order)).toEqual([
      1
    ]);
    expect(stepReadersByNameOrPlace(steps[1]!, steps)).toEqual([]);
    expect(stepReadersByNameOrPlace(steps[0]!, steps).map((step) => step.step_order)).toEqual([
      2, 3
    ]);
    const bound = { ...steps[2]!, input_bindings: { question: "{{step_2.output.text}}" } };
    expect(stepReadersByNameOrPlace(steps[1]!, [steps[0]!, steps[1]!, bound])).toEqual([]);
  });

  it("counts an HTTP call or webhook whose address, body or header value reads the step", () => {
    const http = (order: number, overrides: Parameters<typeof makeStep>[1]) => [
      makeStep(1),
      makeStep(2),
      makeStep(order, overrides)
    ];
    const readers = (steps: ReturnType<typeof http>) =>
      stepReaders(steps[0]!, steps).map((step) => step.step_order);

    expect(
      readers(
        http(3, {
          input_source: "http_get",
          input_config: {
            url: "https://api.example.se/{{step_1.output.text}}",
            auth: { mode: "none" }
          }
        })
      )
    ).toEqual([3]);
    expect(
      readers(
        http(3, {
          output_mode: "http_post",
          output_config: {
            url: "https://hooks.example.se",
            auth: { mode: "none" },
            body: { mode: "json_template", template: '{"svar": "{{step_1.output.text}}"}' }
          }
        })
      )
    ).toEqual([3]);
    expect(
      readers(
        http(3, {
          output_mode: "http_post",
          output_config: {
            url: "https://hooks.example.se",
            auth: { mode: "none" },
            custom_headers: [{ name: "X-Fall", value: "{{step_1.output.text}}" }]
          }
        })
      )
    ).toEqual([3]);
    // A webhook config on a step that sends none reads nothing.
    expect(
      readers(
        http(3, {
          output_config: { url: "https://hooks.example.se/{{step_1.output.text}}" }
        })
      )
    ).toEqual([]);
  });

  it("reads a webhook as the core fills it in, once its step has answered", () => {
    const post = (body: string, overrides: Parameters<typeof makeStep>[1] = {}) =>
      makeStep(2, {
        user_description: "Skicka",
        input_source: "flow_input",
        output_mode: "http_post",
        output_config: {
          url: "https://hooks.example.se",
          auth: { mode: "none" },
          body: { mode: "text_template", template: body }
        },
        ...overrides
      });
    // There the step before is the step's own answer, and so are its alias and its name.
    for (const body of ["{{föregående_steg}}", "{{step_2.output.text}}", "{{Skicka}}"]) {
      const steps = [makeStep(1), post(body)];
      expect(stepReadersByNameOrPlace(steps[0]!, steps)).toEqual([]);
      expect(stepReads(steps[1]!, steps)).toEqual([{ kind: "flow_input" }]);
    }
    // An address the step fetches is read before it answers: the step before is step 1.
    const steps = [
      makeStep(1),
      post("{{föregående_steg}}", {
        input_source: "http_get",
        input_config: { url: "https://api.example.se/{{föregående_steg}}", auth: { mode: "none" } }
      })
    ];
    expect(stepReadersByNameOrPlace(steps[0]!, steps)).toEqual([steps[1]]);
  });
  it("reads the names a call's credentials go under, and its body only as a template", () => {
    const post = (overrides: Record<string, unknown>) => [
      makeStep(1),
      makeStep(2, {
        input_source: "flow_input",
        output_mode: "http_post",
        output_config: { url: "https://hooks.example.se", auth: { mode: "none" }, ...overrides }
      })
    ];
    const readers = (steps: ReturnType<typeof post>) =>
      stepReaders(steps[0]!, steps).map((step) => step.step_order);

    expect(
      readers(post({ auth: { mode: "api_key", header_name: "X-{{step_1}}", key: "hemlig" } }))
    ).toEqual([2]);
    expect(
      readers(post({ auth: { mode: "basic_auth", username: "{{step_1}}", password: "hemlig" } }))
    ).toEqual([2]);
    // A template left from another body mode is not sent.
    expect(readers(post({ body: { mode: "auto", template: "{{step_1}}" } }))).toEqual([]);
  });
});

describe("stepReadersByNameOrPlace", () => {
  const sender = (order: number) =>
    makeStep(order, {
      output_mode: "http_post",
      output_config: {
        url: "https://mottagare.example.org/in",
        auth: { mode: "none" },
        body: { mode: "run_result" }
      }
    });
  const orders = (steps: ReturnType<typeof makeStep>[], at: number) =>
    stepReadersByNameOrPlace(steps[at]!, steps).map((step) => step.step_order);

  it("counts the step after it, every step that reads all earlier ones, and a step that names it", () => {
    const steps = [
      makeStep(1),
      makeStep(2),
      makeStep(3, { input_source: "all_previous_steps" }),
      makeStep(4, { input_bindings: { question: "{{step_1}}" } })
    ];
    expect(orders(steps, 0)).toEqual([2, 3, 4]);
    expect(orders(steps, 1)).toEqual([3]);
    expect(orders(steps, 3)).toEqual([]);
  });

  it("leaves out the step that sends the run's result, which sends what the run delivers", () => {
    const steps = [makeStep(1), sender(2)];
    expect(orders(steps, 0)).toEqual([]);
    // An ordinary request that sends its own answer reads the step before it.
    const post = makeStep(2, {
      output_mode: "http_post",
      output_config: { url: "https://hooks.example.se", auth: { mode: "none" } }
    });
    expect(orders([makeStep(1), post], 0)).toEqual([2]);
  });

  it("counts the step that sends the run's result when one of its headers names the step", () => {
    const config = sender(3).output_config as Record<string, unknown>;
    const withHeader = (value: string, secret = false) =>
      makeStep(3, {
        output_mode: "http_post",
        output_config: { ...config, custom_headers: [{ name: "X-Fall", value, secret }] }
      });
    const steps = (last: ReturnType<typeof makeStep>) => [
      makeStep(1, { user_description: "Sammanfatta" }),
      makeStep(2, { input_source: "flow_input" }),
      last
    ];
    expect(orders(steps(withHeader("{{Sammanfatta}}")), 0)).toEqual([3]);
    expect(orders(steps(withHeader("{{step_1.output.text}}")), 0)).toEqual([3]);
    // The result it sends is not a read: the step before it is not counted.
    expect(orders(steps(withHeader("{{Sammanfatta}}")), 1)).toEqual([]);
    // In its headers the previous step is its own result, as the core resolves it.
    expect(orders(steps(withHeader("{{föregående_steg}}")), 1)).toEqual([]);
    // A secret header's value is never read.
    expect(orders(steps(withHeader("{{Sammanfatta}}", true)), 0)).toEqual([]);
    // The removal check finds the same reader.
    const named = steps(withHeader("{{Sammanfatta}}"));
    expect(stepReaders(named[0]!, named).map((step) => step.step_order)).toEqual([3]);
  });

  it("does not count a header row without a name, which the core does not send", () => {
    const config = sender(2).output_config as Record<string, unknown>;
    for (const name of ["", "  "]) {
      const last = makeStep(2, {
        output_mode: "http_post",
        output_config: { ...config, custom_headers: [{ name, value: "{{Sammanfatta}}" }] }
      });
      expect(orders([makeStep(1, { user_description: "Sammanfatta" }), last], 0)).toEqual([]);
    }
  });

  it("leaves the removal check to named reads", () => {
    const steps = [makeStep(1), makeStep(2)];
    expect(orders(steps, 0)).toEqual([2]);
    expect(stepReaders(steps[0]!, steps)).toEqual([]);
  });
});

describe("step orders", () => {
  const flow = makeFlow({ steps: [makeStep(2), makeStep(1), makeStep(3)] });
  const steps = stepsInOrder(flow);

  it("sorts the steps in run order", () => {
    expect(steps.map((step) => step.step_order)).toEqual([1, 2, 3]);
  });

  it("moves a step one place, and refuses a move past either end", () => {
    expect(ids(orderWithMove(steps, "step-2", -1))).toEqual(["step-2", "step-1", "step-3"]);
    expect(ids(orderWithMove(steps, "step-2", 1))).toEqual(["step-1", "step-3", "step-2"]);
    expect(orderWithMove(steps, "step-1", -1)).toBeNull();
    expect(orderWithMove(steps, "step-3", 1)).toBeNull();
    expect(orderWithMove(steps, "unknown", 1)).toBeNull();
  });

  it("leaves a removed step out of the order", () => {
    expect(ids(orderWithout(steps, "step-2"))).toEqual(["step-1", "step-3"]);
  });

  it("places a new step at its position, clamped to the ends", () => {
    expect(orderWithNewStep(steps, 2)).toEqual([
      { step_id: "step-1" },
      { new_step: 0 },
      { step_id: "step-2" },
      { step_id: "step-3" }
    ]);
    expect(orderWithNewStep(steps, 1)[0]).toEqual({ new_step: 0 });
    expect(orderWithNewStep(steps, 9).at(-1)).toEqual({ new_step: 0 });
  });
});

describe("prompt reads", () => {
  const steps = [
    makeStep(1, { user_description: "Sammanfatta" }),
    makeStep(2, { user_description: "Granska" }),
    makeStep(3, { input_bindings: { question: "{{step_1}}" } })
  ];
  const prompts = new Map([["assistant-3", "Väg in {{Granska}} och {{step_4.output.text}}."]]);

  it("adds what the prompt reads to what the material reads", () => {
    expect(stepReads(steps[2]!, steps, prompts)).toEqual([
      { kind: "step", order: 1, step: steps[0] },
      { kind: "step", order: 2, step: steps[1] }
    ]);
    expect(stepReaders(steps[1]!, steps, prompts)).toEqual([steps[2]]);
    expect(stepReaders(steps[1]!, steps)).toEqual([]);
  });

  it("leaves out the prompt of a Word step that shares an assistant with a model step", () => {
    // Prompts are keyed by assistant: the Word step would find the model step's prompt.
    const shared = [
      makeStep(1),
      makeStep(2, { assistant_id: "assistant-shared" }),
      makeStep(3, {
        assistant_id: "assistant-shared",
        output_mode: "template_fill",
        output_type: "docx",
        output_config: {
          placeholders: ["granskning"],
          bindings: { granskning: "{{step_2.output.text}}" }
        }
      })
    ];
    const sharedPrompts = new Map([["assistant-shared", "Granska {{step_1.output.text}}."]]);
    // The core never calls a Word step's assistant: only its field is read.
    expect(stepReads(shared[2]!, shared, sharedPrompts)).toEqual([
      { kind: "step", order: 2, step: shared[1] }
    ]);
    expect(stepReaders(shared[0]!, shared, sharedPrompts)).toEqual([shared[1]]);
    // Leverans counts no prompt, so it never named the Word step.
    expect(stepReadersByNameOrPlace(shared[0]!, shared)).toEqual([shared[1]]);
  });
});

describe("the reference grammar", () => {
  const steps = [makeStep(1, { user_description: "Sammanfatta" }), makeStep(2)];

  it("splits a template into its text and references", () => {
    expect(templateParts("{{a}} och {{ b }}")).toEqual([
      { kind: "read", token: "a", raw: "{{a}}" },
      { kind: "text", text: " och " },
      { kind: "read", token: "b", raw: "{{ b }}" }
    ]);
  });

  it("tells what one reference reads from where it stands", () => {
    expect(readTarget("step_1.output.text", steps[1]!, steps)).toEqual({
      kind: "step",
      order: 1,
      via: "alias"
    });
    expect(readTarget("Sammanfatta", steps[1]!, steps)).toEqual({
      kind: "step",
      order: 1,
      via: "name"
    });
    expect(readTarget("step_2", steps[1]!, steps)).toEqual({ kind: "not_earlier", order: 2 });
    expect(readTarget("föregående_steg", steps[0]!, steps)).toEqual({ kind: "flow_input" });
  });

  it("finds a reference that is opened and never closed", () => {
    expect(unclosedReference("Läs {{transkribering} och svara")).toBe("{{transkribering}");
    expect(unclosedReference("Läs {{ klammer.")).toBe("{{ klammer.");
    expect(unclosedReference("Läs {{step_1.output.text}} och {{datum}}")).toBeNull();
    expect(unclosedReference("{{step_1.output.text}} men {{")).toBe("{{");
    expect(unclosedReference("Inga hänvisningar alls")).toBeNull();
  });

  it("leaves out the reference being typed at the caret, not one before it", () => {
    expect(unclosedReference("Läs {{dat", 9)).toBeNull();
    expect(unclosedReference("Läs {{dat", 7)).toBeNull();
    expect(unclosedReference("Läs {{dat", 4)).toBe("{{dat");
    expect(unclosedReference("Läs {{dat och", 13)).toBe("{{dat");
    expect(unclosedReference("Läs {{a} och {{b", 16)).toBe("{{a}");
    expect(unclosedReference("Läs {{a} och {{b", 8)).toBe("{{b");
    expect(unclosedReference("{{step_1.output.text}} {{d", 26)).toBeNull();
  });
});
