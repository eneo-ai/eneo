// @vitest-environment jsdom
import { act, cleanup, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { makeQueryClient } from "@/lib/api/query";
import { router } from "@/test/navigation";
import { renderInApp, testAppContext, testQueryClient } from "@/test/render";
import { setViewport } from "@/test/setup-dom";
import { awaitPartnerUpdates, hasPendingPartnerUpdates } from "@/features/chat/partner-updates";
import { SpaceChat } from "@/features/spaces/chat/space-chat.client";

const route = vi.hoisted(() => ({
  space: {
    id: "space-1",
    name: "Upphandling",
    personal: false,
    organization: false,
    security_classification: null,
    default_assistant: null as unknown,
    completion_models: [],
    applications: null as unknown
  }
}));
const api = vi.hoisted(() => ({
  GET: vi.fn(),
  POST: vi.fn(async (_path: string, init?: { body?: unknown; signal?: AbortSignal }) => ({
    data: init?.body,
    response: new Response()
  }))
}));

/** A personal space whose assistant runs a model that offers reasoning levels. */
const reasoningModel = {
  id: "model-1",
  name: "gpt-5",
  nickname: "GPT-5",
  org: "OpenAI",
  max_input_tokens: 200000,
  reasoning: true,
  supported_model_kwargs: {
    reasoning_effort: { supported: true, control: "select", options: ["low", "medium", "high"] }
  }
};
const personalSpace = {
  ...route.space,
  personal: true,
  completion_models: [reasoningModel],
  default_assistant: {
    id: "assistant-1",
    name: "Default",
    completion_model: { id: "model-1", name: "gpt-5", nickname: "GPT-5" },
    completion_model_kwargs: { reasoning_effort: null },
    effective_config: {
      models_enforced: false,
      available_models: [],
      locked_model: null,
      default_model: null,
      mcp_enforced: false,
      prompt_locked: false,
      default_reasoning_effort: "medium",
      reasoning_effort_user_configurable: true
    },
    allowed_attachments: null,
    permissions: ["read"],
    mcp_servers: [],
    enabled_capabilities: [],
    available_capabilities: []
  }
};

vi.mock("@/lib/navigation", () => import("@/test/navigation"));
vi.mock("@/features/spaces/use-space", () => ({
  useSpace: () => ({ space: route.space, routeId: "space-1", can: () => true })
}));
vi.mock("@/lib/api/browser", () => ({ browserApi: api }));

beforeEach(() => {
  api.GET.mockImplementation(async () => ({
    data: undefined,
    error: { message: "Forbidden" },
    response: new Response(null, { status: 403 })
  }));
});

afterEach(async () => {
  cleanup();
  // A save and the choice it carries are module state: let them settle before the next case.
  await awaitPartnerUpdates();
  api.GET.mockClear();
  api.POST.mockReset();
  api.POST.mockImplementation(async (_path, init) => ({
    data: init?.body,
    response: new Response()
  }));
  route.space.personal = false;
  route.space.completion_models = [];
  route.space.default_assistant = null;
  route.space.applications = null;
});

function renderRoute(url = "/spaces/space-1/chat", permissions: string[] = []) {
  return renderInApp(<SpaceChat />, {
    route: url,
    appContext: testAppContext({ permissions: permissions as never })
  });
}

describe("SpaceChat", () => {
  it("offers a retry when an assistant in the space can't be loaded", async () => {
    renderRoute("/spaces/space-1/chat?type=assistant&id=assistant-9");
    expect(await screen.findByText("Det gick inte att öppna chatten")).toBeTruthy();
    expect(screen.getByRole("button", { name: "Försök igen" })).toBeTruthy();
  });

  it.each([
    ["assistant", 403, 1],
    ["group-chat", 404, 1],
    ["assistant", 503, 2],
    ["group-chat", 503, 2]
  ] as const)(
    "sends the %s request after a %s %s time(s) in its first second, under the app's retry policy",
    async (type, status, requests) => {
      vi.useFakeTimers({ shouldAdvanceTime: true });
      try {
        api.GET.mockImplementation(async () => ({
          data: undefined,
          error: { message: "Failed" },
          response: new Response(null, { status })
        }));
        renderInApp(<SpaceChat />, {
          route: `/spaces/space-1/chat?type=${type}&id=partner-9`,
          queryClient: makeQueryClient()
        });
        await waitFor(() => expect(api.GET).toHaveBeenCalledTimes(1));
        // The first retry waits one second, the next two more.
        await act(() => vi.advanceTimersByTimeAsync(1_500));
        expect(api.GET).toHaveBeenCalledTimes(requests);
      } finally {
        vi.useRealTimers();
      }
    }
  );

  it("opens a saved group-chat link as the space's assistant with that id once the group chat is gone", async () => {
    // A group chat converted to an assistant keeps its id.
    route.space.applications = {
      assistants: { items: [{ id: "assistant-9", type: "assistant", name: "Avtal" }] }
    };
    api.GET.mockImplementation(async (path: string) => ({
      data: undefined,
      error: { message: "Failed" },
      response: new Response(null, { status: path === "/api/v1/group-chats/{id}/" ? 404 : 403 })
    }));
    renderRoute("/spaces/space-1/chat?type=group-chat&id=assistant-9&session_id=s-1");
    await waitFor(() =>
      expect(api.GET).toHaveBeenCalledWith("/api/v1/assistants/{id}/", {
        params: { path: { id: "assistant-9" } }
      })
    );
    expect(api.GET).toHaveBeenCalledWith("/api/v1/group-chats/{id}/", {
      params: { path: { id: "assistant-9" } }
    });
    expect(router.replace).toHaveBeenCalledWith(
      "/spaces/space-1/chat?type=assistant&id=assistant-9&session_id=s-1"
    );
  });

  it("keeps a group-chat link whose group chat is gone on the error when no assistant has its id", async () => {
    api.GET.mockImplementation(async () => ({
      data: undefined,
      error: { message: "Failed" },
      response: new Response(null, { status: 404 })
    }));
    renderRoute("/spaces/space-1/chat?type=group-chat&id=group-9");
    expect(await screen.findByText("Det gick inte att öppna chatten")).toBeTruthy();
    expect(api.GET).toHaveBeenCalledTimes(1);
    expect(router.replace).not.toHaveBeenCalled();
  });

  it("says so without a retry when the space has no assistant to chat with", () => {
    renderRoute();
    expect(screen.getByText("Det gick inte att öppna chatten")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Försök igen" })).toBeNull();
    expect(api.GET).not.toHaveBeenCalled();
  });

  it.each(["assistant", "group-chat"])("projects insight_view from the loaded %s", async (type) => {
    const queryClient = testQueryClient();
    queryClient.setQueryData([type === "assistant" ? "assistants" : "group-chats", "partner-9"], {
      ...personalSpace.default_assistant,
      id: "partner-9",
      name: "Avtalsgranskning",
      insight_enabled: true,
      permissions: ["read", "insight_view"],
      groups: [],
      websites: [],
      integration_knowledge_list: [],
      // A group chat always lists its member assistants (GroupChatPublic.tools).
      ...(type === "group-chat" && { tools: { assistants: [{ id: "member-1", handle: "avtal" }] } })
    });
    renderInApp(<SpaceChat />, {
      route: `/spaces/space-1/chat?type=${type}&id=partner-9`,
      queryClient
    });
    expect(await screen.findByRole("tab", { name: "Insikter" })).toBeTruthy();
  });

  it("refreshes the empty-draft baseline after a saved Skill change and a model switch", async () => {
    const assistant = { ...personalSpace.default_assistant };
    Object.assign(route.space, personalSpace, { default_assistant: assistant });
    const summary = {
      skill_id: "answers",
      skill_revision_id: "r1",
      attachable_revision_id: "r1",
      slug: "answers",
      display_name: "Mina svarspreferenser",
      description: "",
      content_digest: "digest",
      revision_number: 1,
      attachable_revision_number: 1,
      position: 0,
      is_active: true,
      source: "space",
      execution_blocked: false,
      activation_mode: "always"
    };
    let bindings = [summary];
    let configurationReads = 0;
    const requests: { signal: AbortSignal; resolve: (data: unknown) => void }[] = [];
    api.GET.mockImplementation(async (path: string) => {
      if (path.endsWith("/skills/configuration/")) {
        configurationReads++;
        return {
          data: {
            bindings,
            organisation_bindings: [],
            personal_layer: { status: "applied", reason: null, detail: null },
            runtime: null
          },
          response: new Response()
        };
      }
      return { data: { items: [], total_count: 0, next_cursor: null }, response: new Response() };
    });
    api.POST.mockImplementation(async (path, init) => {
      if (path === "/api/v1/conversations/preflight")
        return new Promise((resolve) => {
          requests.push({
            signal: init!.signal!,
            resolve: (data) => resolve({ data, response: new Response() })
          });
        });
      bindings = [];
      return { data: init?.body, response: new Response() };
    });
    const view = renderInApp(<SpaceChat />, {
      route: "/spaces/personal/chat",
      appContext: testAppContext({ permissions: ["personal_chat", "personal_skills"] })
    });
    await waitFor(() => expect(requests).toHaveLength(1));
    expect(configurationReads).toBe(1);
    fireEvent.click(screen.getByRole("button", { name: /^Skills/ }));
    const mode = await screen.findByRole("radiogroup", { name: "Läge för Mina svarspreferenser" });
    fireEvent.click(within(mode).getByRole("radio", { name: "Av" }));
    await waitFor(() => expect(configurationReads).toBe(3));
    await waitFor(() => expect(requests).toHaveLength(2));
    expect(requests[0]!.signal.aborted).toBe(true);
    await act(async () =>
      requests[0]!.resolve({
        input_tokens: 0,
        file_tokens: 0,
        prompt_tokens: 9999,
        max_input_tokens: 10000
      })
    );
    expect(screen.queryByRole("button", { name: /^Kontextanvändning:/ })).toBeNull();
    assistant.completion_model = { ...assistant.completion_model, id: "model-2" };
    view.rerender(<SpaceChat />);
    await waitFor(() => expect(requests).toHaveLength(3));
    expect(requests[1]!.signal.aborted).toBe(true);
    await act(async () =>
      requests[2]!.resolve({
        input_tokens: 0,
        file_tokens: 0,
        prompt_tokens: 500,
        skill_context_tokens: 200,
        assistant_attachment_tokens: 300,
        max_input_tokens: 10000
      })
    );
    expect(
      (await screen.findByRole("button", { name: /^Kontextanvändning:/ })).textContent
    ).toMatch(/800 \/ 10.000/);
  });

  it("denies a loaded personal assistant without read access before private queries mount", () => {
    Object.assign(route.space, personalSpace, {
      default_assistant: { ...personalSpace.default_assistant, permissions: [] }
    });
    renderRoute("/spaces/personal/chat?session_id=private-session");
    expect(
      screen.getByRole("heading", { name: "Du har inte åtkomst till den personliga chatten" })
    ).toBeTruthy();
    expect(api.GET).not.toHaveBeenCalled();
    expect(screen.queryByRole("textbox")).toBeNull();
  });

  it("lets the personal assistant's reasoning effort be picked in the model picker and saves it on the assistant", async () => {
    Object.assign(route.space, personalSpace);
    renderRoute("/spaces/personal/chat");

    // The level has a pill and a menu of its own, beside the model's.
    await screen.findByRole("button", { name: "Chattmodell: GPT-5" });
    fireEvent.click(screen.getByRole("button", { name: /^Resonemangsnivå: / }));
    const panel = await screen.findByRole("dialog", { name: "Resonemangsnivå" });
    const levels = within(panel).getByRole("radiogroup", { name: "Resonemangsnivå" });
    fireEvent.click(within(levels).getByRole("radio", { name: "Hög" }));

    await waitFor(() =>
      expect(api.POST).toHaveBeenCalledWith("/api/v1/assistants/{id}/", {
        params: { path: { id: "assistant-1" } },
        body: { completion_model_kwargs: { reasoning_effort: "high" } }
      })
    );
  });

  it("saves a model and a level chosen together in one update", async () => {
    Object.assign(route.space, personalSpace, {
      completion_models: [
        reasoningModel,
        { ...reasoningModel, id: "model-2", name: "o4", nickname: "O4" }
      ]
    });
    // A phone's sheet holds the models and the levels, and stays open between choices.
    setViewport("phone");
    try {
      renderRoute("/spaces/personal/chat");

      fireEvent.click(await screen.findByRole("button", { name: "Chattmodell: GPT-5" }));
      const panel = await screen.findByRole("dialog", { name: "Chattmodell" });
      fireEvent.click(within(panel).getByRole("radio", { name: /O4/ }));
      fireEvent.click(within(panel).getByRole("radio", { name: "Hög" }));

      const saves = () =>
        api.POST.mock.calls.filter(([path]) => path === "/api/v1/assistants/{id}/");
      await waitFor(() => expect(saves()).toHaveLength(1));
      expect(saves()).toEqual([
        [
          "/api/v1/assistants/{id}/",
          {
            params: { path: { id: "assistant-1" } },
            body: {
              completion_model: { id: "model-2" },
              completion_model_kwargs: { reasoning_effort: "high" }
            }
          }
        ]
      ]);
    } finally {
      setViewport("desktop");
    }
  });

  it("holds the save queue, and so a question sent meanwhile, until a picked model is saved", async () => {
    Object.assign(route.space, personalSpace, {
      completion_models: [
        reasoningModel,
        { ...reasoningModel, id: "model-2", name: "o4", nickname: "O4" }
      ]
    });
    let land!: () => void;
    const landed = new Promise<void>((resolve) => (land = resolve));
    api.POST.mockImplementation(async (path, init) => {
      if (path === "/api/v1/assistants/{id}/") await landed;
      return { data: init?.body, response: new Response() };
    });
    try {
      renderRoute("/spaces/personal/chat");

      fireEvent.click(await screen.findByRole("button", { name: "Chattmodell: GPT-5" }));
      const panel = await screen.findByRole("dialog", { name: "Chattmodell" });
      fireEvent.click(within(panel).getByRole("radio", { name: /O4/ }));
      await waitFor(() =>
        expect(api.POST).toHaveBeenCalledWith("/api/v1/assistants/{id}/", expect.anything())
      );
      // Past the rest the picker's own place in the queue is let go: only the save holds it now.
      expect(hasPendingPartnerUpdates()).toBe(true);

      await act(async () => land());
      await waitFor(() => expect(hasPendingPartnerUpdates()).toBe(false));
    } finally {
      land();
    }
  });

  it("puts the personal chat's Skills beside the tools in the composer", async () => {
    Object.assign(route.space, personalSpace);
    renderRoute("/spaces/personal/chat", ["personal_chat", "personal_skills"]);

    const skills = await screen.findByRole("button", { name: /^Skills/ });
    const composer = screen
      .getByRole("textbox", { name: "Fråga Personlig assistent" })
      .closest("[data-clear-of-toasts]") as HTMLElement;
    expect(within(composer).getByRole("button", { name: /^Skills/ })).toBe(skills);
  });

  it("offers no reasoning level when the policy keeps the level fixed", async () => {
    Object.assign(route.space, personalSpace, {
      default_assistant: {
        ...personalSpace.default_assistant,
        effective_config: {
          ...personalSpace.default_assistant.effective_config,
          reasoning_effort_user_configurable: false
        }
      }
    });
    renderRoute("/spaces/personal/chat");
    fireEvent.click(await screen.findByRole("button", { name: "Chattmodell: GPT-5" }));
    const panel = await screen.findByRole("dialog", { name: "Chattmodell" });
    expect(within(panel).getByRole("radio", { name: /GPT-5/, checked: true })).toBeTruthy();
    // Neither a pill nor a list for the level.
    expect(screen.queryByRole("button", { name: /^Resonemangsnivå/ })).toBeNull();
    expect(screen.queryByRole("radiogroup", { name: "Resonemangsnivå" })).toBeNull();
  });

  describe("the specialists on the start view", () => {
    const toolModel = { ...reasoningModel, supports_tool_calling: true };
    const listed = (
      ...items: { id: string; name: string; published?: boolean; specialist_ids?: string[] }[]
    ) => ({
      assistants: { items, count: items.length, permissions: ["read"] },
      group_chats: { items: [], count: 0, permissions: ["read"] }
    });

    it("links an ordinary specialist and leaves out a Help Assistant, whose chat does not open", async () => {
      Object.assign(route.space, {
        organization: true,
        completion_models: [toolModel],
        applications: listed(
          {
            id: "lead",
            name: "Företagslotsen",
            published: true,
            specialist_ids: ["guide", "bygg"]
          },
          { id: "guide", name: "Promptguide", published: true },
          { id: "bygg", name: "Bygglov", published: true },
          { id: "draft", name: "Utkast", published: false }
        )
      });
      const queryClient = testQueryClient();
      queryClient.setQueryData(["assistants", "lead"], {
        ...personalSpace.default_assistant,
        id: "lead",
        name: "Företagslotsen",
        groups: [],
        websites: [],
        integration_knowledge_list: [],
        specialists: [
          { id: "guide", handle: "Promptguide", is_help_assistant: true },
          { id: "bygg", handle: "Bygglov", is_help_assistant: false },
          { id: "draft", handle: "Utkast", is_help_assistant: false }
        ]
      });
      try {
        renderInApp(<SpaceChat />, {
          route: "/spaces/space-1/chat?type=assistant&id=lead",
          queryClient
        });
        const list = await screen.findByRole("list", { name: "Rådfrågar vid behov" });
        const links = within(list).getAllByRole("link");
        expect(links.map((link) => link.textContent)).toEqual(["Bygglov"]);
        expect(links[0]!.getAttribute("href")).toBe("/spaces/space-1/chat?type=assistant&id=bygg");
      } finally {
        route.space.organization = false;
      }
    });

    it("names the specialists of a space's own assistant, those the space lists for the reader", async () => {
      Object.assign(route.space, personalSpace, {
        completion_models: [toolModel],
        applications: listed({ id: "bygg", name: "Bygglov" }),
        default_assistant: {
          ...personalSpace.default_assistant,
          specialists: [
            { id: "bygg", handle: "Bygglov" },
            { id: "utkast", handle: "Utkast" }
          ]
        }
      });
      renderRoute("/spaces/personal/chat", ["personal_chat"]);
      const list = await screen.findByRole("list", { name: "Rådfrågar vid behov" });
      expect(
        within(list)
          .getAllByRole("link")
          .map((link) => link.textContent)
      ).toEqual(["Bygglov"]);
    });

    it("names none while the space's own assistant runs a model that cannot call tools", async () => {
      Object.assign(route.space, personalSpace, {
        completion_models: [{ ...reasoningModel, supports_tool_calling: false }],
        applications: listed({ id: "bygg", name: "Bygglov" }),
        default_assistant: {
          ...personalSpace.default_assistant,
          specialists: [{ id: "bygg", handle: "Bygglov" }]
        }
      });
      renderRoute("/spaces/personal/chat", ["personal_chat"]);
      await screen.findByRole("textbox", { name: "Fråga Personlig assistent" });
      expect(screen.queryByText("Rådfrågar vid behov")).toBeNull();
    });
  });
});
