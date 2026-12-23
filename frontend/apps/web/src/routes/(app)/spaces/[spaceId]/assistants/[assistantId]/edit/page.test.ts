import type { ResourcePermission } from "@eneo/eneo-js";
import { describe, expect, test, vi } from "vitest";
import { emptySkillBindingCatalogPage } from "$lib/features/skills/skillBindingCatalog";
import { SKILL_CATALOG_PAGE_SIZE, emptySkillCatalogPage } from "$lib/features/skills/skillCatalog";
import { load } from "./+page";

const READ_SKILL_PERMISSION: ResourcePermission = "read";
const USE_SKILLS_USER = { roles: [{ permissions: ["skills"] }] };
const OWN_SKILLS_ONLY_USER = { roles: [{ permissions: ["personal_chat", "personal_skills"] }] };

describe("Assistant edit loader", () => {
  test("loads Skill bindings for a reader of a non-default Assistant", async () => {
    const configuration = {
      bindings: [
        {
          skill_id: "skill-1",
          skill_revision_id: "revision-1",
          activation_mode: "on_demand"
        }
      ],
      runtime: {
        effective_model_id: "model-1",
        effective_mode: "selective",
        fallback_reason: null,
        skill_context_tokens: 100,
        skill_context_token_limit: 800,
        token_count_source: "litellm"
      }
    };
    const skills = emptySkillBindingCatalogPage();
    const listSkills = vi.fn().mockResolvedValue(emptySkillCatalogPage());
    const listCatalogue = vi.fn().mockResolvedValue({ items: [], next_cursor: null });
    const getAssistantConfiguration = vi.fn().mockResolvedValue(configuration);
    const event = {
      depends: vi.fn(),
      params: { assistantId: "assistant-1" },
      parent: vi.fn().mockResolvedValue({
        user: USE_SKILLS_USER,
        currentSpace: {
          id: "space-1",
          organization: false,
          default_assistant: { id: "default-assistant" },
          skill_permissions: [READ_SKILL_PERMISSION]
        },
        eneo: {
          documentTemplates: { listAvailable: vi.fn().mockResolvedValue({ items: [] }) },
          models: { list: vi.fn().mockResolvedValue({ rerankModels: [] }) },
          assistants: {
            get: vi.fn().mockResolvedValue({ id: "assistant-1" }),
            listMCPServers: vi.fn().mockResolvedValue({ items: [] }),
            getWidgetStatus: vi.fn().mockResolvedValue({ serves_active_widget: false })
          },
          helpAssistants: {
            runs: { availability: vi.fn().mockResolvedValue(null) }
          },
          skills: {
            list: listSkills,
            catalogue: { list: listCatalogue },
            getAssistantConfiguration
          }
        }
      })
    };

    const result = await load(event as never);

    expect(getAssistantConfiguration).toHaveBeenCalledWith({
      spaceId: "space-1",
      assistantId: "assistant-1"
    });
    expect(result.skillBindings).toEqual(configuration.bindings);
    expect(result.skillRuntime).toEqual(configuration.runtime);
    expect(result.skills).toEqual(skills);
    expect(listSkills).toHaveBeenCalledWith({
      spaceId: "space-1",
      limit: SKILL_CATALOG_PAGE_SIZE,
      cursor: null,
      query: null
    });
  });

  test("keeps direct Skills disabled for the personal default Assistant", async () => {
    const list = vi.fn();
    const getAssistantConfiguration = vi.fn();
    const event = {
      depends: vi.fn(),
      params: { assistantId: "default-assistant" },
      parent: vi.fn().mockResolvedValue({
        user: USE_SKILLS_USER,
        currentSpace: {
          id: "personal-space",
          personal: true,
          default_assistant: { id: "default-assistant" },
          skill_permissions: [READ_SKILL_PERMISSION]
        },
        eneo: {
          documentTemplates: { listAvailable: vi.fn().mockResolvedValue({ items: [] }) },
          models: { list: vi.fn().mockResolvedValue({ rerankModels: [] }) },
          assistants: {
            get: vi.fn().mockResolvedValue({ id: "default-assistant" }),
            listMCPServers: vi.fn().mockResolvedValue({ items: [] }),
            getWidgetStatus: vi.fn().mockResolvedValue({ serves_active_widget: false })
          },
          helpAssistants: {
            runs: { availability: vi.fn().mockResolvedValue(null) }
          },
          skills: { list, getAssistantConfiguration }
        }
      })
    };

    const result = await load(event as never);

    expect(result.supportsDirectSkills).toBe(false);
    expect(result.skills).toEqual(emptySkillBindingCatalogPage());
    expect(result.skillBindings).toEqual([]);
    expect(result.skillRuntime).toBeNull();
    expect(list).not.toHaveBeenCalled();
    expect(getAssistantConfiguration).not.toHaveBeenCalled();
  });

  test("loads direct Skills for a shared default Assistant", async () => {
    const localSkills = {
      ...emptySkillCatalogPage(),
      items: [{ id: "skill-1" }],
      total_count: 1
    };
    const skills = {
      ...emptySkillBindingCatalogPage(),
      items: localSkills.items.map((skill) => ({ ...skill, source: "space" as const })),
      count: 1
    };
    const configuration = {
      bindings: [
        {
          skill_id: "skill-1",
          skill_revision_id: "revision-1",
          activation_mode: "always"
        }
      ],
      runtime: null
    };
    const list = vi.fn().mockResolvedValue(localSkills);
    const listCatalogue = vi.fn().mockResolvedValue({ items: [], next_cursor: null });
    const getAssistantConfiguration = vi.fn().mockResolvedValue(configuration);
    const event = {
      depends: vi.fn(),
      params: { assistantId: "default-assistant" },
      parent: vi.fn().mockResolvedValue({
        user: USE_SKILLS_USER,
        currentSpace: {
          id: "shared-space",
          personal: false,
          default_assistant: { id: "default-assistant" },
          skill_permissions: [READ_SKILL_PERMISSION]
        },
        eneo: {
          documentTemplates: { listAvailable: vi.fn().mockResolvedValue({ items: [] }) },
          models: { list: vi.fn().mockResolvedValue({ rerankModels: [] }) },
          assistants: {
            get: vi.fn().mockResolvedValue({ id: "default-assistant" }),
            listMCPServers: vi.fn().mockResolvedValue({ items: [] }),
            getWidgetStatus: vi.fn().mockResolvedValue({ serves_active_widget: false })
          },
          helpAssistants: {
            runs: { availability: vi.fn().mockResolvedValue(null) }
          },
          skills: {
            list,
            catalogue: { list: listCatalogue },
            getAssistantConfiguration
          }
        }
      })
    };

    const result = await load(event as never);

    expect(result.supportsDirectSkills).toBe(true);
    expect(result.skills).toEqual(skills);
    expect(result.skillBindings).toEqual(configuration.bindings);
    expect(result.skillRuntime).toBeNull();
    expect(list).toHaveBeenCalledWith({
      spaceId: "shared-space",
      limit: SKILL_CATALOG_PAGE_SIZE,
      cursor: null,
      query: null
    });
    expect(getAssistantConfiguration).toHaveBeenCalledWith({
      spaceId: "shared-space",
      assistantId: "default-assistant"
    });
  });

  test("hides Skills on other personal Assistants without Use Skills", async () => {
    const list = vi.fn();
    const getAssistantConfiguration = vi.fn();
    const event = {
      depends: vi.fn(),
      params: { assistantId: "assistant-1" },
      parent: vi.fn().mockResolvedValue({
        user: OWN_SKILLS_ONLY_USER,
        currentSpace: {
          id: "personal-space",
          personal: true,
          default_assistant: { id: "default-assistant" },
          skill_permissions: [READ_SKILL_PERMISSION]
        },
        eneo: {
          documentTemplates: { listAvailable: vi.fn().mockResolvedValue({ items: [] }) },
          models: { list: vi.fn().mockResolvedValue({ rerankModels: [] }) },
          assistants: {
            get: vi.fn().mockResolvedValue({ id: "assistant-1" }),
            listMCPServers: vi.fn().mockResolvedValue({ items: [] }),
            getWidgetStatus: vi.fn().mockResolvedValue({ serves_active_widget: false })
          },
          helpAssistants: {
            runs: { availability: vi.fn().mockResolvedValue(null) }
          },
          skills: { list, getAssistantConfiguration }
        }
      })
    };

    const result = await load(event as never);

    expect(result.supportsDirectSkills).toBe(true);
    expect(result.canUseSkills).toBe(false);
    expect(list).not.toHaveBeenCalled();
    expect(getAssistantConfiguration).not.toHaveBeenCalled();
  });
});

describe("Assistant edit loader and web widgets", () => {
  function widgetEvent(getWidgetStatus: ReturnType<typeof vi.fn>) {
    const list = vi.fn();
    const event = {
      depends: vi.fn(),
      params: { assistantId: "assistant-1" },
      parent: vi.fn().mockResolvedValue({
        // An assistant editor without the widgets or admin permission.
        user: { roles: [{ permissions: ["assistants"] }], predefined_roles: [] },
        currentSpace: {
          id: "space-1",
          organization: false,
          default_assistant: { id: "default-assistant" },
          skill_permissions: []
        },
        eneo: {
          documentTemplates: { listAvailable: vi.fn().mockResolvedValue({ items: [] }) },
          models: { list: vi.fn().mockResolvedValue({ rerankModels: [] }) },
          assistants: {
            get: vi.fn().mockResolvedValue({ id: "assistant-1" }),
            listMCPServers: vi.fn().mockResolvedValue({ items: [] }),
            getWidgetStatus
          },
          helpAssistants: { runs: { availability: vi.fn().mockResolvedValue(null) } },
          widgets: { list }
        }
      })
    };
    return { event, list };
  }

  test("an editor without widget access learns that an active widget publishes the assistant", async () => {
    const getWidgetStatus = vi.fn().mockResolvedValue({ serves_active_widget: true });
    const { event, list } = widgetEvent(getWidgetStatus);
    const result = await load(event as never);
    expect(getWidgetStatus).toHaveBeenCalledWith({ id: "assistant-1" });
    expect(result.servesActiveWidget).toBe(true);
    expect(list).not.toHaveBeenCalled();
  });

  test.each(["unavailable", "unknown"])(
    "carries a linked widget's %s status to the editor",
    async (exposure) => {
      const { event, list } = widgetEvent(
        vi.fn().mockResolvedValue({
          widget_exposure: exposure,
          serves_active_widget: false
        })
      );
      expect((await load(event as never)).widgetExposure).toBe(exposure);
      expect(list).not.toHaveBeenCalled();
    }
  );

  test("no active widget, no notice", async () => {
    const { event } = widgetEvent(vi.fn().mockResolvedValue({ serves_active_widget: false }));
    expect((await load(event as never)).servesActiveWidget).toBe(false);
  });

  test("a failed status check claims nothing and keeps the page loading", async () => {
    const { event } = widgetEvent(vi.fn().mockRejectedValue(new Error("offline")));
    expect((await load(event as never)).servesActiveWidget).toBeNull();
  });
});
