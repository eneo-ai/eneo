// @vitest-environment jsdom
import { cleanup, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import { expectNoAxeViolations } from "@/test/axe";
import { renderInApp } from "@/test/render";
import { runRequest } from "./run-contract";
import { makeContract } from "./run-fixtures";
import { startSummary, type StartSummary } from "./start-run-checks";
import { RunInputDetails, StartRunSummary } from "./start-run-summary";

afterEach(cleanup);

describe("StartRunSummary", () => {
  it("shows exactly the submitted text, including whitespace-only answers and free text", () => {
    const contract = makeContract({
      requires_text_input: true,
      form_fields: [
        { name: "code", label: "Kod", type: "text" },
        { name: "note", label: "Kommentar", type: "text" }
      ]
    });
    const choices = {
      values: { code: "  A ", note: "   " },
      runLabel: "",
      uploads: {},
      freeText: "  Rad 1\nRad 2 ",
      singleRecording: new Set<string>(),
      speakerLabels: null,
      maxSpeakers: null
    };
    const request = runRequest(contract, choices);
    expect(request.input_payload_json).toEqual({ ...choices.values, text: choices.freeText });
    renderInApp(<RunInputDetails summary={startSummary(contract, choices)} />);
    const answers = screen.getAllByRole("definition");
    expect(answers.map((answer) => answer.querySelector("span")?.textContent)).toEqual(
      Object.values(request.input_payload_json ?? {})
    );
    expect(screen.getByText("Enbart blanktecken (3).")).toBeTruthy();
  });

  const summary: StartSummary = {
    runLabel: null,
    fields: [
      {
        field: { name: "ärende", type: "text", used_by_steps: [1, 4], request_steps: [1] },
        value: "Bygglov"
      },
      {
        field: { name: "ort", type: "text", used_by_steps: [2, 3], request_steps: [2, 3] },
        value: "Lund"
      },
      {
        field: { name: "antal", type: "number", used_by_steps: [5], request_steps: [] },
        value: "12"
      }
    ],
    freeText: null,
    multipleFileInputs: false,
    files: []
  };

  it("keeps uses and requests with each value and avoids repeating identical steps", async () => {
    const { container } = renderInApp(
      <StartRunSummary summary={summary} takesInput headingRef={null} notices={null} />
    );
    const [mixed, requests, direct] = screen.getAllByRole("definition");
    expect(within(mixed!).getByText("Bygglov")).toBeTruthy();
    expect(within(mixed!).getByText("Används i steg 1 och 4.")).toBeTruthy();
    expect(within(mixed!).getByText("Ingår i anrop från steg 1.")).toBeTruthy();
    expect(within(requests!).getByText("Ingår i anrop från steg 2 och 3.")).toBeTruthy();
    expect(within(requests!).queryByText(/Används/)).toBeNull();
    expect(within(direct!).getByText("Används i steg 5.")).toBeTruthy();
    expect(within(direct!).queryByText(/Ingår i anrop/)).toBeNull();
    await expectNoAxeViolations(container);
  });

  it("distinguishes direct references from whole-form use and preserves gaps in the step list", () => {
    const field = summary.fields[0]!;
    const review = (used_by_steps?: number[]) => (
      <StartRunSummary
        summary={{
          ...summary,
          fields: [{ ...field, field: { ...field.field, used_by_steps, request_steps: [] } }]
        }}
        takesInput
        headingRef={null}
        notices={null}
      />
    );
    const { rerender } = renderInApp(review([1, 2, 3, 6, 8, 9]));
    expect(screen.getByText("Används i steg 1 till 3, 6, 8 och 9.")).toBeTruthy();
    rerender(review([]));
    expect(screen.getByText(/Här ser du vilka steg som använder uppgifterna direkt/)).toBeTruthy();
    expect(screen.queryByText(/Används i steg/)).toBeNull();
    rerender(review());
    expect(screen.queryByText(/Här ser du vilka steg som använder uppgifterna direkt/)).toBeNull();
  });

  it("keeps the previous values without step references after a contract change", () => {
    const { rerender } = renderInApp(
      <StartRunSummary
        summary={summary}
        showFieldUsage={false}
        takesInput
        headingRef={null}
        notices={null}
      />
    );
    expect(screen.getByText("Bygglov")).toBeTruthy();
    expect(screen.queryByText(/i steg/)).toBeNull();
    rerender(<RunInputDetails summary={summary} />);
    expect(screen.getByText("Bygglov")).toBeTruthy();
    expect(screen.queryByText(/i steg/)).toBeNull();
  });

  it("shows a date as the calendar showed it, not as the stored value", () => {
    renderInApp(
      <StartRunSummary
        summary={{
          runLabel: null,
          fields: [
            {
              field: { name: "datum", label: "Datum", type: "date", required: true, order: 1 },
              value: "2026-11-12"
            }
          ],
          freeText: null,
          multipleFileInputs: false,
          files: []
        }}
        takesInput
        headingRef={null}
        notices={null}
      />
    );
    expect(screen.getByText("12 november 2026")).toBeTruthy();
    expect(screen.queryByText("2026-11-12")).toBeNull();
    expect(screen.getByRole("definition").textContent).toBe("12 november 2026");
  });
});
