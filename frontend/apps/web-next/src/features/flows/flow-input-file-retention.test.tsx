// @vitest-environment jsdom
import { cleanup, fireEvent, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { EneoApiError } from "@/lib/api/errors";
import { renderInApp } from "@/test/render";
import { makeFlow } from "./flow-fixtures";
import { FlowInputFileRetentionDialog, parseRetentionHours } from "./flow-input-file-retention";
import { flowKeys, type FlowPublic } from "./flows-api";

const backend = vi.hoisted(() => ({ GET: vi.fn(), PUT: vi.fn() }));
vi.mock("@/lib/api/browser", () => ({ browserApi: backend }));
vi.mock("@/lib/navigation", () => import("@/test/navigation"));

const PATH = "/api/v1/settings/flow-run-retention-policy/flows/{flow_id}/input-files";
const FIELD = "Timmar tills uppladdade filer tas bort";
// A required box says so after its label.
const ACK = /^Jag förstår att filerna tas bort och inte går att återställa/;
const WARNING = /^Filer uppladdade före .+ tas bort$/;
const runsKept = (days: number | null): FlowPublic["run_history_retention"] =>
  days === null
    ? {
        state: "off",
        source: "none",
        effective_days: null,
        contributors: { space: null, flow: null }
      }
    : {
        state: "configured",
        source: "space",
        effective_days: days,
        contributors: { space: { days }, flow: null }
      };
const saved = (hours: number | null) => ({
  data: { input_files: hours === null ? null : { hours } },
  response: new Response("{}")
});
const warningShown = () =>
  screen.queryByText(WARNING, { ignore: "[aria-live], [aria-live] *" }) !== null;

afterEach(() => {
  cleanup();
  backend.GET.mockReset();
  backend.PUT.mockReset();
});

function open({ hours = null, days = 7 }: { hours?: number | null; days?: number | null } = {}) {
  const onOpenChange = vi.fn();
  const flow = makeFlow({
    run_history_retention: runsKept(days),
    run_input_file_retention_hours: hours
  });
  const { queryClient } = renderInApp(
    <FlowInputFileRetentionDialog flow={flow} open onOpenChange={onOpenChange} />
  );
  queryClient.setQueryData(flowKeys.flow(flow.id), flow);
  const field = screen.getByRole("textbox", { name: FIELD }) as HTMLInputElement;
  return { field, flow, queryClient, onOpenChange };
}

const type = (field: HTMLElement, value: string) => fireEvent.change(field, { target: { value } });
const press = (name: string) => fireEvent.click(screen.getByRole("button", { name }));

describe("parseRetentionHours", () => {
  it("reads whole hours from one to the longest run time, and an empty field as none", () => {
    expect(parseRetentionHours("")).toBeNull();
    expect(parseRetentionHours("1")).toBe(1);
    expect(parseRetentionHours("61320")).toBe(61320);
    for (const invalid of ["0", "61321", "1.5", "-3", "tre"]) {
      expect(parseRetentionHours(invalid)).toBeUndefined();
    }
  });
});

describe("the time for uploaded files", () => {
  it("opens with focus in the field", () => {
    const { field } = open();
    expect(document.activeElement).toBe(field);
  });

  it("names the cap the run's time gives, and what an empty field means", () => {
    open();
    expect(
      screen.getByText(
        "Högst 168 timmar, eftersom körningar sparas i 7 dagar. Lämna fältet tomt för att spara filerna lika länge som körningen."
      )
    ).toBeTruthy();
    expect(warningShown()).toBe(false);
  });

  it("saves a first time only once the person has ticked that the files go", async () => {
    backend.PUT.mockResolvedValue(saved(70));
    const { field, flow, queryClient, onOpenChange } = open();
    type(field, "70");
    expect(warningShown()).toBe(true);

    press("Spara och ta bort");
    expect(backend.PUT).not.toHaveBeenCalled();
    expect(screen.getAllByText("Bekräfta för att spara.").length).toBeGreaterThan(0);

    fireEvent.click(screen.getByRole("checkbox", { name: ACK }));
    press("Spara och ta bort");
    await waitFor(() => expect(onOpenChange).toHaveBeenCalledWith(false));
    expect(backend.PUT).toHaveBeenCalledWith(PATH, {
      params: { path: { flow_id: flow.id } },
      body: { input_files: { hours: 70 } }
    });
    expect(
      queryClient.getQueryData<FlowPublic>(flowKeys.flow(flow.id))?.run_input_file_retention_hours
    ).toBe(70);
  });

  it("asks again when the time typed changes after the tick", () => {
    const { field } = open();
    type(field, "70");
    fireEvent.click(screen.getByRole("checkbox", { name: ACK }));
    type(field, "24");
    expect((screen.getByRole("checkbox", { name: ACK }) as HTMLInputElement).checked).toBe(false);
  });

  it("saves a longer time and a cleared one without a warning", async () => {
    backend.PUT.mockResolvedValue(saved(null));
    const { field, onOpenChange } = open({ hours: 24 });
    type(field, "48");
    expect(warningShown()).toBe(false);
    type(field, "");
    expect(warningShown()).toBe(false);
    press("Spara");
    await waitFor(() => expect(onOpenChange).toHaveBeenCalledWith(false));
    expect(backend.PUT.mock.calls[0]?.[1].body).toEqual({ input_files: null });
  });

  it("warns for a shorter time than the one saved", () => {
    const { field } = open({ hours: 72 });
    type(field, "24");
    expect(warningShown()).toBe(true);
  });

  it("sends nothing for a time over the run's, outside the range, or left as read", () => {
    const { field, onOpenChange } = open({ hours: 24 });
    press("Spara");
    expect(onOpenChange).toHaveBeenCalledWith(false);

    type(field, "169");
    expect(
      screen.getAllByText("Högst 168 timmar. Filerna kan inte sparas längre än körningen, 7 dagar.")
        .length
    ).toBeGreaterThan(0);
    press("Spara");
    type(field, "0");
    press("Spara");
    expect(screen.getAllByText("Ange ett heltal från 1 till 61320.").length).toBeGreaterThan(0);
    expect(backend.PUT).not.toHaveBeenCalled();
  });

  it("names the run's time a refusal gives when the flow as read had none", async () => {
    backend.PUT.mockRejectedValue(
      new EneoApiError("The retention period is longer than the limit that applies here.", {
        status: 400,
        code: 9086,
        reason: "retention_exceeds_space",
        context: { cap_days: 2, cap_origin: "flow" }
      })
    );
    const { field, onOpenChange } = open({ hours: 24, days: null });
    type(field, "100");
    press("Spara");
    expect(
      (
        await screen.findAllByText(
          "Högst 48 timmar. Filerna kan inte sparas längre än körningen, 2 dagar."
        )
      ).length
    ).toBeGreaterThan(0);
    expect(onOpenChange).not.toHaveBeenCalled();
  });
});
