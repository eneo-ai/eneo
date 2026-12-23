// @vitest-environment jsdom
import { act, cleanup, fireEvent, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { expectNoAxeViolations } from "@/test/axe";
import { renderInApp, testQueryClient } from "@/test/render";
import { PromptVersionDialog } from "./prompt-version-dialog";
const api = vi.hoisted(() => ({ GET: vi.fn(), PATCH: vi.fn(), DELETE: vi.fn() }));
vi.mock("@/lib/api/browser", () => ({ browserApi: api }));
vi.mock("@/lib/navigation", () => import("@/test/navigation"));
const own = { id: "user-1", email: "owner@example.se" };
const current = {
  id: "current",
  is_selected: true,
  user: own,
  description: "Current note",
  text: "Current text",
  created_at: "2026-10-30T12:00:00Z"
};
const old = {
  ...current,
  id: "old",
  is_selected: false,
  description: "Old note",
  text: "Old text"
};
const other = {
  ...old,
  id: "other",
  user: { id: "someone", email: "other@example.se" },
  description: "Other note"
};
let versions = [current, old, other];
beforeEach(() => {
  versions = [current, old, other];
  api.GET.mockImplementation(async (path, init) => ({
    data: path.includes("/prompts/{id}")
      ? versions.find((v) => v.id === init.params.path.id)
      : { items: versions },
    response: new Response("{}")
  }));
});
afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});
/** Announced as unavailable, and a press does nothing (the caller asserts what did not happen). */
function pressUnavailable(name: string) {
  const button = screen.getByRole("button", { name });
  expect(button.getAttribute("aria-disabled")).toBe("true");
  fireEvent.click(button);
  return button;
}
/** The text of the elements an element's aria-describedby points at. */
function descriptionOf(element: Element) {
  return (element.getAttribute("aria-describedby") ?? "")
    .split(" ")
    .filter(Boolean)
    .map((id) => document.getElementById(id)?.textContent ?? "")
    .join(" ");
}
function show() {
  const restore = vi.fn();
  renderInApp(
    <PromptVersionDialog
      resource={{ type: "assistant", id: "assistant" }}
      open
      onOpenChange={vi.fn()}
      onUseVersion={restore}
    />
  );
  return restore;
}
it("previews the current version and author, blocks current restore and non-author mutations", async () => {
  const restore = show();
  await screen.findByText("Current text");
  pressUnavailable("Återställ denna version");
  expect(restore).not.toHaveBeenCalled();
  pressUnavailable("Radera prompt");
  expect(screen.queryByRole("button", { name: "Ta bort" })).toBeNull();
  expect(screen.getAllByText(/owner@example.se/).length).toBeGreaterThan(0);
  await expectNoAxeViolations(document.body);
  fireEvent.click(screen.getByRole("button", { name: /Other note/ }));
  await screen.findByText("Old text");
  const edit = pressUnavailable("Redigera beskrivning");
  expect(screen.queryByRole("textbox", { name: "Beskrivning" })).toBeNull();
  const remove = pressUnavailable("Radera prompt");
  expect(screen.queryByRole("button", { name: "Ta bort" })).toBeNull();
  // Each says why, with no second Tab stop wrapped around it.
  expect(descriptionOf(edit)).toBe("Endast författaren av en prompt kan ändra beskrivningen");
  expect(descriptionOf(remove)).toBe("Endast promptens författare kan ta bort versionen.");
  expect(edit.closest('[tabindex="0"]')).toBeNull();
  expect(remove.closest('[tabindex="0"]')).toBeNull();
});
it("keeps a failed description draft for retry, updates preview and confirms historical deletion", async () => {
  api.PATCH.mockRejectedValueOnce(new Error("failed")).mockImplementation(async (_path, init) => {
    versions = versions.map((v) =>
      v.id === "old" ? { ...v, description: init.body.description } : v
    );
    return { data: versions[1], response: new Response("{}") };
  });
  api.DELETE.mockImplementation(async () => {
    versions = versions.filter((v) => v.id !== "old");
    return { data: undefined, response: new Response(null, { status: 204 }) };
  });
  show();
  fireEvent.click(await screen.findByRole("button", { name: /Old note/ }));
  await screen.findByText("Old text");
  fireEvent.click(screen.getByRole("button", { name: "Redigera beskrivning" }));
  fireEvent.change(screen.getByRole("textbox", { name: "Beskrivning" }), {
    target: { value: "Revised note" }
  });
  fireEvent.click(screen.getByRole("button", { name: "Spara ändringar" }));
  await waitFor(() => expect(api.PATCH).toHaveBeenCalledTimes(1));
  expect((screen.getByRole("textbox", { name: "Beskrivning" }) as HTMLTextAreaElement).value).toBe(
    "Revised note"
  );
  fireEvent.click(screen.getByRole("button", { name: "Spara ändringar" }));
  await waitFor(() => expect(api.PATCH).toHaveBeenCalledTimes(2));
  await screen.findAllByText("Revised note");
  fireEvent.click(screen.getByRole("button", { name: "Radera prompt" }));
  expect(api.DELETE).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", { name: "Ta bort" }));
  await waitFor(() =>
    expect(api.DELETE).toHaveBeenCalledWith(
      "/api/v1/prompts/{id}/",
      expect.objectContaining({ params: { path: { id: "old" } } })
    )
  );
});
it("restores typed version metadata through the parent owner", async () => {
  const restore = show();
  fireEvent.click(await screen.findByRole("button", { name: /Old note/ }));
  await screen.findByText("Old text");
  fireEvent.click(screen.getByRole("button", { name: "Återställ denna version" }));
  expect(restore).toHaveBeenCalledWith(
    expect.objectContaining({ id: "old", text: "Old text", created_at: old.created_at })
  );
});

it("clears a historical selection when the parent resource changes", async () => {
  const second = {
    ...current,
    id: "second",
    text: "Second resource prompt",
    description: "Second current marker"
  };
  api.GET.mockImplementation(async (path, init) => ({
    data: path.includes("/prompts/{id}")
      ? init.params.path.id === "second"
        ? second
        : versions.find((v) => v.id === init.params.path.id)
      : { items: init.params.path.id === "second-resource" ? [second] : versions },
    response: new Response("{}")
  }));
  const props = { open: true, onOpenChange: vi.fn(), onUseVersion: vi.fn() };
  const view = renderInApp(
    <PromptVersionDialog {...props} resource={{ type: "assistant", id: "first-resource" }} />
  );
  fireEvent.click(await screen.findByRole("button", { name: /Old note/ }));
  await screen.findByText("Old text");
  view.rerender(
    <PromptVersionDialog {...props} resource={{ type: "assistant", id: "second-resource" }} />
  );
  expect(await screen.findByText("Second resource prompt")).toBeTruthy();
  expect(screen.queryByText("Old text")).toBeNull();
  pressUnavailable("Återställ denna version");
  expect(props.onUseVersion).not.toHaveBeenCalled();
});

it("names the dialog when opened after its parent was mounted closed", async () => {
  const props = {
    resource: { type: "assistant" as const, id: "assistant" },
    onOpenChange: vi.fn(),
    onUseVersion: vi.fn()
  };
  const view = renderInApp(<PromptVersionDialog {...props} open={false} />);
  view.rerender(<PromptVersionDialog {...props} open />);
  await screen.findByText("Current text");
  expect(screen.getByRole("dialog", { name: "Prompthistorik" })).toBeTruthy();
});

it("blocks close immediately when saving starts, before mutation observers render", async () => {
  let finish!: (result: unknown) => void;
  api.PATCH.mockImplementation(
    () =>
      new Promise((resolve) => {
        finish = resolve;
      })
  );
  const onOpenChange = vi.fn();
  renderInApp(
    <PromptVersionDialog
      resource={{ type: "assistant", id: "assistant" }}
      open
      onOpenChange={onOpenChange}
      onUseVersion={vi.fn()}
    />
  );
  fireEvent.click(await screen.findByRole("button", { name: /Old note/ }));
  await screen.findByText("Old text");
  fireEvent.click(screen.getByRole("button", { name: "Redigera beskrivning" }));
  fireEvent.change(screen.getByRole("textbox", { name: "Beskrivning" }), {
    target: { value: "Saving note" }
  });
  fireEvent.click(screen.getByRole("button", { name: "Spara ändringar" }));
  fireEvent.click(screen.getByRole("button", { name: "Stäng" }));
  await waitFor(() => expect(api.PATCH).toHaveBeenCalled());
  try {
    expect(onOpenChange).not.toHaveBeenCalled();
    expect(screen.queryByRole("alertdialog")).toBeNull();
  } finally {
    finish({ data: { ...old, description: "Saving note" }, response: new Response("{}") });
  }
});

it.each(["current changes", "target disappears"])(
  "keeps the description action target when %s",
  async (change) => {
    const queryClient = testQueryClient();
    api.PATCH.mockRejectedValue(new Error("Version unavailable"));
    renderInApp(
      <PromptVersionDialog
        resource={{ type: "assistant", id: "assistant" }}
        open
        onOpenChange={vi.fn()}
        onUseVersion={vi.fn()}
      />,
      { queryClient }
    );
    await screen.findByText("Current text");
    const target = change === "current changes" ? current : old;
    if (target === old) {
      fireEvent.click(screen.getByRole("button", { name: /Old note/ }));
      await screen.findByText("Old text");
    }
    fireEvent.click(screen.getByRole("button", { name: "Redigera beskrivning" }));
    fireEvent.change(screen.getByRole("textbox", { name: "Beskrivning" }), {
      target: { value: "Target draft" }
    });
    api.GET.mockClear();
    act(() =>
      queryClient.setQueryData(
        ["assistant", "assistant", "prompts"],
        change === "current changes"
          ? [
              { ...current, is_selected: false },
              { ...old, is_selected: true }
            ]
          : [current]
      )
    );
    await waitFor(() =>
      expect(api.GET).toHaveBeenCalledWith(
        "/api/v1/prompts/{id}/",
        expect.objectContaining({
          params: { path: { id: change === "current changes" ? old.id : current.id } }
        })
      )
    );
    fireEvent.click(screen.getByRole("button", { name: "Spara ändringar" }));
    await waitFor(() =>
      expect(api.PATCH).toHaveBeenCalledWith(
        "/api/v1/prompts/{id}/",
        expect.objectContaining({
          params: { path: { id: target.id } },
          body: { description: "Target draft" }
        })
      )
    );
    expect(
      (screen.getByRole("textbox", { name: "Beskrivning" }) as HTMLTextAreaElement).value
    ).toBe("Target draft");
  }
);
