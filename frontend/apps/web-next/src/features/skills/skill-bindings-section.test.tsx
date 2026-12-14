// @vitest-environment jsdom
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const get = vi.hoisted(() => vi.fn());
vi.mock("@/lib/navigation", () => import("@/test/navigation"));
vi.mock("@/lib/api/browser", () => ({ browserApi: { GET: get } }));
vi.mock("@/features/spaces/use-space", () => ({
  useSpace: () => ({ space: { id: "space", organization: false }, can: () => false })
}));
vi.mock("use-intl", () => ({ useTranslations: () => (key: string) => key }));

import { SkillBindingsEditor, SkillBindingsSection } from "./skill-bindings-section";

const ok = (data: unknown) =>
  Promise.resolve({ data, response: new Response("{}", { status: 200 }) });
const summary = (id: string, position: number) => ({
  skill_id: id,
  skill_revision_id: `revision-${id}`,
  attachable_revision_id: `revision-${id}`,
  attachable_revision_number: 1,
  revision_number: 1,
  display_name: `Skill ${id}`,
  description: `Description ${id}`,
  slug: id,
  source: "space" as const,
  position,
  is_active: true,
  execution_blocked: false,
  activation_mode: "always" as const,
  content_digest: "digest"
});

beforeEach(() => {
  get.mockReset();
});
afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

function show(resource: "assistant" | "app", save: (bindings: unknown) => Promise<unknown>) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <SkillBindingsSection resource={resource} resourceId="resource" canEdit save={save} />
    </QueryClientProvider>
  );
}

function published(id: string, version = 1) {
  const skill = {
    id,
    revision_id: `${id}-v${version}`,
    revision_number: version,
    display_name: `Skill ${id}`,
    description: `Description ${id}`,
    execution_blocked: false
  };
  return {
    ...skill,
    revision: {
      ...skill,
      skill_id: id,
      id: skill.revision_id,
      instructions: `Instructions for ${skill.revision_id}`
    }
  };
}

function mockPicker(read: (id: string) => Promise<unknown>) {
  get.mockImplementation((path: string, options: { params: { path: { skill_id: string } } }) => {
    if (path.endsWith("/apps/{app_id}/skills/")) return ok([]);
    if (path === "/api/v1/skills/catalogue/")
      return ok({ items: [published("A"), published("B")], next_cursor: null });
    if (path === "/api/v1/spaces/{space_id}/skills/") return ok({ items: [], next_cursor: null });
    if (path === "/api/v1/skills/catalogue/{skill_id}/") return read(options.params.path.skill_id);
    throw new Error(`Unexpected path: ${path}`);
  });
}

describe("resource Skill bindings", () => {
  it("ignores an earlier preview after cancel and saves the skill actually reviewed", async () => {
    let finish!: () => void;
    mockPicker((id) => {
      if (id === "B") return ok(published(id));
      return new Promise((resolve) => {
        finish = () => resolve(ok(published(id)));
      });
    });
    const save = vi.fn().mockResolvedValue({});
    show("app", save);
    fireEvent.click(await screen.findByRole("button", { name: "skills_add_existing" }));
    fireEvent.click(await screen.findByRole("button", { name: /Skill A/ }));
    fireEvent.click(screen.getByRole("button", { name: "cancel" }));
    fireEvent.click(await screen.findByRole("button", { name: /Skill B/ }));
    await screen.findByText("Instructions for B-v1");
    await act(async () => finish());
    expect(screen.getByText("Instructions for B-v1")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "skills_add_to_draft" }));
    fireEvent.click(screen.getByRole("button", { name: "skills_bindings_save" }));
    await waitFor(() =>
      expect(save).toHaveBeenCalledWith([{ skill_id: "B", skill_revision_id: "B-v1" }])
    );
  });

  it("requires another review when the published version changes, even twice", async () => {
    let version = 2;
    mockPicker((id) => ok(published(id, version)));
    const save = vi.fn().mockResolvedValue({});
    show("app", save);
    fireEvent.click(await screen.findByRole("button", { name: "skills_add_existing" }));
    fireEvent.click(await screen.findByRole("button", { name: /Skill A/ }));
    await screen.findByText("skills_preview_changed");
    expect(screen.queryByRole("button", { name: "skills_add_to_draft" })).toBeNull();
    version = 3;
    fireEvent.click(screen.getByRole("button", { name: "skills_review_latest" }));
    fireEvent.click(await screen.findByRole("button", { name: "skills_review_latest" }));
    await screen.findByText("Instructions for A-v3");
    expect(document.activeElement).toBe(
      screen.getByRole("heading", { name: "skills_preview_title" })
    );
    expect(save).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "skills_add_to_draft" }));
    expect(screen.queryByText("skills_newer_revision_available")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "skills_bindings_save" }));
    await waitFor(() =>
      expect(save).toHaveBeenCalledWith([{ skill_id: "A", skill_revision_id: "A-v3" }])
    );
  });

  it.each(["app", "assistant"] as const)(
    "moves focus after detaching in the %s draft",
    async (resource) => {
      const bindings = [summary("a", 1), summary("b", 2)];
      get.mockImplementation(() => ok(resource === "app" ? bindings : { bindings, runtime: null }));
      const save = vi.fn();
      show(resource, save);
      const [first, second] = await screen.findAllByRole("button", {
        name: `skills_detach_from_${resource}`
      });
      first!.focus();
      fireEvent.click(first!);
      await waitFor(() => expect(document.activeElement).toBe(second));
      fireEvent.click(second!);
      await waitFor(() =>
        expect(document.activeElement).toBe(
          screen.getByRole("button", { name: "skills_add_existing" })
        )
      );
      expect(save).not.toHaveBeenCalled();
      fireEvent.click(screen.getByRole("button", { name: "discard_changes" }));
      expect(screen.getByText("Skill a")).toBeTruthy();
      expect(screen.getByText("Skill b")).toBeTruthy();
    }
  );

  it("keeps keyboard focus and announces the position at both ends of a move", async () => {
    get.mockImplementation(() => ok([summary("a", 1), summary("b", 2)]));
    show("app", vi.fn());
    const down = (await screen.findAllByRole("button", { name: "skills_move_down_aria" }))[0]!;
    down.focus();
    fireEvent.click(down);
    await waitFor(() => expect(document.activeElement).toBe(down));
    expect(down.getAttribute("aria-disabled")).toBe("true");
    expect(screen.getByText("skills_moved_to_position").getAttribute("role")).toBe("status");
    fireEvent.click(down);
    expect(screen.getAllByRole("listitem")[1]?.textContent).toContain("Skill a");
    const up = screen.getAllByRole("button", { name: "skills_move_up_aria" })[1]!;
    up.focus();
    fireEvent.click(up);
    await waitFor(() => expect(document.activeElement).toBe(up));
    expect(up.getAttribute("aria-disabled")).toBe("true");
    expect(screen.getAllByRole("listitem")[0]?.textContent).toContain("Skill a");
  });

  it("keeps saved order and activation mode until the assistant editor saves", async () => {
    get.mockImplementation(() =>
      ok({
        bindings: [summary("b", 2), summary("a", 1)],
        runtime: {
          fallback_reason: null,
          effective_mode: "selective",
          skill_context_tokens: 10,
          skill_context_token_limit: 100
        }
      })
    );
    const save = vi.fn().mockResolvedValue({});
    show("assistant", save);
    const list = await screen.findByRole("list", { name: "skills_binding_order_label" });
    expect(within(list).getAllByRole("listitem")[0]?.textContent).toContain("Skill a");
    expect(save).not.toHaveBeenCalled();
    fireEvent.change(screen.getAllByLabelText("skills_activation_mode_label")[0]!, {
      target: { value: "on_demand" }
    });
    fireEvent.click(screen.getAllByRole("button", { name: "skills_move_down_aria" })[0]!);
    expect(save).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "skills_bindings_save" }));
    await waitFor(() =>
      expect(save).toHaveBeenCalledWith([
        { skill_id: "b", skill_revision_id: "revision-b", activation_mode: "always" },
        { skill_id: "a", skill_revision_id: "revision-a", activation_mode: "on_demand" }
      ])
    );
  });

  it("preserves edits made while an earlier draft is saving", async () => {
    get.mockImplementation(() =>
      ok({
        bindings: [summary("a", 1), summary("b", 2)],
        runtime: { fallback_reason: null, effective_mode: "selective" }
      })
    );
    let finish!: () => void;
    const save = vi
      .fn()
      .mockImplementationOnce(
        () =>
          new Promise<void>((resolve) => {
            finish = resolve;
          })
      )
      .mockResolvedValue({});
    show("assistant", save);
    const modes = await screen.findAllByLabelText("skills_activation_mode_label");
    fireEvent.change(modes[0]!, { target: { value: "on_demand" } });
    fireEvent.click(screen.getByRole("button", { name: "skills_bindings_save" }));
    await waitFor(() => expect(save).toHaveBeenCalledTimes(1));
    fireEvent.click(screen.getAllByRole("button", { name: "skills_move_down_aria" })[0]!);
    await act(async () => {
      finish();
    });
    fireEvent.click(await screen.findByRole("button", { name: "skills_bindings_save" }));
    await waitFor(() =>
      expect(save).toHaveBeenLastCalledWith([
        { skill_id: "b", skill_revision_id: "revision-b", activation_mode: "always" },
        { skill_id: "a", skill_revision_id: "revision-a", activation_mode: "on_demand" }
      ])
    );
  });

  it("previews the exact published version before adding it to an app", async () => {
    get.mockImplementation((path: string) => {
      if (typeof path !== "string") return ok([]);
      if (path.endsWith("/apps/{app_id}/skills/")) return ok([]);
      if (path === "/api/v1/skills/catalogue/")
        return ok({
          items: [
            {
              id: "skill",
              revision_id: "revision",
              revision_number: 3,
              display_name: "Published Skill",
              description: "Use this skill",
              slug: "published",
              execution_blocked: false
            }
          ],
          next_cursor: null
        });
      if (path === "/api/v1/spaces/{space_id}/skills/") return ok({ items: [], next_cursor: null });
      if (path === "/api/v1/skills/catalogue/{skill_id}/")
        return ok({
          id: "skill",
          revision: {
            id: "revision",
            skill_id: "skill",
            revision_number: 3,
            display_name: "Published Skill",
            description: "Use this skill",
            instructions: "Exact instructions"
          }
        });
      throw new Error(`Unexpected path: ${path}`);
    });
    const save = vi.fn().mockResolvedValue({});
    show("app", save);
    fireEvent.click(await screen.findByRole("button", { name: "skills_add_existing" }));
    fireEvent.click(await screen.findByRole("button", { name: /Published Skill/ }));
    expect(await screen.findByText("Exact instructions")).toBeTruthy();
    expect(save).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "skills_add_to_draft" }));
    fireEvent.click(screen.getByRole("button", { name: "skills_bindings_save" }));
    await waitFor(() =>
      expect(save).toHaveBeenCalledWith([{ skill_id: "skill", skill_revision_id: "revision" }])
    );
  });

  it("keeps the draft after a rejected save", async () => {
    get.mockImplementation(() =>
      ok({
        bindings: [summary("a", 1)],
        runtime: {
          fallback_reason: null,
          effective_mode: "selective",
          skill_context_tokens: 10,
          skill_context_token_limit: 100
        }
      })
    );
    const save = vi.fn().mockRejectedValue(new Error("Denied"));
    show("assistant", save);
    fireEvent.change(await screen.findByLabelText("skills_activation_mode_label"), {
      target: { value: "on_demand" }
    });
    fireEvent.click(screen.getByRole("button", { name: "skills_bindings_save" }));
    await waitFor(() => expect(save).toHaveBeenCalledTimes(1));
    expect((screen.getByLabelText("skills_activation_mode_label") as HTMLSelectElement).value).toBe(
      "on_demand"
    );
    expect(
      screen.getByRole("button", { name: "skills_bindings_save" }).hasAttribute("disabled")
    ).toBe(false);
  });

  it("keeps Save focused and exposes when there is nothing to save or discard", async () => {
    get.mockImplementation(() =>
      ok({
        bindings: [summary("a", 1)],
        runtime: {
          fallback_reason: null,
          effective_mode: "selective",
          skill_context_tokens: 10,
          skill_context_token_limit: 100
        }
      })
    );
    let resolve: (value: unknown) => void = () => {};
    const save = vi.fn(
      () =>
        new Promise((done) => {
          resolve = done;
        })
    );
    show("assistant", save);
    const saveButton = await screen.findByRole("button", { name: "skills_bindings_save" });
    const discard = screen.getByRole("button", { name: "discard_changes" });

    expect(saveButton.getAttribute("aria-disabled")).toBe("true");
    expect(saveButton.getAttribute("aria-describedby")).toBe(
      screen.getByText("form_nothing_to_save").id
    );
    expect(discard.getAttribute("aria-disabled")).toBe("true");
    expect(screen.queryByRole("button", { name: "skills_move_down_aria" })).toBeNull();
    fireEvent.click(saveButton);
    fireEvent.click(discard);
    expect(save).not.toHaveBeenCalled();

    const mode = screen.getByLabelText("skills_activation_mode_label");
    fireEvent.change(mode, { target: { value: "on_demand" } });
    expect(saveButton.hasAttribute("aria-disabled")).toBe(false);
    expect(discard.hasAttribute("aria-disabled")).toBe(false);
    saveButton.focus();
    fireEvent.click(saveButton);
    const busy = await screen.findByRole("button", { name: "saving" });
    expect(busy).toBe(saveButton);
    expect(busy.getAttribute("aria-busy")).toBe("true");
    expect(busy.hasAttribute("disabled")).toBe(false);
    expect(document.activeElement).toBe(busy);
    fireEvent.click(busy);
    expect(save).toHaveBeenCalledTimes(1);

    resolve({});
    expect(await screen.findByText("skills_bindings_saved")).toBeTruthy();
    expect(document.activeElement).toBe(saveButton);
  });

  it("does not restore a discarded edit when an old upgrade finishes", async () => {
    let finish!: () => void;
    get.mockImplementation((path: string) => {
      if (path.includes("/revisions/"))
        return new Promise((resolve) => {
          finish = () =>
            resolve(
              ok({
                id: "revision-a2",
                skill_id: "a",
                revision_number: 2,
                display_name: "Newer",
                instructions: "New instructions"
              })
            );
        });
      return ok({
        bindings: [
          {
            ...summary("a", 1),
            attachable_revision_id: "revision-a2",
            attachable_revision_number: 2
          }
        ],
        runtime: { fallback_reason: null, effective_mode: "selective" }
      });
    });
    show("assistant", vi.fn());
    const mode = await screen.findByLabelText("skills_activation_mode_label");
    fireEvent.change(mode, { target: { value: "on_demand" } });
    fireEvent.click(screen.getByRole("button", { name: "skills_review_latest_aria" }));
    const apply = screen.getByRole("button", { name: "skills_apply_revision_to_draft" });
    expect(apply.getAttribute("aria-disabled")).toBe("true");
    fireEvent.click(apply);
    expect(screen.getByRole("dialog")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "cancel" }));
    fireEvent.click(screen.getByRole("button", { name: "discard_changes" }));
    await act(async () => finish());
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(screen.queryByText("Newer")).toBeNull();
    expect(
      screen.getByRole("button", { name: "skills_bindings_save" }).getAttribute("aria-disabled")
    ).toBe("true");
  });

  it("reviews a republished upgrade before changing the binding, retaining activation and order", async () => {
    const saved = [
      {
        ...summary("A", 1),
        source: "organization",
        activation_mode: "on_demand",
        attachable_revision_id: "A-v2",
        attachable_revision_number: 2
      },
      summary("B", 2)
    ];
    get.mockImplementation((path: string) =>
      path.includes("/catalogue/")
        ? ok(published("A", 3))
        : ok({ bindings: saved, runtime: { fallback_reason: null } })
    );
    const save = vi.fn().mockResolvedValue({});
    show("assistant", save);
    const start = await screen.findByRole("button", { name: "skills_review_latest_aria" });
    start.focus();
    fireEvent.click(start);
    await screen.findByText("skills_preview_changed");
    fireEvent.click(screen.getByRole("button", { name: "skills_review_latest" }));
    await screen.findByText("Instructions for A-v3");
    expect(save).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "skills_apply_revision_to_draft" }));
    const submit = screen.getByRole("button", { name: "skills_bindings_save" });
    await waitFor(() => expect(document.activeElement).toBe(submit));
    expect(save).not.toHaveBeenCalled();
    fireEvent.click(submit);
    await waitFor(() =>
      expect(save).toHaveBeenCalledWith([
        { skill_id: "A", skill_revision_id: "A-v3", activation_mode: "on_demand" },
        { skill_id: "B", skill_revision_id: "revision-B", activation_mode: "always" }
      ])
    );
  });

  it("keeps focus on Discard after it discards the draft", async () => {
    get.mockImplementation(() =>
      ok({
        bindings: [summary("a", 1)],
        runtime: {
          fallback_reason: null,
          effective_mode: "selective",
          skill_context_tokens: 10,
          skill_context_token_limit: 100
        }
      })
    );
    show("assistant", vi.fn());
    const mode = await screen.findByLabelText("skills_activation_mode_label");
    fireEvent.change(mode, { target: { value: "on_demand" } });
    const discard = screen.getByRole("button", { name: "discard_changes" });
    discard.focus();

    fireEvent.click(discard);

    expect((screen.getByLabelText("skills_activation_mode_label") as HTMLSelectElement).value).toBe(
      "always"
    );
    expect(discard.hasAttribute("disabled")).toBe(false);
    expect(document.activeElement).toBe(discard);
    expect(screen.getByText("form_changes_discarded")).toBeTruthy();
  });

  it("edits Personal Chat bindings inside the policy draft without saving separately", async () => {
    const onChange = vi.fn();
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={client}>
        <SkillBindingsEditor
          resource="personal_chat"
          spaceId="organization"
          organizationSpace
          canEdit
          canCreate={false}
          bindings={[{ skill_id: "a", skill_revision_id: "revision-a", activation_mode: "always" }]}
          summaries={[summary("a", 0)]}
          onChange={onChange}
          selectiveActivationEnabled
        />
      </QueryClientProvider>
    );
    fireEvent.change(screen.getByLabelText("skills_activation_mode_label"), {
      target: { value: "on_demand" }
    });
    expect(onChange).toHaveBeenCalledWith([
      { skill_id: "a", skill_revision_id: "revision-a", activation_mode: "on_demand" }
    ]);
    expect(screen.queryByRole("button", { name: "skills_bindings_save" })).toBeNull();
    expect(get).not.toHaveBeenCalled();
  });
});
