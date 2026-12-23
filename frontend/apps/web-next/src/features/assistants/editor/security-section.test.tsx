// @vitest-environment jsdom
import { ResourceEditor, EditorSaveBar } from "@/features/spaces/resource-editor";
vi.mock("@/lib/navigation", () => import("@/test/navigation"));
import { cleanup, fireEvent, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { makeSpace } from "@/features/spaces/testing/space-fixture";
import type { Space } from "@/features/spaces/space";
import { expectNoAxeViolations } from "@/test/axe";
import { renderInApp } from "@/test/render";
import type { Assistant } from "./use-assistant";

const state = vi.hoisted(() => ({ space: null as unknown as Space }));
const update = vi.hoisted(() => vi.fn().mockResolvedValue({}));

vi.mock("@/features/spaces/use-space", async () => {
  const { useSpaceFromQuery } = await import("@/features/spaces/testing/space-query");
  return { useSpace: () => useSpaceFromQuery(() => state.space) };
});

import { SecuritySection } from "./security-section";

afterEach(() => {
  cleanup();
  update.mockReset();
  update.mockResolvedValue({});
});

const assistant = { id: "assistant", data_retention_days: 14 } as Assistant;

function show(space: Space) {
  state.space = space;
  return renderInApp(
    <ResourceEditor save={update}>
      <SecuritySection assistant={assistant} />
      <EditorSaveBar />
    </ResourceEditor>
  );
}

const retention = () => screen.getByRole("textbox", { name: "Gallring av konversationshistorik" });

describe("assistant retention", () => {
  it("lets someone who may edit a shared space change it", async () => {
    show(makeSpace({ permissions: ["read", "edit"] }));

    expect(retention().hasAttribute("disabled")).toBe(false);
    fireEvent.change(retention(), { target: { value: "30" } });
    fireEvent.blur(retention());
    expect(update).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Spara" }));
    await waitFor(() => expect(update).toHaveBeenCalledWith({ data_retention_days: 30 }));
  });

  it("keeps a value above the backend's 2555 days local and says why", async () => {
    show(makeSpace({ permissions: ["read", "edit"] }));

    fireEvent.change(retention(), { target: { value: "3000" } });
    fireEvent.blur(retention());

    const problem = await screen.findByText(
      "Ange ett helt antal dagar från 1 till 2555, eller lämna fältet tomt för att följa utrymmets policy."
    );
    expect(retention().getAttribute("aria-invalid")).toBe("true");
    expect(retention().getAttribute("aria-describedby")).toContain(problem.id);
    expect(update).not.toHaveBeenCalled();
  });

  it("reports half-typed numbers instead of clearing the override, and saves a deliberate clear", async () => {
    show(makeSpace({ permissions: ["read", "edit"] }));

    fireEvent.change(retention(), { target: { value: "1e" } });
    fireEvent.blur(retention());
    expect(retention().getAttribute("aria-invalid")).toBe("true");
    expect(update).not.toHaveBeenCalled();

    fireEvent.change(retention(), { target: { value: "" } });
    fireEvent.blur(retention());
    fireEvent.click(screen.getByRole("button", { name: "Spara" }));
    await waitFor(() => expect(update).toHaveBeenCalledWith({ data_retention_days: null }));
  });

  it("shows the days as they were saved, also when that changed nothing", async () => {
    show(makeSpace({ permissions: ["read", "edit"] }));

    fireEvent.change(retention(), { target: { value: "014" } });
    fireEvent.click(screen.getByRole("button", { name: "Spara" }));

    await waitFor(() => expect(update).toHaveBeenCalledWith({ data_retention_days: 14 }));
    await waitFor(() => expect((retention() as HTMLInputElement).value).toBe("14"));
  });

  it("shows it read-only to an assistant editor who may not edit the space", async () => {
    const { container } = show(makeSpace({ permissions: ["read"] }));

    expect((retention() as HTMLInputElement).value).toBe("14");
    expect(retention().hasAttribute("disabled")).toBe(true);
    const hint = screen.getByText("Endast administratörer för utrymmet kan ändra gallringen.");
    expect(retention().getAttribute("aria-describedby")).toContain(hint.id);
    await expectNoAxeViolations(container);
  });

  it("stays editable in a personal space, which has no space administrators", () => {
    show(makeSpace({ permissions: ["read"], overrides: { personal: true } }));

    expect(retention().hasAttribute("disabled")).toBe(false);
    expect(
      screen.queryByText("Endast administratörer för utrymmet kan ändra gallringen.")
    ).toBeNull();
  });
});
