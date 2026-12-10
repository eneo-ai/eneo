// @vitest-environment jsdom
import { cleanup, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { expectNoAxeViolations } from "@/test/axe";
import { renderInApp } from "@/test/render";

const api = vi.hoisted(() => ({ GET: vi.fn(), POST: vi.fn(), PUT: vi.fn(), DELETE: vi.fn() }));
const toast = vi.hoisted(() => ({ success: vi.fn(), error: vi.fn() }));
vi.mock("@/lib/api/browser", () => ({ browserApi: api }));
vi.mock("@/lib/toast", () => ({ toast }));

import { EditModelDialog } from "./edit-model-dialog";
import type { Schema } from "@/lib/api/models";
import type { AdminModel } from "./models";
import {
  reasoningLevelsPatch,
  storedReasoningLevels,
  type StoredReasoningLevels
} from "./reasoning-levels";

const ok = (data: unknown) => Promise.resolve({ data, response: new Response("{}") });

function model(reasoningEffort: object | null, reasoning = true): AdminModel {
  return {
    id: "c1",
    name: "google/gemma-4-31B-it",
    nickname: "Gemma 4",
    description: null,
    hosting: "swe",
    stability: "stable",
    open_source: true,
    max_input_tokens: 128000,
    max_output_tokens: 8192,
    vision: false,
    reasoning,
    supports_tool_calling: true,
    is_org_default: false,
    security_classification: null,
    supported_model_kwargs: reasoningEffort ? { reasoning_effort: reasoningEffort } : {}
  } as unknown as AdminModel;
}

type Capability = Schema<"ModelKwargCapability">;

const DISCOVERED: Capability = {
  supported: true,
  control: "select",
  options: ["low", "medium", "high"]
};
const OWN: Capability = {
  supported: true,
  control: "select",
  options: ["none", "high"],
  manual: true
};

function open(target: AdminModel) {
  api.PUT.mockImplementation(() => ok({}));
  renderInApp(
    <EditModelDialog
      model={target}
      kind="completion"
      classifications={[]}
      securityEnabled={false}
      open
      onOpenChange={vi.fn()}
    />
  );
}

async function savedBody(): Promise<Record<string, unknown>> {
  fireEvent.click(screen.getByRole("button", { name: "Spara" }));
  await waitFor(() => expect(api.PUT).toHaveBeenCalled());
  return api.PUT.mock.calls[0]?.[1].body;
}

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

describe("storedReasoningLevels", () => {
  it("reads a model's levels in effort order, and who set them", () => {
    expect(
      storedReasoningLevels({
        supported_model_kwargs: {
          reasoning_effort: { supported: true, control: "select", options: ["high", "none"] }
        }
      })
    ).toEqual({ levels: ["none", "high"], isOwn: false });
    expect(storedReasoningLevels({ supported_model_kwargs: { reasoning_effort: OWN } })).toEqual({
      levels: ["none", "high"],
      isOwn: true
    });
  });

  it("knows a model set to take no level from one whose levels are not known", () => {
    expect(
      storedReasoningLevels({
        supported_model_kwargs: {
          reasoning_effort: { supported: false, options: [], manual: true }
        }
      })
    ).toEqual({ levels: [], isOwn: true });
    expect(storedReasoningLevels({})).toEqual({ levels: [], isOwn: false });
  });
});

describe("reasoningLevelsPatch", () => {
  const eneos: StoredReasoningLevels = { levels: ["low", "medium", "high"], isOwn: false };
  const byHand: StoredReasoningLevels = { levels: ["none", "high"], isOwn: true };

  it("sends the levels set by hand, an empty list too", () => {
    expect(
      reasoningLevelsPatch({ reasoning: true, own: true, levels: ["none"], stored: eneos })
    ).toEqual({ reasoning_effort_options: ["none"] });
    expect(
      reasoningLevelsPatch({ reasoning: true, own: true, levels: [], stored: byHand })
    ).toEqual({ reasoning_effort_options: [] });
  });

  it("says nothing of levels set by hand that are as they were stored", () => {
    expect(
      reasoningLevelsPatch({ reasoning: true, own: true, levels: ["none", "high"], stored: byHand })
    ).toEqual({});
    // Taking over Eneo's levels as they are is a change: they become the model's own.
    expect(
      reasoningLevelsPatch({ reasoning: true, own: true, levels: eneos.levels, stored: eneos })
    ).toEqual({ reasoning_effort_options: ["low", "medium", "high"] });
  });

  it("gives levels back to Eneo with null, and says nothing when they were Eneo's already", () => {
    expect(
      reasoningLevelsPatch({ reasoning: true, own: false, levels: ["low"], stored: byHand })
    ).toEqual({ reasoning_effort_options: null });
    expect(
      reasoningLevelsPatch({ reasoning: true, own: false, levels: ["low"], stored: eneos })
    ).toEqual({});
  });

  it("says nothing for a model that does not reason", () => {
    expect(
      reasoningLevelsPatch({ reasoning: false, own: true, levels: ["low"], stored: byHand })
    ).toEqual({});
  });
});

describe("the edit dialog's reasoning levels", () => {
  it("shows the discovered levels and leaves them alone on save", async () => {
    open(model(DISCOVERED));

    const own = screen.getByRole("switch", { name: "Egna resonemangsnivåer" });
    expect(own.getAttribute("aria-checked")).toBe("false");
    expect(
      screen.getByText("Eneo erbjuder de nivåer som är kända för modellen. Nu: Låg, Medel, Hög.")
    ).toBeTruthy();
    expect(screen.queryByRole("group", { name: "Nivåer som modellen tar emot" })).toBeNull();
    await expectNoAxeViolations(document.body);

    expect(await savedBody()).not.toHaveProperty("reasoning_effort_options");
  });

  it("takes over the levels ticked as the model has them, and saves what is changed", async () => {
    open(model(DISCOVERED));

    fireEvent.click(screen.getByRole("switch", { name: "Egna resonemangsnivåer" }));
    const list = screen.getByRole("group", { name: "Nivåer som modellen tar emot" });
    const ticked = [/^Ingen/, /^Minimal/, /^Låg/, /^Medel/, /^Hög/, /^Extra hög/, /^Max/].map(
      (name) => (within(list).getByRole("checkbox", { name }) as HTMLInputElement).checked
    );
    expect(ticked).toEqual([false, false, true, true, true, false, false]);
    await expectNoAxeViolations(document.body);

    fireEvent.click(within(list).getByRole("checkbox", { name: /^Extra hög/ }));
    fireEvent.click(within(list).getByRole("checkbox", { name: /^Ingen/ }));
    fireEvent.click(within(list).getByRole("checkbox", { name: /^Medel/ }));

    expect((await savedBody()).reasoning_effort_options).toEqual(["none", "low", "high", "xhigh"]);
  });

  it("says what no ticked level means, and saves the empty list", async () => {
    open(model(OWN));

    const list = screen.getByRole("group", { name: "Nivåer som modellen tar emot" });
    fireEvent.click(within(list).getByRole("checkbox", { name: /^Ingen/ }));
    fireEvent.click(within(list).getByRole("checkbox", { name: /^Hög/ }));

    expect(
      screen.getByText("Ingen nivå vald: användare får ingen nivåväljare för modellen.")
    ).toBeTruthy();
    expect((await savedBody()).reasoning_effort_options).toEqual([]);
  });

  it("leaves levels set by hand out of a save that changes something else", async () => {
    open(model(OWN));

    fireEvent.change(screen.getByLabelText("Beskrivning"), { target: { value: "Ny text" } });

    const body = await savedBody();
    expect(body.description).toBe("Ny text");
    expect(body).not.toHaveProperty("reasoning_effort_options");
  });

  it("gives levels set by hand back to Eneo", async () => {
    open(model(OWN));

    fireEvent.click(screen.getByRole("switch", { name: "Egna resonemangsnivåer" }));

    expect((await savedBody()).reasoning_effort_options).toBeNull();
  });

  it("offers no levels for a model that does not reason, until it is said to", async () => {
    open(model(null, false));
    expect(screen.queryByRole("switch", { name: "Egna resonemangsnivåer" })).toBeNull();

    fireEvent.click(screen.getByRole("switch", { name: "Resonemang" }));
    fireEvent.click(screen.getByRole("switch", { name: "Egna resonemangsnivåer" }));

    // No level is known for it, so none is ticked.
    const levels = screen.getByRole("group", { name: "Nivåer som modellen tar emot" });
    expect(
      within(levels)
        .getAllByRole("checkbox")
        .filter((box) => (box as HTMLInputElement).checked)
    ).toEqual([]);
    fireEvent.click(within(levels).getByRole("checkbox", { name: /^Hög/ }));

    const body = await savedBody();
    expect(body.reasoning).toBe(true);
    expect(body.reasoning_effort_options).toEqual(["high"]);
  });
});
