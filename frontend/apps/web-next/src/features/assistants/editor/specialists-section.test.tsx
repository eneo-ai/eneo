// @vitest-environment jsdom
import { act, cleanup, fireEvent, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { expectNoAxeViolations } from "@/test/axe";
import { renderInApp } from "@/test/render";
import { makeSpace } from "@/features/spaces/testing/space-fixture";
import { SpecialistsSection } from "./specialists-section";

const save = vi.hoisted(() => vi.fn().mockResolvedValue({}));
const announce = vi.hoisted(() => vi.fn());
const spaceAssistants = vi.hoisted(() => ({
  current: [] as { id: string; name: string; published?: boolean; completion_model_id?: string }[]
}));
const BASE_ASSISTANTS = [
  { id: "parent", name: "Samordnaren" },
  { id: "legal", name: "Juridik" }
];
vi.mock("./use-assistant", () => ({
  useUpdateAssistant: () => ({ mutateAsync: save })
}));
vi.mock("@astryxdesign/core/hooks", async (importOriginal) => ({
  ...(await importOriginal<object>()),
  useAnnounce: () => announce
}));
vi.mock("@/features/spaces/use-space", () => ({
  useSpace: () => ({
    space: makeSpace({
      assistants: spaceAssistants.current,
      overrides: {
        completion_models: [
          { id: "tools", name: "tools", can_access: true, supports_tool_calling: true }
        ]
      }
    })
  })
}));
beforeEach(() => {
  spaceAssistants.current = BASE_ASSISTANTS;
});
afterEach(() => {
  cleanup();
  save.mockClear();
  announce.mockClear();
});
const existing = [
  { id: "it", handle: "IT", default_description: "IT-policy", user_description: "Gamla rollen" }
];

async function choose(name: string) {
  const picker = screen.getByRole("button", { name: "Specialister" });
  fireEvent.click(picker);
  const search = await screen.findByRole("combobox");
  await waitFor(() => expect(document.activeElement).toBe(search));
  expect(screen.queryByRole("option", { name: "Samordnaren" })).toBeNull();
  fireEvent.click(await screen.findByRole("option", { name }));
  await waitFor(() => expect(picker.getAttribute("aria-expanded")).toBe("false"));
}

it("keeps existing assignments when adding a specialist and editing its routing description", async () => {
  const { container } = renderInApp(
    <SpecialistsSection
      assistant={{
        id: "parent",
        name: "Samordnaren",
        permissions: ["edit"],
        specialists: existing
      }}
      supportsTools
    />
  );
  expect(screen.getByText("Gamla rollen")).toBeTruthy();
  await choose("Juridik");
  fireEvent.click(screen.getByRole("button", { name: "Lägg till specialist" }));
  expect(save).not.toHaveBeenCalled();
  const field = screen.getByRole("textbox", { name: /Vad den ska rådfrågas om/ });
  fireEvent.change(field, { target: { value: "Avtal" } });
  await expectNoAxeViolations(container);
  fireEvent.click(screen.getByRole("button", { name: "Lägg till specialist" }));
  await waitFor(() =>
    expect(save).toHaveBeenCalledWith({
      specialists: [
        { id: "it", user_description: "Gamla rollen" },
        { id: "legal", user_description: "Avtal" }
      ]
    })
  );
  await waitFor(() => expect(screen.queryByRole("textbox")).toBeNull());
  await choose("IT");
  const role = screen.getByRole("textbox", { name: /Vad den ska rådfrågas om/ });
  fireEvent.change(role, { target: { value: "" } });
  fireEvent.click(screen.getByRole("button", { name: "Spara" }));
  await waitFor(() =>
    expect(save).toHaveBeenCalledWith({ specialists: [{ id: "it", user_description: null }] })
  );
  await waitFor(() => expect(screen.queryByRole("textbox")).toBeNull());
  await choose("IT");
  fireEvent.click(screen.getByRole("button", { name: "Ta bort specialist" }));
  await waitFor(() => expect(save).toHaveBeenCalledWith({ specialists: [] }));
});

it.each([
  { label: "Spara", focus: "button" },
  { label: "Ta bort specialist", focus: "button" },
  { label: "Spara", focus: "textbox" }
])(
  "keeps focus on the $focus and accepts one edit while $label is pending",
  async ({ label, focus }) => {
    const request = Promise.withResolvers<object>();
    save.mockReturnValueOnce(request.promise);
    renderInApp(
      <SpecialistsSection
        assistant={{
          id: "parent",
          name: "Samordnaren",
          permissions: ["edit"],
          specialists: existing
        }}
        supportsTools
      />
    );
    await choose("IT");
    const button = screen.getByRole("button", { name: label });
    const other = screen.getByRole("button", {
      name: label === "Spara" ? "Ta bort specialist" : "Spara"
    });
    const role = screen.getByRole("textbox");
    const origin = focus === "textbox" ? role : button;
    origin.focus();
    fireEvent.click(button);
    expect(button.getAttribute("aria-busy")).toBe("true");
    expect(button.hasAttribute("disabled")).toBe(false);
    expect(role).toHaveProperty("readOnly", true);
    expect(document.activeElement).toBe(origin);
    fireEvent.click(button);
    fireEvent.click(other);
    expect(save).toHaveBeenCalledTimes(1);
    await act(async () => request.resolve({}));
    expect(document.activeElement).toBe(screen.getByRole("button", { name: "Specialister" }));
  }
);

it("shows a reader the configured specialists without editing controls", () => {
  renderInApp(
    <SpecialistsSection
      assistant={{
        id: "parent",
        name: "Samordnaren",
        permissions: ["read"],
        specialists: existing
      }}
      supportsTools
    />
  );
  expect(screen.getByText("Gamla rollen")).toBeTruthy();
  expect(screen.queryByRole("button", { name: "Specialister" })).toBeNull();
});

it("marks draft specialists and says what viewers miss once the assistant is published", async () => {
  spaceAssistants.current = [
    { id: "parent", name: "Samordnaren", published: true, completion_model_id: "tools" },
    { id: "it", name: "IT", published: false },
    { id: "legal", name: "Juridik", published: true, completion_model_id: "tools" },
    { id: "hr", name: "HR", published: false }
  ];
  const specialists = [
    ...existing,
    { id: "legal", handle: "Juridik", default_description: "Avtal", user_description: null }
  ];
  const { container, rerender } = renderInApp(
    <SpecialistsSection
      assistant={{ id: "parent", name: "Samordnaren", permissions: ["edit"], specialists }}
      supportsTools
    />
  );

  expect(screen.getAllByText("Utkast")).toHaveLength(1);
  const notice = "Specialister som är utkast rådfrågas inte när visare frågar: IT.";
  expect(screen.getByText(notice)).toBeTruthy();
  // Shown on arrival, so not announced: it is the page's lasting state.
  expect(announce).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", { name: "Specialister" }));
  expect(await screen.findByRole("option", { name: "HR (utkast)" })).toBeTruthy();
  await expectNoAxeViolations(container);

  rerender(
    <SpecialistsSection
      assistant={{
        id: "parent",
        name: "Samordnaren",
        permissions: ["edit"],
        specialists: existing
      }}
      supportsTools
    />
  );
  const refused =
    "Visare kan inte ställa frågor till Samordnaren förrän minst en specialist är publicerad och har en modell som är tillgänglig i ytan.";
  expect(screen.getByText(refused)).toBeTruthy();
  expect(announce).toHaveBeenCalledWith(refused);
});

it("keeps quiet about drafts while the assistant does not consult or is a draft itself", async () => {
  spaceAssistants.current = [
    { id: "parent", name: "Samordnaren", published: false, completion_model_id: "tools" },
    { id: "it", name: "IT", published: false }
  ];
  const { rerender } = renderInApp(
    <SpecialistsSection
      assistant={{
        id: "parent",
        name: "Samordnaren",
        permissions: ["edit"],
        specialists: existing
      }}
      supportsTools
    />
  );
  expect(screen.getByText("Utkast")).toBeTruthy();
  expect(screen.queryByText(/Visare/)).toBeNull();

  spaceAssistants.current = [
    { id: "parent", name: "Samordnaren", published: true, completion_model_id: "tools" },
    { id: "it", name: "IT", published: false }
  ];
  rerender(
    <SpecialistsSection
      assistant={{
        id: "parent",
        name: "Samordnaren",
        permissions: ["edit"],
        specialists: existing
      }}
      supportsTools={false}
    />
  );
  expect(screen.queryByText(/Visare/)).toBeNull();
  expect(screen.queryByText("Utkast")).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Specialister" }));
  expect(await screen.findByRole("option", { name: "IT" })).toBeTruthy();
});
