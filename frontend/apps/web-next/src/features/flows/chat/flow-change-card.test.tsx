// @vitest-environment jsdom
import { act, cleanup, fireEvent, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { expectNoAxeViolations } from "@/test/axe";
import { renderInApp } from "@/test/render";
import type { ToolCallRecord } from "@/features/chat/side-panel/message-tool-calls";
import messages from "@/lib/i18n/messages/sv.json";
import { makeFlow, makeStep } from "../flow-fixtures";
import { FlowChangeCard, changedSteps, flowChangeCardFor } from "./flow-change-card";
import { FlowReferences } from "./reference-pill";

afterEach(cleanup);

const CHANGES = [
  {
    step_id: "step-2",
    step_order: 2,
    name: "Skriv svaret",
    fields: [
      {
        field: "assistant.prompt",
        before: "Sammanfatta brevet.",
        after: "Sammanfatta brevet i tre punkter."
      },
      { field: "output_type", before: "text", after: "json" },
      { field: "mystery", before: null, after: true }
    ]
  }
];

function call(overrides: Partial<ToolCallRecord> = {}): ToolCallRecord {
  return {
    toolCallId: "call-1",
    toolName: "update_steps",
    state: "output-available",
    input: {},
    serverName: "flows",
    title: null,
    purpose: null,
    isInternal: true,
    isBundled: false,
    appView: null,
    approved: true,
    resultStatus: "succeeded",
    generatedFileIds: [],
    structuredContent: { flow_id: "flow-1", draft_revision: 5, changes: CHANGES },
    part: {
      type: "dynamic-tool",
      toolName: "update_steps",
      toolCallId: "call-1",
      state: "output-available",
      input: {},
      output: {}
    },
    ...overrides
  };
}

describe("changedSteps", () => {
  it("reads the steps a change of the flow chat touched, and nothing from other calls", () => {
    expect(changedSteps(call())).toEqual([
      {
        stepId: "step-2",
        stepOrder: 2,
        name: "Skriv svaret",
        fields: CHANGES[0]!.fields
      }
    ]);
    expect(changedSteps(call({ toolName: "update_step" }))).toHaveLength(1);
    // A read, an external server named "flows", a change without steps, and
    // a step whose every field kept its value give no card.
    expect(changedSteps(call({ toolName: "read_flow" }))).toEqual([]);
    expect(changedSteps(call({ isInternal: false }))).toEqual([]);
    expect(changedSteps(call({ structuredContent: { flow_id: "flow-1" } }))).toEqual([]);
    expect(
      changedSteps(
        call({ structuredContent: { changes: [{ step_id: "step-2", step_order: 2, fields: [] }] } })
      )
    ).toEqual([]);
    expect(flowChangeCardFor(call({ toolName: "run_flow" }))).toBeNull();
  });
});

describe("FlowChangeCard", () => {
  it.each([
    ["add_step", null, 2, "Steg 2 lades till"],
    ["remove_step", 2, null, "Steg 2 togs bort"],
    ["move_step", 2, 1, "Steg 2 flyttades till plats 1"]
  ] as const)("shows %s without linking to reused positions", (toolName, before, after, text) => {
    const structuredContent = { draft_revision: 3, order_change: { before, after } };
    const flow = makeFlow({ draft_revision: 4, steps: [makeStep(1), makeStep(2)] });
    renderInApp(
      <FlowReferences flow={flow} onShowStep={vi.fn(() => true)}>
        {flowChangeCardFor(call({ toolName, structuredContent }))}
      </FlowReferences>
    );
    const card = within(screen.getByRole("region", { name: "Sparade ändringar" }));
    expect(card.getByText(text)).toBeTruthy();
    expect(card.getByText(messages.flows_change_card_historical)).toBeTruthy();
    expect(card.queryByRole("button")).toBeNull();
    expect(card.queryByRole("link")).toBeNull();
    expect(card.queryByText(messages.flows_change_card_automatic)).toBeNull();
  });

  it("distinguishes a removed step from the step that inherits its number", async () => {
    const structuredContent = {
      order_change: { before: 2, after: null },
      also_changed: [{ step_order: 2, fields: ["assistant.prompt"] }]
    };
    const receipt = call({ toolName: "remove_step", structuredContent });
    const { container } = renderInApp(<>{flowChangeCardFor(receipt)}</>);
    expect(screen.getByText("Steg 2 togs bort")).toBeTruthy();
    expect(
      screen.getByRole("heading", { name: "Automatiska ändringar (nya stegnummer)" })
    ).toBeTruthy();
    expect(screen.getByRole("listitem").textContent).toBe("Steg 2 · Instruktion");
    await expectNoAxeViolations(container);
  });

  it.each([
    ["move_step", { before: 2, after: 2 }],
    ["move_step", { before: 0, after: 2 }],
    ["move_step", { before: "1", after: 2 }],
    ["add_step", { before: 1, after: 2 }],
    ["remove_step", { before: 1 }],
    ["update_step", { before: 1, after: 2 }]
  ] as const)("ignores unchanged or invalid positions for %s", (toolName, order_change) => {
    expect(flowChangeCardFor(call({ toolName, structuredContent: { order_change } }))).toBeNull();
  });

  it.each(["move_step", "remove_step", "add_step", "update_flow_settings"])(
    "shows a rewritten instruction after %s even without a step preview",
    (toolName) => {
      const structuredContent = { also_changed: [{ step_order: 2, fields: ["assistant.prompt"] }] };
      renderInApp(<>{flowChangeCardFor(call({ toolName, structuredContent }))}</>);
      const card = screen.getByRole("region", { name: "Sparade ändringar" });
      expect(within(card).getByText("Steg 2 · Instruktion")).toBeTruthy();
    }
  );

  it("reports an incomplete comparison even when no field preview is available", async () => {
    const structuredContent = { changes: [], changes_complete: false };
    const { container } = renderInApp(<>{flowChangeCardFor(call({ structuredContent }))}</>);
    const card = screen.getByRole("region", { name: "Sparade ändringar" });
    expect(within(card).getByText(messages.flows_change_card_incomplete)).toBeTruthy();
    expect(within(card).queryByText(/Ändrade 0 steg/)).toBeNull();
    expect(flowChangeCardFor(call({ structuredContent, isInternal: false }))).toBeNull();
    expect(flowChangeCardFor(call({ structuredContent, resultStatus: "failed" }))).toBeNull();
    expect(flowChangeCardFor(call({ structuredContent, approved: false }))).toBeNull();
    expect(flowChangeCardFor(call({ structuredContent, toolName: "run_flow" }))).toBeNull();
    await expectNoAxeViolations(container);
  });

  it("shows secondary targets by their labels without inventing a before or after value", () => {
    const receipt = call({
      toolName: "apply_flow_suggestions",
      structuredContent: {
        also_changed: [
          { step_order: 2, fields: ["assistant.prompt", "assistant_id"] },
          { removed_step_order: 3 },
          { settings: ["name", "description"] }
        ]
      }
    });
    renderInApp(<>{flowChangeCardFor(receipt)}</>);
    const card = screen.getByRole("region", { name: "Sparade ändringar" });
    expect(within(card).getByText("Steg 2 · Instruktion, Stegets assistent")).toBeTruthy();
    expect(within(card).getByText("Steg 3 togs bort")).toBeTruthy();
    expect(within(card).getByText("Namn, Beskrivning")).toBeTruthy();
    expect(within(card).queryByText(messages.flows_change_card_empty)).toBeNull();
  });

  it("shows each changed field before and after, named as the editor names it", async () => {
    const { container } = renderInApp(<FlowChangeCard steps={changedSteps(call())} />);
    const card = screen.getByRole("region", { name: "Ändrade 1 steg" });
    expect(
      within(card).getByRole("button", { name: /Steg 2: Skriv svaret · 3 fält/ })
    ).toBeTruthy();
    // One changed step is open at once.
    expect(within(card).getByText("Instruktion")).toBeTruthy();
    expect(within(card).getByText("Sammanfatta brevet.")).toBeTruthy();
    expect(within(card).getByText("Sammanfatta brevet i tre punkter.")).toBeTruthy();
    // An enum value reads as the editor names it, under the editor's label.
    expect(within(card).getByText(messages.flow_step_output_type)).toBeTruthy();
    expect(within(card).getByText(messages.flow_output_type_text)).toBeTruthy();
    expect(within(card).getByText(messages.flow_output_type_json)).toBeTruthy();
    expect(within(card).queryByText("json")).toBeNull();
    // A field the card cannot name shows by its own name; nothing shows as "(tomt)".
    expect(within(card).getByText("mystery")).toBeTruthy();
    expect(within(card).getByText("(tomt)")).toBeTruthy();
    expect(within(card).getByText("Ja")).toBeTruthy();
    expect(within(card).queryByRole("button", { name: "Visa steget" })).toBeNull();
    expect(within(card).queryByText(messages.flows_change_card_step_unavailable)).toBeNull();
    await expectNoAxeViolations(container);
  });

  it("waits for the saved revision before describing a missing or renamed step", () => {
    const renderReceipt = (revision: number, steps: ReturnType<typeof makeStep>[]) => (
      <FlowReferences flow={makeFlow({ draft_revision: revision, steps })} onShowStep={vi.fn()}>
        {flowChangeCardFor(call())}
      </FlowReferences>
    );
    const { rerender } = renderInApp(renderReceipt(4, []));
    expect(screen.getByText(messages.flows_change_card_newer)).toBeTruthy();
    expect(screen.queryByText(messages.flows_change_card_step_unavailable)).toBeNull();
    rerender(renderReceipt(4, [makeStep(2, { user_description: "Före ändringen" })]));
    expect(screen.queryByText(/Visas nu som/)).toBeNull();
    expect(screen.queryByRole("button", { name: "Visa steget" })).toBeNull();
    rerender(renderReceipt(5, [makeStep(2, { user_description: "Skriv svaret" })]));
    expect(screen.queryByText(messages.flows_change_card_newer)).toBeNull();
    expect(screen.getByRole("button", { name: "Visa steget" })).toBeTruthy();
  });

  it("keeps the receipt but never links to a replacement with the same name and order", () => {
    const replacement = makeStep(2, { id: "replacement", user_description: "Skriv svaret" });
    const flow = makeFlow({ steps: [makeStep(1), replacement] });
    renderInApp(
      <FlowReferences flow={flow} onShowStep={vi.fn()} onConnectStep={vi.fn()}>
        <FlowChangeCard steps={changedSteps(call())} />
      </FlowReferences>
    );
    expect(screen.getByText("Sammanfatta brevet i tre punkter.")).toBeTruthy();
    expect(screen.getByText(messages.flows_change_card_step_unavailable)).toBeTruthy();
    expect(screen.queryByRole("button", { name: messages.flows_change_card_show_step })).toBeNull();
  });

  it("names the current destination when a step has moved or been renamed", () => {
    const moved = makeStep(1, { id: "step-2", user_description: "Granska svaret" });
    const onShowStep = vi.fn(() => true);
    renderInApp(
      <FlowReferences flow={makeFlow({ steps: [moved] })} onShowStep={onShowStep}>
        <FlowChangeCard steps={changedSteps(call())} />
      </FlowReferences>
    );
    expect(screen.getByRole("button", { name: /Steg 2: Skriv svaret/ })).toBeTruthy();
    const action = screen.getByRole("button", {
      name: "Visa steget",
      description: "Visas nu som Steg 1: Granska svaret."
    });
    fireEvent.click(action);
    expect(onShowStep).toHaveBeenCalledWith("step-2");
  });

  it("folds several steps and brings a step into view through the page's references", () => {
    const onShowStep = vi.fn(() => true);
    const steps = [
      ...changedSteps(call()),
      {
        stepId: "step-3",
        stepOrder: 3,
        name: null,
        fields: [{ field: "user_description", before: null, after: "Granska" }]
      }
    ];
    renderInApp(
      <FlowReferences
        flow={makeFlow({ steps: [makeStep(1), makeStep(2), makeStep(3)] })}
        onShowStep={onShowStep}
      >
        <FlowChangeCard steps={steps} />
      </FlowReferences>
    );
    const card = screen.getByRole("region", { name: "Ändrade 2 steg" });
    const third = within(card).getByRole("button", { name: /Steg 3 · 1 fält/ });
    expect(third.getAttribute("aria-expanded")).toBe("false");
    fireEvent.click(third);
    expect(within(card).getByText("Granska")).toBeTruthy();
    // The third step's own action, after the second's.
    fireEvent.click(within(card).getAllByRole("button", { name: "Visa steget" }).at(-1)!);
    expect(onShowStep).toHaveBeenCalledWith("step-3");
  });
});

function cardFor(fields: { field: string; before: unknown; after: unknown }[]) {
  return changedSteps(
    call({ structuredContent: { changes: [{ step_id: "step-2", step_order: 2, fields }] } })
  );
}

describe("FlowChangeCard's values", () => {
  it("shows upload requirements and limits even when the format stays the same", () => {
    const uploads = (required: boolean, max_files: number) => ({
      runtime_input: { enabled: true, input_format: "document", required, max_files }
    });
    const fields = [{ field: "input_config", before: uploads(false, 1), after: uploads(true, 2) }];
    renderInApp(<FlowChangeCard steps={cardFor(fields)} />);
    const [before, after] = screen.getAllByRole("definition");
    const required = messages.flow_runtime_input_required;
    const limit = messages.flow_step_editor_uploads_max_files;
    expect(within(before!).getByText(`${required}: Nej`)).toBeTruthy();
    expect(within(before!).getByText(`${limit}: 1`)).toBeTruthy();
    expect(within(after!).getByText(`${required}: Ja`)).toBeTruthy();
    expect(within(after!).getByText(`${limit}: 2`)).toBeTruthy();
    expect(screen.queryByText(/Vad som laddas upp|Ta emot filer när flödet körs/)).toBeNull();
  });

  it("shows changes to upload instructions, labels and allowed file types", () => {
    const before = { runtime_input: { enabled: true } };
    const after = {
      runtime_input: {
        enabled: true,
        label: "Ansökan",
        description: "Bifoga hela ansökan.",
        accepted_mimetypes_override: ["application/pdf"]
      }
    };
    renderInApp(<FlowChangeCard steps={cardFor([{ field: "input_config", before, after }])} />);
    expect(screen.getByText(`${messages.flow_step_editor_uploads_label}: Ansökan`)).toBeTruthy();
    expect(
      screen.getByText(`${messages.flow_step_editor_uploads_description}: Bifoga hela ansökan.`)
    ).toBeTruthy();
    expect(
      screen.getByText(`${messages.flow_runtime_input_mimetypes_label}: application/pdf`)
    ).toBeTruthy();
    expect(screen.queryByText(/Kräv filuppladdning|Högst antal filer/)).toBeNull();
  });

  it("distinguishes removing a step limit from allowing unlimited uploads", () => {
    const before = { runtime_input: { enabled: true, max_files: 2 } };
    const after = { runtime_input: { enabled: true } };
    renderInApp(<FlowChangeCard steps={cardFor([{ field: "input_config", before, after }])} />);
    expect(screen.getByText("Högst antal filer: 2")).toBeTruthy();
    expect(screen.getByText("Högst antal filer: Ingen gräns i steget")).toBeTruthy();
  });

  it("labels the limits of a preview when both field names and types changed", () => {
    const before = { properties: { antal: { type: "string" } } };
    const after = { properties: { antal: { type: "number" }, enhet: { type: "string" } } };
    renderInApp(<FlowChangeCard steps={cardFor([{ field: "output_contract", before, after }])} />);
    expect(screen.getByText("antal, enhet")).toBeTruthy();
    expect(screen.getByText(messages.flows_change_card_field_names_only)).toBeTruthy();
  });

  it("shows the first field added to an empty object schema", () => {
    const before = { properties: {} };
    const after = { properties: { antal: { type: "number" } } };
    renderInApp(<FlowChangeCard steps={cardFor([{ field: "output_contract", before, after }])} />);
    expect(screen.getByText("antal")).toBeTruthy();
    expect(screen.getByText(messages.flows_change_card_empty)).toBeTruthy();
  });

  it("marks the settings as a selection when a delivery changes its URL and body template", () => {
    const delivery = (url: string, template: string) => ({
      url,
      auth: { mode: "none" },
      body: { mode: "text_template", template },
      timeout_seconds: 30
    });
    const before = delivery("https://example.org/a", "Första texten");
    const after = delivery("https://example.org/b", "Andra texten");
    renderInApp(<FlowChangeCard steps={cardFor([{ field: "output_config", before, after }])} />);
    expect(screen.getByText(/example\.org\/b/)).toBeTruthy();
    expect(screen.queryByText(/Andra texten/)).toBeNull();
    expect(screen.getByText(/urval av inställningarna/)).toBeTruthy();
  });

  it("preserves JSON written as instruction text", () => {
    const after = '{"question":"Läs underlaget"}';
    const fields = [{ field: "assistant.prompt", before: null, after }];
    renderInApp(<FlowChangeCard steps={cardFor(fields)} />);
    expect(screen.getByText(after)).toBeTruthy();
  });

  it.each([
    { field: "input_bindings", before: null, after: '{"question":"Läs …' },
    { field: "assistant.groups", before: '[{"id": …', after: [] },
    { field: "assistant.completion_model_kwargs", before: null, after: '{"value": …' },
    { field: "input_config", before: { runtime_input: true }, after: '{"runtime_input": …' },
    { field: "output_contract", before: null, after: { type: "array", items: { type: "string" } } },
    { field: "input_contract", before: null, after: '{"properties": …' },
    {
      field: "output_contract",
      before: { properties: { antal: { type: "string" } } },
      after: { properties: { antal: { type: "number" } } }
    },
    {
      field: "input_config",
      before: { runtime_input: { enabled: false, max_files: 1 } },
      after: { runtime_input: { enabled: false, max_files: 2 } }
    },
    { field: "input_config", before: null, after: {} }
  ])("explains an indistinguishable $field preview without raw values", (field) => {
    renderInApp(<FlowChangeCard steps={cardFor([field])} />);
    expect(screen.getByText(messages.flows_change_card_difference_hidden)).toBeTruthy();
    expect(screen.queryByText(messages.flows_change_card_before)).toBeNull();
    expect(screen.queryByText(messages.flows_change_card_after)).toBeNull();
    expect(screen.queryByText(/properties|antal|runtime_input|max_files/)).toBeNull();
  });

  it("says a delivery's address and settings in words, only the parts that changed", () => {
    const http = (url: string) => ({
      url,
      auth: { mode: "none" },
      timeout_seconds: 30,
      body: { mode: "auto" },
      response_format: "text"
    });
    renderInApp(
      <FlowChangeCard
        steps={cardFor([
          { field: "output_mode", before: "pass_through", after: "http_post" },
          { field: "output_config", before: http(""), after: http("https://arende.kommun.se/in") }
        ])}
      />
    );
    expect(screen.getByText(messages.flow_output_mode_pass_through)).toBeTruthy();
    expect(screen.getByText(messages.flow_output_mode_http_post)).toBeTruthy();
    expect(
      screen.getByText(`${messages.flow_step_editor_http_url_post}: https://arende.kommun.se/in`)
    ).toBeTruthy();
    expect(screen.getByText(`${messages.flow_step_editor_http_url_post}: (tomt)`)).toBeTruthy();
    // What stayed the same (the sign-in, the body, the time limit) is left out.
    expect(screen.queryByText(new RegExp(messages.flow_step_editor_http_auth))).toBeNull();
    expect(screen.queryByText(/\{"url"/)).toBeNull();
  });

  it("names a Word field by its tag and folds a long value until Visa mer", () => {
    const long = "Sammanfatta mötet. ".repeat(20);
    renderInApp(
      <FlowChangeCard
        steps={cardFor([
          {
            field: "output_config",
            before: { template_asset_id: "t-1", template_name: "Protokoll.docx", bindings: {} },
            after: {
              template_asset_id: "t-1",
              template_name: "Protokoll.docx",
              bindings: { deltagare: "{{step_1.output.text}}" }
            }
          },
          { field: "assistant.prompt", before: "Kort.", after: long }
        ])}
      />
    );
    expect(screen.getByText("deltagare: {{step_1.output.text}}")).toBeTruthy();
    // The template itself did not change.
    expect(screen.queryByText(/Protokoll\.docx/)).toBeNull();
    // The field was added: before, there was none.
    expect(screen.getByText(messages.flows_change_card_empty)).toBeTruthy();
    const more = screen.getByRole("button", {
      name: messages.flows_change_card_show_all,
      expanded: false
    });
    expect(document.getElementById(more.getAttribute("aria-controls")!)?.tagName).toBe("DL");
    // Folded, the instruction is clamped to four lines; open, it shows whole.
    expect(document.querySelector(".line-clamp-4")).not.toBeNull();
    fireEvent.click(more);
    expect(document.querySelector(".line-clamp-4")).toBeNull();
    expect(
      screen.getByRole("button", { name: messages.flows_change_card_show_less, expanded: true })
    ).toBe(more);
    // A short value has nothing more to show.
    expect(screen.getAllByRole("button", { name: /Visa/ })).toHaveLength(1);
  });

  it.each([undefined, 3, 5])(
    "does not resolve references against a different revision (%s)",
    (revision) => {
      const flow = makeFlow({
        draft_revision: 4,
        steps: [
          makeStep(1, { id: "step-2", user_description: "Ny mottagare" }),
          makeStep(2, { id: "step-1" })
        ]
      });
      const after = "Läs {{step_1.output.text}} från @[Underlag](step:step-1)";
      renderInApp(
        <FlowReferences flow={flow} onShowStep={vi.fn(() => true)}>
          <FlowChangeCard
            revision={revision}
            steps={cardFor([{ field: "assistant.prompt", before: null, after }])}
          />
        </FlowReferences>
      );
      const saved = screen.getAllByRole("definition")[1]!;
      expect(saved.textContent).toBe("Läs {{step_1.output.text}} från Underlag");
      expect(within(saved).queryByRole("button")).toBeNull();
      expect(
        screen.getByText(
          revision === 5 ? messages.flows_change_card_newer : messages.flows_change_card_historical
        )
      ).toBeTruthy();
    }
  );

  it.each(["reference", "another step"])(
    "keeps focus on the right step when a receipt becomes historical with focus on %s",
    (focused) => {
      const after = "{{step_1.output.text}}";
      const steps = [
        ...changedSteps(call()),
        {
          stepId: "step-3",
          stepOrder: 3,
          name: null,
          fields: [{ field: "assistant.prompt", before: null, after }]
        }
      ];
      const flowSteps = [makeStep(1), makeStep(2), makeStep(3)];
      const receipt = (revision: number) => (
        <FlowReferences
          flow={makeFlow({ draft_revision: revision, steps: flowSteps })}
          onShowStep={vi.fn()}
        >
          <FlowChangeCard revision={4} steps={steps} />
        </FlowReferences>
      );
      const { rerender } = renderInApp(receipt(4));
      const second = screen.getByRole("button", { name: /Steg 2: Skriv svaret/ });
      const third = screen.getByRole("button", { name: /Steg 3 · 1 fält/ });
      fireEvent.click(third);
      const reference = screen.getByRole("button", { name: /Steg 1:/ });
      act(() => reference.focus());
      if (focused === "another step") act(() => second.focus());

      rerender(receipt(5));
      expect(screen.getByText(messages.flows_change_card_historical)).toBeTruthy();
      expect(screen.getByText(after)).toBeTruthy();
      expect(screen.queryByRole("button", { name: /Steg 1:/ })).toBeNull();
      expect(document.activeElement).toBe(focused === "another step" ? second : third);
    }
  );

  it.each(["before refresh", "after refresh", "then elsewhere"])(
    "keeps focus on the right step when historical actions disappear (focused %s)",
    (focused) => {
      const steps = [
        ...changedSteps(call()),
        {
          stepId: "step-3",
          stepOrder: 3,
          name: null,
          fields: [{ field: "assistant.prompt", before: null, after: "Läs brevet." }]
        }
      ];
      const receipt = (revision: number, flowSteps = [makeStep(1), makeStep(2), makeStep(3)]) => (
        <FlowReferences
          flow={makeFlow({ draft_revision: revision, steps: flowSteps })}
          onShowStep={vi.fn()}
        >
          <FlowChangeCard revision={4} steps={steps} />
        </FlowReferences>
      );
      const { rerender } = renderInApp(receipt(4));
      const second = screen.getByRole("button", { name: /Steg 2: Skriv svaret/ });
      const third = screen.getByRole("button", { name: /Steg 3 · 1 fält/ });
      fireEvent.click(second);
      fireEvent.click(third);
      const [showSecond, showThird] = screen.getAllByRole("button", {
        name: messages.flows_change_card_show_step
      });
      act(() => showSecond!.focus());
      if (focused === "before refresh") act(() => showThird!.focus());

      rerender(receipt(5));
      expect(screen.getByText(messages.flows_change_card_historical)).toBeTruthy();
      expect(document.activeElement).toBe(focused === "before refresh" ? showThird : showSecond);
      if (focused !== "before refresh") act(() => showThird!.focus());
      if (focused === "then elsewhere") act(() => second.focus());

      rerender(receipt(6, [makeStep(1)]));
      expect(screen.getAllByText(messages.flows_change_card_step_unavailable)).toHaveLength(2);
      expect(document.activeElement).toBe(focused === "then elsewhere" ? second : third);
    }
  );

  it("keeps an unclipped reference usable and a clipped one out of the tab order", () => {
    const ref = "{{step_1.output.text}}";
    const after = { runtime_input: { enabled: true, description: "Läs mer. ".repeat(30) + ref } };
    const before = { runtime_input: { enabled: true, description: ref } };
    const flow = makeFlow({ steps: [makeStep(1), makeStep(2)] });
    renderInApp(
      <FlowReferences flow={flow} onShowStep={vi.fn(() => true)}>
        <FlowChangeCard
          revision={flow.draft_revision}
          steps={cardFor([{ field: "input_config", before, after }])}
        />
      </FlowReferences>
    );
    const [previous, saved] = screen.getAllByRole("definition");
    expect(within(previous!).getByRole("button")).toBeTruthy();
    expect(within(saved!).queryByRole("button")).toBeNull();
    const toggle = screen.getByRole("button", { name: messages.flows_change_card_show_all });
    fireEvent.click(toggle);
    expect(within(saved!).getByRole("button")).toBeTruthy();
    fireEvent.click(toggle);
    expect(within(saved!).queryByRole("button")).toBeNull();
  });

  it("opens the step at the changed field", () => {
    const onShowStep = vi.fn(() => true);
    const onConnectStep = vi.fn();
    const flow = makeFlow({ steps: [makeStep(1), makeStep(2)] });
    renderInApp(
      <FlowReferences flow={flow} onShowStep={onShowStep} onConnectStep={onConnectStep}>
        <FlowChangeCard
          steps={cardFor([{ field: "assistant.prompt", before: "Kort.", after: "Längre." }])}
        />
      </FlowReferences>
    );
    fireEvent.click(screen.getByRole("button", { name: "Visa steget" }));
    expect(onConnectStep).toHaveBeenCalledWith("step-2", "prompt");
    expect(onShowStep).not.toHaveBeenCalled();
  });
});
