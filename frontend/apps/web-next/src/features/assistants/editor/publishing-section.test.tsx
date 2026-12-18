// @vitest-environment jsdom
import { useMutation } from "@tanstack/react-query";
import { cleanup, fireEvent, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { makeSpace } from "@/features/spaces/testing/space-fixture";
import type { Space } from "@/features/spaces/space";
import { expectNoAxeViolations } from "@/test/axe";
import { renderInApp } from "@/test/render";
import type { Assistant } from "./use-assistant";

const state = vi.hoisted(() => ({ space: null as unknown as Space }));

vi.mock("@/features/spaces/use-space", async () => {
  const { useSpaceFromQuery } = await import("@/features/spaces/testing/space-query");
  return { useSpace: () => useSpaceFromQuery(() => state.space) };
});
vi.mock("./use-assistant", () => ({
  useUpdateAssistant: () => useMutation({ mutationFn: () => Promise.resolve({}) })
}));

import { PublishingSection } from "./publishing-section";

afterEach(cleanup);

const REASON = "Endast ytans administratörer kan växla insikter.";

function show(permissions: NonNullable<Assistant["permissions"]>) {
  state.space = makeSpace({ permissions: ["read", "edit"] });
  return renderInApp(
    <PublishingSection
      assistant={{ id: "assistant", name: "Assistent", insight_enabled: false, permissions }}
    />
  );
}

describe("the insights switch", () => {
  it("says in text why it is off for someone who may not change it, not only in a tooltip", async () => {
    const { container } = show(["publish"]);

    expect(screen.getByText(new RegExp(REASON))).toBeTruthy();
    expect(screen.getByRole("switch", { name: "Aktivera insikter" }).hasAttribute("disabled")).toBe(
      true
    );
    // A title attribute is not shown on touch and is not a reliable name or description.
    expect(container.querySelector("[title]")).toBeNull();
    await expectNoAxeViolations(container);
  });

  it("does not repeat the reason for someone who may", () => {
    show(["publish", "insight_toggle"]);

    expect(screen.queryByText(new RegExp(REASON))).toBeNull();
    expect(screen.getByRole("switch", { name: "Aktivera insikter" }).hasAttribute("disabled")).toBe(
      false
    );
  });
});

it.each([
  {
    id: "lead",
    name: "Desk",
    published: false,
    action: "Publicera",
    warning: /Desk kan inte svara i vanliga chattar/
  },
  {
    id: "it",
    name: "IT",
    published: true,
    action: "Avpublicera",
    warning: /Desk kan då inte svara i vanliga chattar/
  }
])(
  "warns before $action when the alternative specialist has lost its model",
  async ({ id, name, published, action, warning }) => {
    state.space = makeSpace({
      assistants: [
        {
          id: "lead",
          name: "Desk",
          published: id !== "lead",
          completion_model_id: "tools",
          configured_specialist_ids: ["it", "retired"],
          specialist_ids: id === "lead" ? ["retired"] : ["it", "retired"]
        },
        { id: "it", name: "IT", published: id === "it", completion_model_id: "tools" },
        { id: "retired", name: "Arkiv", published: true, completion_model_id: "removed" }
      ],
      overrides: {
        completion_models: [{ id: "tools", can_access: true, supports_tool_calling: true }]
      }
    });
    renderInApp(
      <PublishingSection
        assistant={{ id, name, published, permissions: ["publish"], insight_enabled: false }}
      />
    );
    fireEvent.click(screen.getByRole("button", { name: action }));
    expect(await screen.findByRole("alertdialog", { description: warning })).toBeTruthy();
  }
);
