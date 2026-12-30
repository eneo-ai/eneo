// @vitest-environment jsdom
import { replaceInstructionText } from "@/test/skill-instructions";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { Schema } from "@/lib/api/models";
import { EneoApiError } from "@/lib/api/errors";
import { ORGANIZATION_SKILLS_KEY } from "./organization-skills";

vi.mock("@/lib/navigation", () => import("@/test/navigation"));

const get = vi.hoisted(() => vi.fn());
const post = vi.hoisted(() => vi.fn());
vi.mock("@/lib/api/browser", () => ({ browserApi: { GET: get, POST: post } }));
const toast = vi.hoisted(() => ({ info: vi.fn(), error: vi.fn(), success: vi.fn() }));
vi.mock("@/lib/toast", () => ({ toast }));
vi.mock("use-intl", () => ({
  useTranslations: () => (key: string) => key,
  useLocale: () => "en"
}));

import { OrganizationSkillDetailPage } from "./organization-skill-detail-page";
import { OrganizationSkillExecution } from "./organization-skill-execution";
import { OrganizationSkillPublication } from "./organization-skill-publication";

const ok = (data: unknown) =>
  Promise.resolve({ data, response: new Response("{}", { status: 200 }) });
const currentRevision: Schema<"SkillRevisionPublic"> = {
  id: "rev-2",
  skill_id: "skill-1",
  revision_number: 2,
  display_name: "Reports",
  description: "Report search",
  instructions: "Search carefully",
  content_digest: "digest-2",
  created_by_user_id: "user-1",
  created_at: "2026-09-01T12:00:00Z"
};
const olderRevision = {
  ...currentRevision,
  id: "rev-1",
  revision_number: 1,
  instructions: "Search fast"
};
const skill = {
  id: "skill-1",
  display_name: "Reports",
  description: "Report search",
  slug: "reports",
  current_revision_id: "rev-2",
  current_revision_number: 2,
  current_revision: currentRevision,
  publication_state: "draft",
  published_revision_number: null,
  first_published_at: null,
  execution_blocked: false,
  removed_at: null,
  usage: { assistant_count: 0, app_count: 0, distinct_space_count: 0, personal_chat_pinned: false }
} as Schema<"OrganizationSkillPublic">;

const publishedSkill: Schema<"OrganizationSkillPublic"> = {
  ...skill,
  publication_state: "published",
  published_revision_number: 2,
  first_published_at: currentRevision.created_at
};

const adoptionPage: Schema<"SkillAdoptionProjectionPagePublic"> = {
  limit: 1,
  items: [],
  summary: {
    assistant_count: 1,
    app_count: 1,
    distinct_space_count: 1,
    behind_published_count: 0,
    personal_chat: null,
    revision_counts: [
      {
        revision_id: olderRevision.id,
        revision_number: 1,
        assistant_count: 1,
        app_count: 1,
        personal_chat_pinned: false
      }
    ]
  }
};

beforeEach(() => {
  get.mockImplementation((path: string) => {
    if (path === "/api/v1/skills/organization/{skill_id}/") return ok(skill);
    if (path.endsWith("/revisions/"))
      return ok({ items: [currentRevision, olderRevision], next_cursor: null });
    if (path.endsWith("/revisions/{revision_id}/")) return ok(olderRevision);
    if (path.endsWith("/adoption/")) return ok({ summary: null, items: [], next_cursor: null });
    if (path.includes("execution-block")) return ok({ skill_id: skill.id, block: null });
    return ok({});
  });
  post.mockImplementation(() => ok(currentRevision));
});
afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

function show(node: React.ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(<QueryClientProvider client={client}>{node}</QueryClientProvider>);
  return client;
}

/** The detail query feeds server publication changes into the mounted editor. */
function showPublication() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const page = (value: Schema<"OrganizationSkillPublic">) => (
    <QueryClientProvider client={client}>
      <OrganizationSkillPublication skill={value} unsaved={false} />
    </QueryClientProvider>
  );
  const view = render(page(skill));
  return (value: Schema<"OrganizationSkillPublic">) => view.rerender(page(value));
}

describe("organisation skill detail", () => {
  it("announces the detached resources when removing from the detail page", async () => {
    const originalGet = get.getMockImplementation()!;
    get.mockImplementation((path: string) =>
      path === "/api/v1/skills/organization/{skill_id}/"
        ? ok({
            ...skill,
            usage: {
              assistant_count: 1,
              app_count: 1,
              distinct_space_count: 1,
              personal_chat_pinned: true
            }
          })
        : originalGet(path)
    );
    post.mockImplementation(() =>
      ok({
        removed_ids: [skill.id],
        detached: { assistant_count: 1, app_count: 1, personal_chat_count: 1 }
      })
    );
    show(<OrganizationSkillDetailPage skillId="skill-1" />);
    fireEvent.click((await screen.findAllByRole("button", { name: "ui_more_actions_for" }))[0]!);
    fireEvent.click(
      (await screen.findAllByRole("menuitem", { name: "organization_skills_remove_action" }))[0]!
    );
    const dialog = screen.getByRole("alertdialog");
    const detach = within(dialog).getByRole("checkbox", {
      name: /organization_skills_remove_detach_label/
    }) as HTMLInputElement;
    expect(detach.checked).toBe(false);
    fireEvent.click(detach);
    fireEvent.click(within(dialog).getByRole("button", { name: "skills_detach_known_and_remove" }));
    expect(
      await screen.findByText(
        /organization_skills_removed_detached_success.*organization_skills_removed_personal_chat_updated/
      )
    ).toBeTruthy();
  });
  it("keeps a restore conflict visible and compares its source with the refreshed current revision", async () => {
    let latest = skill;
    const originalGet = get.getMockImplementation()!;
    get.mockImplementation((path: string) =>
      path === "/api/v1/skills/organization/{skill_id}/" ? ok(latest) : originalGet(path)
    );
    post.mockRejectedValue(new EneoApiError("Changed meanwhile", { status: 409 }));
    const client = show(<OrganizationSkillDetailPage skillId="skill-1" />);
    fireEvent.click(
      (await screen.findAllByRole("button", { name: "skills_library_view_revision_aria" }))[1]!
    );
    await screen.findByText("Search fast");
    fireEvent.click(
      screen.getByRole("button", { name: "skills_library_restore_revision_from_preview" })
    );
    act(() => {
      latest = {
        ...skill,
        current_revision_id: "rev-3",
        current_revision_number: 3,
        current_revision: {
          ...currentRevision,
          id: "rev-3",
          revision_number: 3,
          instructions: "Concurrent revision"
        }
      };
      client.setQueryData([...ORGANIZATION_SKILLS_KEY, skill.id], latest);
    });
    await waitFor(() =>
      expect(screen.getByLabelText("skills_instructions_label").textContent).toBe(
        "Concurrent revision"
      )
    );
    fireEvent.click(
      within(screen.getByRole("alertdialog")).getByRole("button", {
        name: "skills_library_restore_action"
      })
    );
    expect(await screen.findByText("Changed meanwhile")).toBeTruthy();
    const preview = await screen.findByRole("dialog");
    expect(within(preview).getByText("Search fast")).toBeTruthy();
    expect(within(preview).getByText("Concurrent revision")).toBeTruthy();
    expect(post).toHaveBeenCalledTimes(1);
    expect(post).toHaveBeenCalledWith(
      "/api/v1/skills/organization/{skill_id}/revisions/{source_revision_id}/restore/",
      {
        params: { path: { skill_id: "skill-1", source_revision_id: "rev-1" } },
        body: { reviewed_current_revision_id: "rev-2" }
      }
    );
  });

  it("allows an explicit restore with a visible warning about unsaved edits", async () => {
    show(<OrganizationSkillDetailPage skillId="skill-1" />);
    replaceInstructionText(
      await screen.findByLabelText("skills_instructions_label"),
      "Unsaved work"
    );
    fireEvent.click(
      (await screen.findAllByRole("button", { name: "skills_library_view_revision_aria" }))[1]!
    );
    await screen.findByText("Search fast");
    const restore = screen.getByRole("button", {
      name: "skills_library_restore_revision_from_preview"
    });
    expect(restore.hasAttribute("disabled")).toBe(false);
    fireEvent.click(restore);
    const dialog = screen.getByRole("alertdialog");
    expect(within(dialog).getByText("skills_library_restore_unsaved_warning")).toBeTruthy();
    expect(
      within(dialog)
        .getByRole("button", { name: "skills_library_restore_action" })
        .hasAttribute("disabled")
    ).toBe(false);
  });

  /** Publishes with updates, and presses Stop while the first batch is on its way. */
  async function stopFirstBatch() {
    get.mockImplementation(() => ok(adoptionPage));
    let finish!: (value: unknown) => void;
    post.mockImplementation((path: string) =>
      path.endsWith("/publish/")
        ? ok({ ...skill, published_revision_number: 2, publication_state: "published" })
        : new Promise((resolve) => {
            finish = resolve;
          })
    );
    const updateSkill = showPublication();
    fireEvent.click(screen.getByRole("button", { name: "organization_skills_publish_action" }));
    const dialog = within(screen.getByRole("alertdialog"));
    fireEvent.click(
      await dialog.findByRole("checkbox", { name: "organization_skills_usage_assistants" })
    );
    fireEvent.click(dialog.getByRole("checkbox", { name: "organization_skills_usage_apps" }));
    fireEvent.click(dialog.getByRole("button", { name: "skills_publish_with_updates" }));
    const stop = await screen.findByRole("button", { name: "organization_skills_rollout_stop" });
    stop.focus();
    fireEvent.click(stop);
    updateSkill(publishedSkill);
    const endBatch = () =>
      finish({
        data: {
          counts: { advanced: 1, concurrent_change: 0, incompatible: 0 },
          outcomes: [],
          next_cursor: "next"
        },
        response: new Response("{}")
      });
    return { stop, endBatch };
  }
  const restartButton = () =>
    screen.findByRole("button", { name: "organization_skills_rollout_restart" });

  it("disables Stop as soon as requested and keeps a separate pending app receipt", async () => {
    const { stop, endBatch } = await stopFirstBatch();
    expect(stop.getAttribute("aria-disabled")).toBe("true");
    expect(stop.hasAttribute("disabled")).toBe(false);
    expect(
      screen.getByRole("table", { name: "organization_skills_rollout_apps_title" })
    ).toBeTruthy();
    expect(screen.getByText("organization_skills_rollout_apps_status_pending")).toBeTruthy();
    endBatch();
    expect(document.activeElement).toBe(await restartButton());
    expect(post.mock.calls.some(([path]) => path.endsWith("apps/advance/"))).toBe(false);
  });

  it("does not take Enter held down on Stop as a press on the button that replaces it", async () => {
    const { endBatch } = await stopFirstBatch();
    /** A browser presses the button with every keydown of Enter that nobody stops. */
    const enter = async (button: HTMLElement, repeat: boolean) => {
      if (fireEvent.keyDown(button, { key: "Enter", repeat })) fireEvent.click(button);
      await act(async () => {});
    };
    endBatch();
    const button = await restartButton();
    const batches = post.mock.calls.length;
    await enter(button, true);
    expect(post).toHaveBeenCalledTimes(batches);

    await enter(button, false);
    await waitFor(() => expect(post).toHaveBeenCalledTimes(batches + 1));
    // The same button stops the update that it started, but not by the same press.
    const stop = await screen.findByRole("button", { name: "organization_skills_rollout_stop" });
    await enter(stop, true);
    expect(stop.getAttribute("aria-disabled")).toBeNull();
  });

  it("saves a changed content version through the revision endpoint", async () => {
    show(<OrganizationSkillDetailPage skillId="skill-1" />);
    await screen.findByLabelText("skills_instructions_label");
    replaceInstructionText(
      screen.getByLabelText("skills_instructions_label"),
      " Search the archive "
    );
    fireEvent.click(screen.getByRole("button", { name: "skills_save_version" }));
    await waitFor(() =>
      expect(post).toHaveBeenCalledWith("/api/v1/skills/organization/{skill_id}/revisions/", {
        params: { path: { skill_id: "skill-1" } },
        body: {
          display_name: "Reports",
          description: "Report search",
          instructions: "Search the archive"
        }
      })
    );
  });

  it("restores an older version only after confirming the current revision identity", async () => {
    post.mockImplementation(() =>
      ok({
        revision: { ...olderRevision, id: "rev-3", revision_number: 3 },
        created: true,
        restored_from_revision_number: 1
      })
    );
    show(<OrganizationSkillDetailPage skillId="skill-1" />);
    const viewButtons = await screen.findAllByRole("button", {
      name: "skills_library_view_revision_aria"
    });
    fireEvent.click(viewButtons[1]!);
    await screen.findByText("Search fast");
    fireEvent.click(
      screen.getByRole("button", { name: "skills_library_restore_revision_from_preview" })
    );
    const dialog = screen.getByRole("alertdialog");
    fireEvent.click(within(dialog).getByRole("button", { name: "skills_library_restore_action" }));
    await waitFor(() =>
      expect(post).toHaveBeenCalledWith(
        "/api/v1/skills/organization/{skill_id}/revisions/{source_revision_id}/restore/",
        {
          params: { path: { skill_id: "skill-1", source_revision_id: "rev-1" } },
          body: { reviewed_current_revision_id: "rev-2" }
        }
      )
    );
  });

  it("refetches binding counts on reopen, clears choices, and publishes only the reviewed revision by default", async () => {
    let latest = adoptionPage;
    get.mockImplementation(() => ok(latest));
    post.mockImplementation(() =>
      ok({ ...skill, publication_state: "published", published_revision_number: 2 })
    );
    show(<OrganizationSkillPublication skill={skill} unsaved={false} />);
    const open = screen.getByRole("button", { name: "organization_skills_publish_action" });
    fireEvent.click(open);
    const first = within(screen.getByRole("alertdialog"));
    fireEvent.click(await first.findByRole("checkbox", { name: "organization_skills_usage_apps" }));
    expect(first.getByRole("button", { name: "skills_publish_with_updates" })).toBeTruthy();
    fireEvent.click(first.getByRole("button", { name: "cancel" }));
    latest = { ...adoptionPage, summary: { ...adoptionPage.summary!, app_count: 0 } };
    fireEvent.click(open);
    const dialog = within(screen.getByRole("alertdialog"));
    expect(dialog.queryByRole("checkbox", { name: "organization_skills_usage_apps" })).toBeNull();
    const options = await dialog.findAllByRole<HTMLInputElement>("checkbox");
    expect(options).toHaveLength(1);
    expect(options.every((input) => !input.checked)).toBe(true);
    fireEvent.click(dialog.getByRole("button", { name: "organization_skills_publish_action" }));
    await waitFor(() =>
      expect(post).toHaveBeenCalledWith("/api/v1/skills/organization/{skill_id}/publish/", {
        params: { path: { skill_id: "skill-1" } },
        body: { expected_revision_id: "rev-2" }
      })
    );
    await waitFor(() => expect(screen.queryByRole("alertdialog")).toBeNull());
    expect(post).toHaveBeenCalledTimes(1);
  });

  it("offers only outdated bindings and retries only the selected Personal Chat pin", async () => {
    const summary: Schema<"SkillAdoptionSummaryPublic"> = {
      assistant_count: 1,
      app_count: 1,
      distinct_space_count: 1,
      behind_published_count: 0,
      personal_chat: { revision_id: olderRevision.id, revision_number: 1, drift: "current" },
      revision_counts: [
        {
          revision_id: currentRevision.id,
          revision_number: 2,
          assistant_count: 0,
          app_count: 1,
          personal_chat_pinned: false
        },
        {
          revision_id: olderRevision.id,
          revision_number: 1,
          assistant_count: 1,
          app_count: 0,
          personal_chat_pinned: true
        }
      ]
    };
    get.mockImplementation(() => ok({ ...adoptionPage, summary }));
    post
      .mockImplementationOnce(() =>
        ok({ ...skill, publication_state: "published", published_revision_number: 2 })
      )
      .mockRejectedValueOnce(new EneoApiError("Personal Chat unavailable", { status: 409 }))
      .mockImplementationOnce(() => ok({}));
    const updateSkill = showPublication();
    fireEvent.click(screen.getByRole("button", { name: "organization_skills_publish_action" }));
    const dialog = within(screen.getByRole("alertdialog"));
    fireEvent.click(
      await dialog.findByRole("checkbox", {
        name: "organization_skills_adoption_personal_chat_heading"
      })
    );
    expect(dialog.queryByRole("checkbox", { name: "organization_skills_usage_apps" })).toBeNull();
    fireEvent.click(dialog.getByRole("button", { name: "skills_publish_with_updates" }));
    await screen.findByText("Personal Chat unavailable");
    updateSkill(publishedSkill);
    fireEvent.click(
      await screen.findByRole("button", { name: "organization_skills_rollout_restart" })
    );
    await screen.findByText("organization_skills_rollout_personal_chat_advanced");
    expect(post.mock.calls.map(([path]) => path)).toEqual([
      "/api/v1/skills/organization/{skill_id}/publish/",
      "/api/v1/skills/organization/{skill_id}/personal-chat/advance/",
      "/api/v1/skills/organization/{skill_id}/personal-chat/advance/"
    ]);
  });

  it("keeps a concurrently changed Personal Chat pin until the user chooses a new update of all bindings", async () => {
    let pin = olderRevision.id;
    get.mockImplementation(() =>
      ok({
        ...adoptionPage,
        summary: {
          ...adoptionPage.summary!,
          behind_published_count: 2,
          personal_chat: { revision_id: pin, revision_number: 1, drift: "behind" }
        }
      })
    );
    post
      .mockImplementationOnce(() => ok(publishedSkill))
      .mockRejectedValueOnce(new Error("Request interrupted"));
    const updateSkill = showPublication();
    fireEvent.click(screen.getByRole("button", { name: "organization_skills_publish_action" }));
    const dialog = within(screen.getByRole("alertdialog"));
    fireEvent.click(
      await dialog.findByRole("checkbox", {
        name: "organization_skills_adoption_personal_chat_heading"
      })
    );
    fireEvent.click(dialog.getByRole("button", { name: "skills_publish_with_updates" }));
    await screen.findByText("organization_skills_rollout_status_failed");
    updateSkill(publishedSkill);
    pin = "concurrent-pin";
    fireEvent.click(
      await screen.findByRole("button", { name: "organization_skills_rollout_restart" })
    );
    await screen.findByText("organization_skills_rollout_personal_chat_changed");
    expect(post).toHaveBeenCalledTimes(2);
    post.mockImplementation(() =>
      ok({
        counts: { advanced: 1, concurrent_change: 0, incompatible: 0 },
        outcomes: [],
        next_cursor: null
      })
    );
    fireEvent.click(
      await screen.findByRole("button", { name: "organization_skills_rollout_recovery_action" })
    );
    await screen.findByText("organization_skills_rollout_personal_chat_advanced");
    expect(post).toHaveBeenCalledWith(
      "/api/v1/skills/organization/{skill_id}/personal-chat/advance/",
      {
        params: { path: { skill_id: skill.id } },
        body: {
          expected_pinned_revision_id: "concurrent-pin",
          expected_published_revision_id: currentRevision.id
        }
      }
    );
    expect(post.mock.calls.slice(2).map(([path]) => path)).toEqual([
      "/api/v1/skills/organization/{skill_id}/personal-chat/advance/",
      "/api/v1/skills/organization/{skill_id}/assistants/advance/",
      "/api/v1/skills/organization/{skill_id}/apps/advance/"
    ]);
  });

  it("restarts an interrupted update while the lists behind it are still reloading", async () => {
    let reloading = false;
    get.mockImplementation((path: string) => {
      if (path.endsWith("/adoption/"))
        return ok({
          ...adoptionPage,
          summary: { ...adoptionPage.summary!, behind_published_count: 2 }
        });
      return reloading ? new Promise(() => {}) : ok({});
    });
    post.mockImplementationOnce(() => {
      reloading = true;
      return Promise.reject(new Error("Request interrupted"));
    });
    post.mockImplementation(() =>
      ok({
        counts: { advanced: 1, concurrent_change: 0, incompatible: 0 },
        outcomes: [],
        next_cursor: null
      })
    );
    show(<OrganizationSkillPublication skill={publishedSkill} unsaved={false} />);
    fireEvent.click(
      await screen.findByRole("button", { name: "organization_skills_rollout_recovery_action" })
    );
    fireEvent.click(
      await screen.findByRole("button", { name: "organization_skills_rollout_restart" })
    );
    await waitFor(() =>
      expect(post.mock.calls.map(([path]) => path)).toEqual([
        "/api/v1/skills/organization/{skill_id}/assistants/advance/",
        "/api/v1/skills/organization/{skill_id}/assistants/advance/",
        "/api/v1/skills/organization/{skill_id}/apps/advance/"
      ])
    );
  });

  describe("waiting to start an update", () => {
    const usage = {
      ...adoptionPage,
      summary: { ...adoptionPage.summary!, behind_published_count: 2 }
    };
    const updates = () => post.mock.calls.filter(([path]) => path.endsWith("/advance/"));
    const button = (name: string) => screen.findByRole("button", { name });

    async function startWhileCounting(control: string, value = publishedSkill) {
      const catalogue = {
        revision_number: currentRevision.revision_number,
        revision_id: currentRevision.id,
        revision: currentRevision
      };
      get.mockImplementation((path: string) => ok(path.endsWith("/adoption/") ? usage : catalogue));
      show(<OrganizationSkillPublication skill={value} unsaved={false} />);
      if (control === "restart") {
        post.mockRejectedValueOnce(new Error("Request interrupted"));
        fireEvent.click(await button("organization_skills_rollout_recovery_action"));
        await restartButton();
        post.mockClear();
      }

      const count = Promise.withResolvers<void>();
      get.mockImplementation((path: string) =>
        path.endsWith("/adoption/") ? count.promise.then(() => ok(usage)) : ok(catalogue)
      );
      const start = await button(`organization_skills_rollout_${control}`);
      start.focus();
      fireEvent.click(start);
      await waitFor(() => expect(start.getAttribute("aria-busy")).toBe("true"));
      return { start, finishCounting: count.resolve };
    }

    it.each(["recovery_action", "restart"])(
      "keeps publication dialogs out of the way of Stop while %s counts bindings",
      async (control) => {
        const { start, finishCounting } = await startWhileCounting(control, {
          ...publishedSkill,
          publication_state: "update_pending",
          current_revision_number: 3,
          current_revision_id: "rev-3"
        });
        const batch = Promise.withResolvers<void>();
        post.mockImplementationOnce(() =>
          batch.promise.then(() =>
            ok({
              counts: { advanced: 1, concurrent_change: 0, incompatible: 0 },
              outcomes: [],
              next_cursor: "more"
            })
          )
        );
        const unpublish = await button("organization_skills_unpublish_action");
        fireEvent.click(unpublish);
        expect(screen.queryByRole("alertdialog")).toBeNull();
        fireEvent.click(await button("organization_skills_publish_update_action"));
        expect(screen.queryByRole("alertdialog")).toBeNull();
        expect(document.activeElement).toBe(start);

        await act(async () => finishCounting());
        const stop = await button("organization_skills_rollout_stop");
        fireEvent.click(unpublish);
        expect(screen.queryByRole("alertdialog")).toBeNull();
        stop.focus();
        fireEvent.click(stop);
        await act(async () => batch.resolve());
        await restartButton();
        expect(updates()).toHaveLength(1);
        fireEvent.click(unpublish);
        expect(screen.getByRole("alertdialog")).toBeTruthy();
      }
    );

    /** Nobody can follow or stop an update there, so none may begin. */
    async function leaveBeforeThe(answer: () => void) {
      cleanup();
      await act(async () => answer());
      expect(updates()).toHaveLength(0);
      expect(toast.info).not.toHaveBeenCalled();
      expect(toast.error).not.toHaveBeenCalled();
    }

    it.each(["recovery_action", "restart"])(
      "begins no update from %s once the bindings are counted",
      async (control) => {
        const { finishCounting } = await startWhileCounting(control);
        await leaveBeforeThe(finishCounting);
      }
    );

    it("begins no update once the version is published", async () => {
      let publish!: () => void;
      get.mockImplementation((path: string) => ok(path.endsWith("/adoption/") ? usage : {}));
      post.mockImplementationOnce(
        () =>
          new Promise((resolve) => {
            publish = () => resolve(ok(publishedSkill));
          })
      );
      show(<OrganizationSkillPublication skill={skill} unsaved={false} />);
      fireEvent.click(await button("organization_skills_publish_action"));
      const dialog = within(screen.getByRole("alertdialog"));
      fireEvent.click(
        await dialog.findByRole("checkbox", { name: "organization_skills_usage_assistants" })
      );
      fireEvent.click(dialog.getByRole("button", { name: "skills_publish_with_updates" }));
      await waitFor(() => expect(publish).toBeDefined());

      await leaveBeforeThe(publish);
      expect(post).toHaveBeenCalledOnce();
    });
  });

  describe("updating all outdated bindings again", () => {
    /** The skill's bindings: one assistant and one app, each on the old version or the published one. */
    const usage = (old: { assistants: number; apps: number }) => ({
      ...adoptionPage,
      summary: {
        ...adoptionPage.summary!,
        behind_published_count: old.assistants + old.apps,
        revision_counts: [
          {
            revision_id: olderRevision.id,
            revision_number: 1,
            assistant_count: old.assistants,
            app_count: old.apps,
            personal_chat_pinned: false
          },
          {
            revision_id: currentRevision.id,
            revision_number: 2,
            assistant_count: 1 - old.assistants,
            app_count: 1 - old.apps,
            personal_chat_pinned: false
          }
        ]
      }
    });
    const offer = () =>
      screen.findByRole("button", { name: "organization_skills_rollout_recovery_action" });
    const updated = () =>
      screen.getAllByRole("row", { name: "organization_skills_rollout_updated 1" });
    const advanced = () => post.mock.calls.map(([path]) => path.split("/").at(-3));

    /** The first update moves the assistant and has to leave the app behind. */
    async function updateOnce() {
      let answer: () => unknown = () => ok(usage({ assistants: 1, apps: 1 }));
      get.mockImplementation((path: string) => (path.endsWith("/adoption/") ? answer() : ok({})));
      post.mockImplementation((path: string) => {
        const moved = path.includes("/assistants/");
        return ok({
          counts: { advanced: moved ? 1 : 0, concurrent_change: 0, incompatible: moved ? 0 : 1 },
          outcomes: moved ? [] : [{ outcome: "incompatible", reason: "context_window" }],
          next_cursor: null
        });
      });
      show(<OrganizationSkillPublication skill={publishedSkill} unsaved={false} />);
      const first = await offer();
      first.focus();
      const answerWith = (next: () => unknown) => {
        answer = next;
      };
      answerWith(() => ok(usage({ assistants: 0, apps: 1 })));
      return { first, answerWith };
    }

    it("offers it only once the bindings have been counted after the last update", async () => {
      const { first, answerWith } = await updateOnce();
      let count!: () => void;
      const reads: string[] = [];
      answerWith(() => {
        reads.push("adoption");
        // The first read is the check before the update, the next one follows it.
        if (reads.length === 1) return ok(usage({ assistants: 1, apps: 1 }));
        return new Promise((resolve) => {
          count = () => resolve(ok(usage({ assistants: 0, apps: 1 })));
        });
      });
      fireEvent.click(first);
      await screen.findByText("organization_skills_rollout_status_completed", {
        selector: "h3 + *"
      });
      expect(updated()).toHaveLength(1);
      expect(
        screen.queryByRole("button", { name: "organization_skills_rollout_recovery_action" })
      ).toBeNull();
      // The button that was pressed is gone, for the update it started.
      await waitFor(() =>
        expect(document.activeElement).toBe(
          screen.getByRole("heading", { name: "organization_skills_rollout_title" })
        )
      );

      await act(async () => count());
      expect(await offer()).toBeTruthy();
    });

    it("says when what is left cannot be counted, and counts again on request", async () => {
      const { first, answerWith } = await updateOnce();
      let down = true;
      answerWith(() => {
        // The check before the update.
        if (advanced().length === 0) return ok(usage({ assistants: 1, apps: 1 }));
        if (down) return Promise.reject(new EneoApiError("Tjänsten svarar inte", { status: 503 }));
        return ok(usage({ assistants: 0, apps: 1 }));
      });
      fireEvent.click(first);
      const failure = await screen.findByText("organization_skills_rollout_count_error_title");
      const retry = screen.getByRole("button", { name: "query_error_retry_named" });
      retry.focus();
      down = false;
      fireEvent.click(retry);

      expect(await offer()).toBeTruthy();
      expect(failure.isConnected).toBe(false);
      await waitFor(() =>
        expect(document.activeElement).toBe(
          screen.getByRole("heading", { name: "organization_skills_rollout_title" })
        )
      );
      // It was only counted: nothing more was updated, and the receipt stands.
      expect(advanced()).toEqual(["assistants", "apps"]);
      expect(updated()).toHaveLength(1);
    });

    it("says it too when a publication has left bindings behind", async () => {
      let published = false;
      get.mockImplementation((path: string) => {
        if (!path.endsWith("/adoption/")) return ok({});
        return published
          ? Promise.reject(new EneoApiError("Tjänsten svarar inte", { status: 503 }))
          : ok(usage({ assistants: 0, apps: 0 }));
      });
      post.mockImplementation(() => {
        published = true;
        return ok(publishedSkill);
      });
      const updateSkill = showPublication();
      fireEvent.click(screen.getByRole("button", { name: "organization_skills_publish_action" }));
      const dialog = within(screen.getByRole("alertdialog"));
      await waitFor(() => expect(dialog.queryByText("loading")).toBeNull());
      fireEvent.click(dialog.getByRole("button", { name: "organization_skills_publish_action" }));
      await waitFor(() => expect(screen.queryByRole("alertdialog")).toBeNull());
      updateSkill(publishedSkill);
      expect(await screen.findByText("organization_skills_rollout_count_error_title")).toBeTruthy();
    });

    it("updates only the kinds that have something left", async () => {
      const { first, answerWith } = await updateOnce();
      answerWith(() => ok(usage({ assistants: 0, apps: 1 })));
      fireEvent.click(first);
      await waitFor(() => expect(advanced()).toEqual(["apps"]));
      expect(screen.queryByRole("table", { name: "assistants" })).toBeNull();
    });

    it("keeps the receipt when nothing is left after all", async () => {
      const { first, answerWith } = await updateOnce();
      let left = { assistants: 1, apps: 1 };
      answerWith(() => ok(usage(left)));
      fireEvent.click(first);
      await waitFor(() => expect(advanced()).toEqual(["assistants", "apps"]));
      left = { assistants: 0, apps: 1 };
      const again = await offer();
      // Someone else moves the app before the button is pressed.
      left = { assistants: 0, apps: 0 };
      again.focus();
      fireEvent.click(again);

      await waitFor(() =>
        expect(toast.info).toHaveBeenCalledWith("organization_skills_rollout_none_left")
      );
      expect(advanced()).toEqual(["assistants", "apps"]);
      expect(updated()).toHaveLength(1);
      await waitFor(() =>
        expect(document.activeElement).toBe(
          screen.getByRole("heading", { name: "organization_skills_rollout_title" })
        )
      );
    });

    it.each([
      // Version 3 is approved, and nothing uses it yet.
      { behind: 2, usedBy: currentRevision.id, says: "skills_rollout_publication_changed" },
      // Version 3 is approved, and everything uses it already.
      { behind: 0, usedBy: "rev-3", says: "organization_skills_rollout_none_left" },
      // No version is approved any more: nothing is behind, whatever it uses.
      { behind: 0, usedBy: olderRevision.id, says: "organization_skills_rollout_none_left" }
    ])(
      "starts nothing when another version was approved meanwhile, and $behind use an older one",
      async ({ behind, usedBy, says }) => {
        const { first, answerWith } = await updateOnce();
        fireEvent.click(first);
        await waitFor(() => expect(advanced()).toEqual(["apps"]));
        const again = await offer();
        const receipt = screen.getByRole("table");
        answerWith(() =>
          ok({
            ...adoptionPage,
            summary: {
              ...adoptionPage.summary!,
              behind_published_count: behind,
              revision_counts: [
                { ...adoptionPage.summary!.revision_counts[0]!, revision_id: usedBy }
              ]
            }
          })
        );
        fireEvent.click(again);

        await waitFor(() => expect(toast.info).toHaveBeenCalledTimes(1));
        expect(toast.info).toHaveBeenCalledWith(says);
        expect(advanced()).toEqual(["apps"]);
        expect(receipt.isConnected).toBe(true);
      }
    );

    it("says when the bindings could not be counted again, and counts again on request", async () => {
      let answer: () => unknown = () => ok(usage({ assistants: 0, apps: 0 }));
      get.mockImplementation((path: string) => (path.endsWith("/adoption/") ? answer() : ok({})));
      const client = show(<OrganizationSkillPublication skill={publishedSkill} unsaved={false} />);
      await waitFor(() => expect(client.isFetching()).toBe(0));
      answer = () => Promise.reject(new EneoApiError("Tjänsten svarar inte", { status: 503 }));
      await act(() => client.refetchQueries({ queryKey: ORGANIZATION_SKILLS_KEY }));
      expect(await screen.findByText("organization_skills_rollout_count_error_title")).toBeTruthy();

      answer = () => ok(usage({ assistants: 1, apps: 0 }));
      fireEvent.click(screen.getByRole("button", { name: "query_error_retry_named" }));
      expect(await offer()).toBeTruthy();
      expect(screen.queryByText("organization_skills_rollout_count_error_title")).toBeNull();
    });

    it("keeps the receipt and the button, and says why, when the bindings cannot be counted", async () => {
      const { first, answerWith } = await updateOnce();
      let left = { assistants: 1, apps: 1 };
      answerWith(() => ok(usage(left)));
      fireEvent.click(first);
      await waitFor(() => expect(advanced()).toEqual(["assistants", "apps"]));
      left = { assistants: 0, apps: 1 };
      const again = await offer();
      answerWith(() => Promise.reject(new EneoApiError("Tjänsten svarar inte", { status: 503 })));
      again.focus();
      fireEvent.click(again);

      expect(await screen.findByText("organization_skills_rollout_count_error_title")).toBeTruthy();
      expect(advanced()).toEqual(["assistants", "apps"]);
      expect(updated()).toHaveLength(1);
      expect(document.activeElement).toBe(again);
      await waitFor(() => expect(again.getAttribute("aria-busy")).toBeNull());
    });
  });

  it("uses the reviewed revision when a newer draft already exists and requires fresh recovery after another publication", async () => {
    const nextRevision = { ...currentRevision, id: "rev-3", revision_number: 3 };
    const nextDraft: Schema<"OrganizationSkillPublic"> = {
      ...publishedSkill,
      current_revision_id: nextRevision.id,
      current_revision_number: 3,
      current_revision: nextRevision,
      publication_state: "update_pending"
    };
    const summary = { ...adoptionPage.summary!, behind_published_count: 2 };
    get.mockImplementation((path: string) =>
      path.endsWith("/adoption/")
        ? ok({ ...adoptionPage, summary })
        : ok({ revision_id: currentRevision.id, revision_number: 2, revision: currentRevision })
    );
    post
      .mockImplementationOnce(() => ok(nextDraft))
      .mockRejectedValueOnce(new EneoApiError("Assistant update failed", { status: 409 }));
    const updateSkill = showPublication();
    fireEvent.click(screen.getByRole("button", { name: "organization_skills_publish_action" }));
    const dialog = within(screen.getByRole("alertdialog"));
    fireEvent.click(
      await dialog.findByRole("checkbox", { name: "organization_skills_usage_assistants" })
    );
    fireEvent.click(dialog.getByRole("button", { name: "skills_publish_with_updates" }));
    await screen.findByText("Assistant update failed");
    expect(post).toHaveBeenCalledWith(
      "/api/v1/skills/organization/{skill_id}/assistants/advance/",
      {
        params: { path: { skill_id: skill.id } },
        body: { expected_published_revision_id: "rev-2", cursor: null }
      }
    );
    updateSkill(nextDraft);
    await screen.findByRole("button", { name: "organization_skills_rollout_restart" });
    expect(
      screen.queryByRole("button", { name: "organization_skills_rollout_recovery_action" })
    ).toBeNull();
    updateSkill({ ...nextDraft, publication_state: "published", published_revision_number: 3 });
    await screen.findByText("skills_rollout_publication_changed");
    expect(
      screen.queryByRole("button", { name: "organization_skills_rollout_restart" })
    ).toBeNull();
    expect(post).toHaveBeenCalledTimes(2);
    post.mockImplementation(() =>
      ok({
        counts: { advanced: 1, concurrent_change: 0, incompatible: 0 },
        outcomes: [],
        next_cursor: null
      })
    );
    fireEvent.click(
      screen.getByRole("button", { name: "organization_skills_rollout_recovery_action" })
    );
    await waitFor(() =>
      expect(post.mock.calls.at(-1)?.[0]).toBe(
        "/api/v1/skills/organization/{skill_id}/apps/advance/"
      )
    );
    for (const kind of ["assistants", "apps"]) {
      expect(post).toHaveBeenCalledWith(`/api/v1/skills/organization/{skill_id}/${kind}/advance/`, {
        params: { path: { skill_id: skill.id } },
        body: { expected_published_revision_id: "rev-3", cursor: null }
      });
    }
  });

  it("keeps focus on a busy publish and publishes once", async () => {
    post.mockReturnValue(new Promise(() => {}));
    show(<OrganizationSkillPublication skill={skill} unsaved={false} />);
    fireEvent.click(screen.getByRole("button", { name: "organization_skills_publish_action" }));
    const dialog = screen.getByRole("alertdialog");
    await within(dialog).findByText("skills_publish_usage_unavailable");
    expect(within(dialog).queryByRole("checkbox")).toBeNull();
    const publish = within(dialog).getByRole("button", {
      name: "organization_skills_publish_action"
    });
    publish.focus();

    fireEvent.click(publish);

    const busy = await within(dialog).findByRole("button", { name: "saving" });
    expect(busy).toBe(publish);
    expect(busy.getAttribute("aria-busy")).toBe("true");
    expect(busy.hasAttribute("disabled")).toBe(false);
    expect(document.activeElement).toBe(busy);
    fireEvent.click(busy);
    expect(post).toHaveBeenCalledTimes(1);
  });

  it("shows a missing reason at the field, which takes focus, before blocking", async () => {
    show(<OrganizationSkillExecution skillId="skill-1" />);
    fireEvent.click(
      await screen.findByRole("button", { name: "organization_skills_execution_block_action" })
    );
    const dialog = screen.getByRole("alertdialog");
    const confirm = within(dialog).getByRole("button", {
      name: "organization_skills_execution_block_confirm"
    });
    // Never disabled: a disabled button says nothing about what is missing.
    expect((confirm as HTMLButtonElement).disabled).toBe(false);

    fireEvent.click(confirm);

    const reason = screen.getByLabelText("organization_skills_execution_reason_label");
    expect(reason.getAttribute("aria-invalid")).toBe("true");
    expect(reason.getAttribute("aria-describedby")).toContain("execution-change-reason-hint");
    expect(document.activeElement).toBe(reason);
    expect(post).not.toHaveBeenCalled();
  });

  it("records a reason and the reviewed block id when unblocking", async () => {
    const block = { id: "block-1", reason: "Incident", blocked_at: "2026-09-01T12:00:00Z" };
    post.mockImplementation((path: string) =>
      ok({ skill_id: skill.id, block: path.endsWith("/unblock") ? null : block })
    );
    show(<OrganizationSkillExecution skillId="skill-1" />);
    fireEvent.click(
      await screen.findByRole("button", { name: "organization_skills_execution_block_action" })
    );
    fireEvent.change(screen.getByLabelText("organization_skills_execution_reason_label"), {
      target: { value: " Incident " }
    });
    fireEvent.click(
      within(screen.getByRole("alertdialog")).getByRole("button", {
        name: "organization_skills_execution_block_confirm"
      })
    );
    await waitFor(() =>
      expect(post).toHaveBeenCalledWith("/api/v1/settings/skills/{skill_id}/execution-block", {
        params: { path: { skill_id: "skill-1" } },
        body: { reason: "Incident" }
      })
    );
    fireEvent.click(
      await screen.findByRole("button", { name: "organization_skills_execution_unblock_action" })
    );
    fireEvent.change(screen.getByLabelText("organization_skills_execution_reason_label"), {
      target: { value: "Resolved" }
    });
    fireEvent.click(
      within(screen.getByRole("alertdialog")).getByRole("button", {
        name: "organization_skills_execution_unblock_confirm"
      })
    );
    await waitFor(() =>
      expect(post).toHaveBeenCalledWith(
        "/api/v1/settings/skills/{skill_id}/execution-block/unblock",
        {
          params: { path: { skill_id: "skill-1" } },
          body: { reason: "Resolved", expected_block_id: "block-1" }
        }
      )
    );
  });
});
