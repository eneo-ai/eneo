// @vitest-environment jsdom
import { act, cleanup, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { expectNoAxeViolations } from "@/test/axe";
import { openMenuOnRelease, tap } from "@/test/menus";
import { renderInApp } from "@/test/render";
import { setViewport } from "@/test/setup-dom";
import {
  spaceHasPermission,
  type ResourcePermission,
  type Space,
  type SpaceResource
} from "@/features/spaces/space";
import { makeSpace } from "@/features/spaces/testing/space-fixture";
import { AssistantsPage } from "./assistants-page";

const state = vi.hoisted(() => ({ space: null as unknown }));

vi.mock("@/lib/navigation", () => import("@/test/navigation"));
vi.mock("@/features/spaces/use-space", () => ({
  useSpace: () => ({
    space: state.space,
    routeId: "space-1",
    can: (action: ResourcePermission, resource: SpaceResource) =>
      spaceHasPermission(state.space as Space, action, resource)
  })
}));
vi.mock("@/lib/api/browser", () => ({ browserApi: {} }));

afterEach(cleanup);

const assistants = (count: number) =>
  Array.from({ length: count }, (_, index) => ({
    id: `assistant-${index}`,
    name: `Assistent ${index + 1}`,
    description: null,
    published: true,
    permissions: ["read"],
    completion_model: null,
    updated_at: "2026-09-10T08:00:00Z"
  }));

function show(count: number) {
  state.space = makeSpace({ assistants: assistants(count) });
  return renderInApp(<AssistantsPage />);
}

describe("AssistantsPage on a phone", () => {
  it("names itself for screen readers only, and keeps focus on the visible page", () => {
    setViewport("phone");
    const { container } = show(3);
    // The space's active tab above says "Assistenter": the title is not drawn again.
    const title = screen.getByRole("heading", { level: 2, name: "Assistenter" });
    expect(title.closest(".phone\\:sr-only")).toBeTruthy();
    // What a removal or an action needs to focus is the page, not the clipped title.
    const page = container.querySelector<HTMLElement>("div.flex.w-full.flex-col[tabindex='-1']");
    expect(page).toBeTruthy();
    expect(page!.contains(title)).toBe(true);
    expect(page!.className).toContain("focus-visible:outline-2");
  });
});

describe("AssistantsPage filter", () => {
  it("is left out on a phone while there are few assistants, and comes with many", () => {
    setViewport("phone");
    show(3);
    expect(screen.queryByRole("textbox", { name: /Filtrera/ })).toBeNull();
    cleanup();
    show(7);
    expect(screen.getByRole("textbox", { name: /Filtrera/ })).toBeTruthy();
  });

  it("stops filtering when the field goes (a turned screen), so nothing is left hidden for good", () => {
    setViewport("tablet-portrait");
    show(3);
    fireEvent.change(screen.getByRole("textbox", { name: /Filtrera/ }), {
      target: { value: "Assistent 1" }
    });
    expect(screen.queryByText("Assistent 2")).toBeNull();

    act(() => setViewport("phone"));
    expect(screen.queryByRole("textbox", { name: /Filtrera/ })).toBeNull();
    expect(screen.getByText("Assistent 2")).toBeTruthy();
  });

  it("drops a chosen sort when its control goes (a turned screen), so no order is left stuck", async () => {
    setViewport("tablet-portrait");
    show(3);
    const names = () => screen.getAllByText(/^Assistent \d$/).map((name) => name.textContent);
    const menu = await openMenuOnRelease(screen.getByRole("button", { name: /^Sortera/ }));
    tap(within(menu).getByRole("menuitemradio", { name: /^Namn · Fallande/ }));
    await waitFor(() => expect(names()[0]).toBe("Assistent 3"));

    act(() => setViewport("phone"));
    expect(names()[0]).toBe("Assistent 1");
  });

  it("is always there from a tablet up", () => {
    setViewport("tablet-portrait");
    show(3);
    expect(screen.getByRole("textbox", { name: /Filtrera/ })).toBeTruthy();
  });
});

describe("AssistantsPage specialists", () => {
  const models = [
    { id: "tools", name: "gpt-tools", nickname: null, supports_tool_calling: true },
    { id: "plain", name: "gpt-plain", nickname: null, supports_tool_calling: false }
  ];
  const assistant = (id: string, name: string, more: Record<string, unknown> = {}) => ({
    type: "assistant",
    id,
    name,
    description: null,
    published: true,
    permissions: ["read"],
    completion_model_id: "tools",
    specialist_ids: [],
    updated_at: "2026-09-10T08:00:00Z",
    ...more
  });
  const showSpace = (assistants: unknown[]) => {
    state.space = makeSpace({ assistants, overrides: { completion_models: models } });
    return renderInApp(<AssistantsPage />);
  };
  // A closed list of specialists stays in the document (the browser hides it,
  // jsdom does not), so a card is found by its own link.
  const cardOf = (name: string) =>
    screen
      .getAllByRole("link", { name })
      .find((link) => !link.closest("[role='dialog']"))!
      .closest("li")!;

  it("marks the assistant that consults specialists and names whose specialist the others are", async () => {
    const { container } = showSpace([
      assistant("lead", "Företagslotsen", { specialist_ids: ["bygg", "miljo"] }),
      assistant("bygg", "Bygglov"),
      assistant("miljo", "Miljö"),
      assistant("alone", "Protokollstöd")
    ]);
    const lead = within(cardOf("Företagslotsen"));
    expect(lead.getByText("Rådfrågar 2 specialister")).toBeTruthy();
    // The specialists' tiles are a button of their own, apart from the card's link.
    const stack = lead.getByRole("button", {
      name: "Visa specialisterna som Företagslotsen rådfrågar"
    });
    expect(stack.children).toHaveLength(2);
    expect(screen.getByRole("link", { name: "Företagslotsen" }).contains(stack)).toBe(false);
    expect(within(cardOf("Bygglov")).getByText("Specialist åt Företagslotsen")).toBeTruthy();
    expect(within(cardOf("Protokollstöd")).queryByText(/pecialist/)).toBeNull();
    await expectNoAxeViolations(container);
  });

  it("keeps the tiles to a few however many specialists there are, and lists them all on a press", async () => {
    const many = Array.from({ length: 20 }, (_, index) =>
      assistant(`s-${index}`, `Specialist ${String(index + 1).padStart(2, "0")}`)
    );
    showSpace([
      assistant("lead", "Kommunguiden", { specialist_ids: many.map((item) => item.id) }),
      ...many
    ]);
    const stack = within(cardOf("Kommunguiden")).getByRole("button", {
      name: "Visa specialisterna som Kommunguiden rådfrågar"
    });
    expect(stack.children).toHaveLength(6);
    expect(stack.lastElementChild?.textContent).toBe("+15");

    fireEvent.click(stack);
    const list = await screen.findByRole("dialog", {
      name: "Specialister som Kommunguiden rådfrågar"
    });
    const links = within(list).getAllByRole("link");
    expect(links).toHaveLength(20);
    expect(links[19]!.textContent).toBe("Specialist 20");
    expect(links[19]!.getAttribute("href")).toBe("/spaces/space-1/chat?type=assistant&id=s-19");
    await expectNoAxeViolations(list);
  });

  it("counts the leads of a specialist that several assistants consult", () => {
    showSpace([
      assistant("lead", "Företagslotsen", { specialist_ids: ["bygg"] }),
      assistant("guide", "Evenemangsguiden", { specialist_ids: ["bygg"] }),
      assistant("bygg", "Bygglov")
    ]);
    expect(within(cardOf("Bygglov")).getByText("Specialist åt 2 assistenter")).toBeTruthy();
  });

  it("says nothing of specialists a model without tool calling cannot consult, except to an editor", () => {
    const stuck = (permissions: string[]) => [
      assistant("lead", "Tillståndsöversikt", {
        completion_model_id: "plain",
        specialist_ids: ["bygg"],
        permissions
      }),
      assistant("bygg", "Bygglov")
    ];
    showSpace(stuck(["read"]));
    expect(screen.queryByText(/pecialist/)).toBeNull();
    cleanup();

    showSpace(stuck(["read", "edit"]));
    expect(
      within(cardOf("Tillståndsöversikt")).getByText("Specialisterna rådfrågas inte")
    ).toBeTruthy();
    expect(within(cardOf("Bygglov")).queryByText(/Specialist åt/)).toBeNull();
  });

  it("shows the provider's logo with the model's name, and the name alone for an unknown provider", () => {
    state.space = makeSpace({
      assistants: [
        assistant("known", "Bygglov", { completion_model_id: "known" }),
        assistant("unknown", "Miljö", { completion_model_id: "unknown" })
      ],
      overrides: {
        completion_models: [
          { id: "known", name: "gpt-known", nickname: null, org: null, provider_type: "openai" },
          {
            id: "unknown",
            name: "local-model",
            nickname: null,
            org: null,
            provider_type: "inhouse"
          }
        ]
      }
    });
    renderInApp(<AssistantsPage />);
    const token = (card: HTMLElement, model: string) =>
      within(card).getByText(model).closest("li")!;
    const logo = token(cardOf("Bygglov"), "gpt-known").querySelector("img");
    expect(logo?.getAttribute("src")).toBe("/provider-logos/openai.svg");
    // Decoration: the token reads as the model's name.
    expect(logo?.getAttribute("aria-hidden")).toBe("true");
    const bare = token(cardOf("Miljö"), "local-model");
    expect(bare.querySelector("img, svg")).toBeNull();
  });

  it("says the same in a column of the list view", async () => {
    showSpace([
      assistant("lead", "Företagslotsen", { specialist_ids: ["bygg"] }),
      assistant("bygg", "Bygglov")
    ]);
    tap(screen.getByRole("button", { name: "Lista" }));
    const table = await screen.findByRole("table");
    expect(within(table).getByRole("columnheader", { name: "Specialister" })).toBeTruthy();
    const row = (name: string) => within(table).getByRole("link", { name }).closest("tr")!;
    expect(within(row("Företagslotsen")).getByText("Rådfrågar 1 specialist")).toBeTruthy();
    expect(within(row("Bygglov")).getByText("Specialist åt Företagslotsen")).toBeTruthy();
  });
});
