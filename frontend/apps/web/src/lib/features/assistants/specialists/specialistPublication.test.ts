import { describe, expect, test } from "vitest";
import {
  consultersOf,
  draftSpecialists,
  isDraftSpecialist,
  listNames,
  unpublishImpact,
  type SpaceAssistant,
  type SpecialistSpace
} from "./specialistPublication";

const TOOLS = "model-with-tools";
const NO_TOOLS = "model-without-tools";

function assistant(
  name: string,
  published: boolean,
  specialist_ids: string[] = [],
  completion_model_id: string | null = TOOLS
): SpaceAssistant {
  return { id: name, name, published, specialist_ids, completion_model_id };
}

function space(
  assistants: SpaceAssistant[],
  kind: Partial<Pick<SpecialistSpace, "personal" | "organization">> = {}
): SpecialistSpace {
  return {
    personal: false,
    organization: false,
    completion_models: [
      { id: TOOLS, supports_tool_calling: true },
      { id: NO_TOOLS, supports_tool_calling: false }
    ],
    applications: { assistants },
    ...kind
  };
}

describe("draftSpecialists", () => {
  const hr = assistant("HR", true);
  const it = assistant("IT", false);
  const legal = assistant("Legal", false);

  test("lists the drafts among the specialists, in their configured order", () => {
    const shared = space([hr, it, legal]);
    expect(draftSpecialists(["Legal", "HR", "IT"], shared, true)).toEqual({
      drafts: [legal, it],
      nonePublished: false
    });
  });

  test("says when no specialist is published", () => {
    expect(draftSpecialists(["IT", "Legal"], space([it, legal]), true)?.nonePublished).toBe(true);
  });

  test("is silent when every specialist is published", () => {
    expect(draftSpecialists(["HR"], space([hr]), true)).toBeUndefined();
  });

  test("is silent when the assistant does not consult specialists", () => {
    expect(draftSpecialists(["IT"], space([it]), false)).toBeUndefined();
  });

  test("is silent where no viewers exist", () => {
    expect(draftSpecialists(["IT"], space([it], { personal: true }), true)).toBeUndefined();
    expect(draftSpecialists(["IT"], space([it], { organization: true }), true)).toBeUndefined();
    expect(isDraftSpecialist("IT", space([it], { personal: true }))).toBe(false);
  });

  test("ignores a specialist the space no longer lists", () => {
    expect(draftSpecialists(["gone", "IT"], space([it]), true)).toEqual({
      drafts: [it],
      nonePublished: true
    });
  });
});

describe("unpublishImpact", () => {
  test("names published orchestrators and those left without a published specialist", () => {
    const it = assistant("IT", true);
    const hr = assistant("HR", true);
    const onlyIt = assistant("Desk", true, ["IT"]);
    const both = assistant("Guide", true, ["IT", "HR"]);
    const draftLead = assistant("Draft lead", false, ["IT"]);
    const noTools = assistant("Plain", true, ["IT"], NO_TOOLS);

    const impact = unpublishImpact("IT", space([it, hr, onlyIt, both, draftLead, noTools]));

    expect(impact?.consulters).toEqual([onlyIt, both]);
    expect(impact?.stranded).toEqual([onlyIt]);
  });

  test("an orchestrator whose other specialists are drafts is stranded too", () => {
    const it = assistant("IT", true);
    const draft = assistant("HR", false);
    const lead = assistant("Lead", true, ["HR", "IT"]);
    expect(unpublishImpact("IT", space([it, draft, lead]))?.stranded).toEqual([lead]);
  });

  test("is silent when nobody consults the assistant or no viewers exist", () => {
    const it = assistant("IT", true);
    const lead = assistant("Lead", true, ["IT"]);
    expect(unpublishImpact("IT", space([it]))).toBeUndefined();
    expect(unpublishImpact("IT", space([it, lead], { organization: true }))).toBeUndefined();
  });
});

describe("consultersOf", () => {
  test("lists every assistant that consults it, drafts included", () => {
    const it = assistant("IT", true, ["IT"]);
    const lead = assistant("Lead", false, ["IT"]);
    const other = assistant("Other", true, ["HR"]);
    expect(consultersOf("IT", space([it, lead, other], { personal: true }))).toEqual([lead]);
  });
});

test("listNames joins names the way the locale does", () => {
  const names = [{ name: "A" }, { name: "B" }, { name: "C" }];
  expect(listNames(names, "sv")).toBe("A, B och C");
  expect(listNames(names, "en")).toBe("A, B, and C");
});
