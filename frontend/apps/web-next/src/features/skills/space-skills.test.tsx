// @vitest-environment jsdom
import { pushUrl, replaceUrl } from "@/test/navigation";
import { replaceInstructionText } from "@/test/skill-instructions";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const get = vi.hoisted(() => vi.fn());
const post = vi.hoisted(() => vi.fn());
const patch = vi.hoisted(() => vi.fn());
const remove = vi.hoisted(() => vi.fn());
const personal = vi.hoisted(() => ({ active: false }));
const push = vi.hoisted(() => vi.fn());
const back = vi.hoisted(() => vi.fn());
vi.mock("@/lib/api/browser", () => ({
  browserApi: { GET: get, POST: post, PATCH: patch, DELETE: remove }
}));
vi.mock("@/features/spaces/use-space", () => ({
  useSpace: () => ({
    space: {
      id: "space-1",
      personal: personal.active,
      skill_permissions: ["read", "create", "edit", "delete"]
    },
    routeId: personal.active ? "personal" : "space-1",
    can: () => true
  })
}));
vi.mock("@/lib/navigation", async () => ({
  ...(await import("@/test/navigation")),
  useRouter: () => ({ push, back })
}));
vi.mock("use-intl", () => ({
  useTranslations: () => (key: string) => key,
  useLocale: () => "en"
}));

import { SpaceSkillsPage } from "./space-skills-page";
import { SpaceSkillNewPage } from "./space-skill-new-page";
import { SpaceSkillDetailPage } from "./space-skill-detail-page";

const ok = (data: unknown) =>
  Promise.resolve({ data, response: new Response("{}", { status: 200 }) });
const revision = {
  id: "rev-2",
  skill_id: "skill-1",
  revision_number: 2,
  display_name: "Reports",
  description: "Find reports",
  instructions: "Search",
  created_at: "2026-09-01T12:00:00Z"
};
const older = { ...revision, id: "rev-1", revision_number: 1, instructions: "Browse" };
const skill = {
  id: "skill-1",
  space_id: "space-1",
  slug: "reports",
  is_active: true,
  display_name: "Reports",
  description: "Find reports",
  current_revision_id: "rev-2",
  current_revision_number: 2,
  updated_at: "2026-09-01T12:00:00Z",
  current_revision: revision
};

beforeEach(() => {
  get.mockImplementation((path: string) => {
    if (path === "/api/v1/spaces/{space_id}/skills/")
      return ok({ items: [skill], next_cursor: null });
    if (path === "/api/v1/spaces/{space_id}/skills/{skill_id}/") return ok(skill);
    if (path.endsWith("/revisions/")) return ok({ items: [revision, older], next_cursor: null });
    if (path.endsWith("/revisions/{revision_id}/")) return ok(older);
    return ok({});
  });
  post.mockImplementation(() => ok(skill));
  patch.mockImplementation(() => ok({ ...skill, is_active: false }));
  remove.mockImplementation(() => ok(undefined));
});
afterEach(() => {
  cleanup();
  personal.active = false;
  vi.clearAllMocks();
});

function show(node: React.ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(<QueryClientProvider client={client}>{node}</QueryClientProvider>);
  return client;
}

describe("space Skills", () => {
  async function openRemoval() {
    const trigger = await screen.findByRole("button", { name: "ui_more_actions_for" });
    trigger.focus();
    fireEvent.click(trigger);
    const item = await screen.findByRole("menuitem", { name: "organization_skills_remove_action" });
    await waitFor(() => expect(document.activeElement).toBe(item));
    fireEvent.click(item);
  }

  it("loads a bounded catalogue page, searches with q and confirms deletion", async () => {
    show(<SpaceSkillsPage />);
    await screen.findByText("Reports");
    // Named like the page heading (translation keys stand in for the text here).
    expect(screen.getByRole("table", { name: "skills" })).toBeTruthy();
    expect(get).toHaveBeenCalledWith(
      "/api/v1/spaces/{space_id}/skills/",
      expect.objectContaining({
        params: {
          path: { space_id: "space-1" },
          query: { limit: 25, cursor: undefined, q: undefined }
        }
      })
    );
    fireEvent.change(screen.getByRole("searchbox"), { target: { value: "reports" } });
    await waitFor(() =>
      expect(get).toHaveBeenCalledWith("/api/v1/spaces/{space_id}/skills/", {
        signal: expect.anything(),
        params: {
          path: { space_id: "space-1" },
          query: { limit: 25, cursor: undefined, q: "reports" }
        }
      })
    );
    await screen.findByText("Reports");
    await openRemoval();
    expect(remove).not.toHaveBeenCalled();
    fireEvent.click(
      within(screen.getByRole("alertdialog")).getByRole("button", { name: "delete" })
    );
    await waitFor(() =>
      expect(remove).toHaveBeenCalledWith("/api/v1/spaces/{space_id}/skills/{skill_id}/", {
        params: { path: { space_id: "space-1", skill_id: "skill-1" } }
      })
    );
  });

  it("offers one create action: docked with a list, only the empty state's without", async () => {
    show(<SpaceSkillsPage />);
    await screen.findByText("Reports");
    expect(
      within(screen.getByRole("group", { name: "space_skills_actions" })).getByRole("link", {
        name: "skills_library_create"
      })
    ).toBeTruthy();
    cleanup();

    get.mockImplementation(() => ok({ items: [], next_cursor: null }));
    show(<SpaceSkillsPage />);
    await screen.findByRole("link", { name: "skills_library_create_first" });
    expect(screen.queryByRole("link", { name: "skills_library_create" })).toBeNull();
  });

  it("moves focus to the heading when the deleted skill's row goes away", async () => {
    remove.mockImplementation(() => {
      get.mockImplementation(() => ok({ items: [], next_cursor: null }));
      return ok(undefined);
    });
    show(<SpaceSkillsPage />);
    await openRemoval();
    fireEvent.click(
      within(screen.getByRole("alertdialog")).getByRole("button", { name: "delete" })
    );

    await screen.findByRole("heading", { level: 2, name: "skills_library_empty_title" });
    await waitFor(() =>
      expect(document.activeElement).toBe(screen.getByRole("heading", { level: 1, name: "skills" }))
    );
    expect(screen.getByText("skills_library_deleted_success").getAttribute("role")).toBe("status");
  });

  it("keeps focus on a busy delete and deletes once", async () => {
    remove.mockReturnValue(new Promise(() => {}));
    show(<SpaceSkillsPage />);
    await openRemoval();
    const dialog = screen.getByRole("alertdialog");
    const confirm = within(dialog).getByRole("button", { name: "delete" });
    confirm.focus();

    fireEvent.click(confirm);

    const busy = await within(dialog).findByRole("button", { name: "skills_library_deleting" });
    expect(busy).toBe(confirm);
    expect(busy.getAttribute("aria-busy")).toBe("true");
    expect(busy.hasAttribute("disabled")).toBe(false);
    expect(document.activeElement).toBe(busy);
    fireEvent.click(busy);
    expect(remove).toHaveBeenCalledTimes(1);
  });

  it("keeps a failed delete's error in the dialog", async () => {
    remove.mockImplementation(() => Promise.reject(new Error("offline")));
    show(<SpaceSkillsPage />);
    await openRemoval();
    const dialog = screen.getByRole("alertdialog");
    fireEvent.click(within(dialog).getByRole("button", { name: "delete" }));
    const alert = await within(dialog).findByRole("alert");
    expect(within(alert).getAllByText("request_failed").length).toBeGreaterThan(0);
  });

  it("focuses an empty instruction editor and associates its field problem", async () => {
    show(<SpaceSkillNewPage />);
    fireEvent.change(screen.getByLabelText("skills_display_name_label"), {
      target: { value: "Reports" }
    });
    fireEvent.change(screen.getByLabelText("skills_description_label"), {
      target: { value: "Find reports" }
    });
    fireEvent.click(screen.getByRole("button", { name: "skills_create_action" }));
    const editor = screen.getByLabelText("skills_instructions_label");
    expect(document.activeElement).toBe(editor);
    expect(editor.getAttribute("aria-invalid")).toBe("true");
    const problemId = `${editor.id}-problem`;
    expect(document.getElementById(problemId)?.textContent).toContain("required_field");
    expect(editor.getAttribute("aria-describedby")?.split(" ")).toContain(problemId);
    replaceInstructionText(editor, "Find current reports.");
    expect(screen.getByLabelText("skills_instructions_label")).toBe(editor);
    expect(editor.getAttribute("aria-invalid")).toBe("false");
    expect(screen.queryByText("required_field")).toBeNull();
    expect(post).not.toHaveBeenCalled();
  });

  it("creates a Skill in the current space using the shared form", async () => {
    show(<SpaceSkillNewPage />);
    fireEvent.change(screen.getByLabelText("skills_display_name_label"), {
      target: { value: "Reports" }
    });
    fireEvent.change(screen.getByLabelText("skills_description_label"), {
      target: { value: "Find reports" }
    });
    replaceInstructionText(screen.getByLabelText("skills_instructions_label"), "Search");
    fireEvent.click(screen.getByRole("button", { name: "skills_create_action" }));
    await waitFor(() =>
      expect(post).toHaveBeenCalledWith("/api/v1/spaces/{space_id}/skills/", {
        params: { path: { space_id: "space-1" } },
        body: {
          display_name: "Reports",
          description: "Find reports",
          instructions: "Search",
          slug: "reports"
        }
      })
    );
    await waitFor(() => expect(push).toHaveBeenCalledWith("/spaces/space-1/skills/skill-1"));
  });

  it.each(["chat", "copied link"])(
    "returns to the originating conversation when creation opens from a %s",
    async (entry) => {
      personal.active = true;
      const href =
        "/spaces/personal/skills/new?from=chat&session_id=chat-7&next=https%3A%2F%2Fexample.org";
      if (entry === "chat") pushUrl(href, { state: { skillCreationFromChat: true } });
      else pushUrl(href);
      show(<SpaceSkillNewPage />);
      expect(screen.getByRole("link", { name: "skills_back_to_chat" }).getAttribute("href")).toBe(
        "/spaces/personal/chat?session_id=chat-7"
      );
      fireEvent.change(screen.getByLabelText("skills_display_name_label"), {
        target: { value: "Reports" }
      });
      fireEvent.change(screen.getByLabelText("skills_description_label"), {
        target: { value: "Find reports" }
      });
      replaceInstructionText(screen.getByLabelText("skills_instructions_label"), "Search");
      fireEvent.click(screen.getByRole("button", { name: "skills_create_and_return" }));
      if (entry === "chat") {
        await waitFor(() => expect(back).toHaveBeenCalledTimes(1));
        expect(replaceUrl).not.toHaveBeenCalled();
      } else {
        await waitFor(() =>
          expect(replaceUrl).toHaveBeenCalledWith("/spaces/personal/chat?session_id=chat-7")
        );
        expect(replaceUrl).toHaveBeenCalledTimes(1);
        expect(back).not.toHaveBeenCalled();
      }
      expect(push).not.toHaveBeenCalled();
      expect(post).toHaveBeenCalledTimes(1);
    }
  );

  it("changes availability and saves a new immutable revision", async () => {
    show(<SpaceSkillDetailPage skillId="skill-1" />);
    fireEvent.click(
      await screen.findByRole("switch", { name: "skills_library_availability_switch_label" })
    );
    await waitFor(() =>
      expect(patch).toHaveBeenCalledWith("/api/v1/spaces/{space_id}/skills/{skill_id}/active/", {
        params: { path: { space_id: "space-1", skill_id: "skill-1" } },
        body: { is_active: false }
      })
    );
    replaceInstructionText(
      screen.getByLabelText("skills_instructions_label"),
      "Search the archive"
    );
    fireEvent.click(screen.getByRole("button", { name: "skills_save_version" }));
    await waitFor(() =>
      expect(post).toHaveBeenCalledWith("/api/v1/spaces/{space_id}/skills/{skill_id}/revisions/", {
        params: { path: { space_id: "space-1", skill_id: "skill-1" } },
        body: {
          display_name: "Reports",
          description: "Find reports",
          instructions: "Search the archive"
        }
      })
    );
  });

  it("keeps a local draft through a newer server version and discards to the latest content", async () => {
    const client = show(<SpaceSkillDetailPage skillId="skill-1" />);
    const name = await screen.findByRole("textbox", { name: "skills_display_name_label" });
    fireEvent.change(name, { target: { value: "Local edit" } });
    const incoming = {
      ...revision,
      id: "rev-3",
      revision_number: 3,
      display_name: "Updated elsewhere"
    };
    const previousGet = get.getMockImplementation()!;
    get.mockImplementation((path: string) =>
      path === "/api/v1/spaces/{space_id}/skills/{skill_id}/"
        ? ok({
            ...skill,
            current_revision: incoming,
            current_revision_id: incoming.id,
            current_revision_number: 3,
            display_name: incoming.display_name
          })
        : previousGet(path)
    );
    await client.refetchQueries();
    await screen.findByRole("heading", { name: incoming.display_name });
    expect((name as HTMLInputElement).value).toBe("Local edit");
    fireEvent.click(screen.getByRole("button", { name: "skills_discard_text" }));
    expect((name as HTMLInputElement).value).toBe("Updated elsewhere");
    const save = screen.getByRole("button", { name: "skills_save_version" });
    expect(document.activeElement).toBe(save);
    fireEvent.click(save);
    expect(save.getAttribute("aria-disabled")).toBe("true");
    expect(document.getElementById(save.getAttribute("aria-describedby")!)?.textContent).toBe(
      "form_nothing_to_save"
    );
    expect(post).not.toHaveBeenCalled();
  });

  it("keeps the form and its unsaved draft when a refresh of the skill fails", async () => {
    const client = show(<SpaceSkillDetailPage skillId="skill-1" />);
    const instructions = await screen.findByLabelText("skills_instructions_label");
    replaceInstructionText(instructions, "Search the archive");

    get.mockImplementation(() =>
      Promise.resolve({
        error: { message: "Bad gateway" },
        response: new Response(null, { status: 502 })
      })
    );
    await client.refetchQueries();

    expect(await screen.findByText("query_error_refresh_title")).toBeTruthy();
    expect(screen.getByLabelText("skills_instructions_label")).toBe(instructions);
    expect(instructions.textContent).toBe("Search the archive");
  });

  it("keeps focus on the availability switch while it saves, and saves the press once", async () => {
    patch.mockReturnValue(new Promise(() => {}));
    show(<SpaceSkillDetailPage skillId="skill-1" />);
    const toggle = await screen.findByRole("switch", {
      name: "skills_library_availability_switch_label"
    });
    toggle.focus();

    fireEvent.click(toggle);

    await waitFor(() => expect(toggle.getAttribute("aria-busy")).toBe("true"));
    // Shown at once, with its explanation, and never disabled.
    expect(toggle.getAttribute("aria-checked")).toBe("false");
    expect(screen.getByText("skills_library_inactive_explanation")).toBeTruthy();
    expect(toggle.hasAttribute("disabled")).toBe(false);
    expect(document.activeElement).toBe(toggle);
    expect(patch).toHaveBeenCalledTimes(1);
  });

  it("restores a reviewed space version using the shared history", async () => {
    post.mockImplementation(() =>
      ok({
        revision: { ...older, id: "rev-3", revision_number: 3 },
        created: true,
        restored_from_revision_number: 1
      })
    );
    show(<SpaceSkillDetailPage skillId="skill-1" />);
    const buttons = await screen.findAllByRole("button", {
      name: "skills_library_view_revision_aria"
    });
    fireEvent.click(buttons[1]!);
    await screen.findByText("Browse");
    fireEvent.click(
      screen.getByRole("button", { name: "skills_library_restore_revision_from_preview" })
    );
    fireEvent.click(
      within(screen.getByRole("alertdialog")).getByRole("button", {
        name: "skills_library_restore_action"
      })
    );
    await waitFor(() =>
      expect(post).toHaveBeenCalledWith(
        "/api/v1/spaces/{space_id}/skills/{skill_id}/revisions/{source_revision_id}/restore/",
        {
          params: {
            path: { space_id: "space-1", skill_id: "skill-1", source_revision_id: "rev-1" }
          },
          body: { reviewed_current_revision_id: "rev-2" }
        }
      )
    );
  });
});
