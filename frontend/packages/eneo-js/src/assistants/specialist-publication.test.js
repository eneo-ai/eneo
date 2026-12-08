import assert from "node:assert/strict";
import { describe, test } from "node:test";
import {
  listConsulterNames,
  isDraftSpecialist,
  listNames,
  specialistAvailability,
  unpublishImpact
} from "./specialist-publication.js";

const TOOLS = "model-with-tools";
const NO_TOOLS = "model-without-tools";

function assistant(name, published, specialist_ids = [], completion_model_id = TOOLS) {
  return { id: name, name, published, specialist_ids, completion_model_id };
}

function space(assistants, kind = {}) {
  return {
    name: "Space",
    personal: false,
    organization: false,
    security_classification: null,
    completion_models: [
      { id: TOOLS, can_access: true, supports_tool_calling: true },
      { id: NO_TOOLS, can_access: true, supports_tool_calling: false }
    ],
    applications: { assistants },
    ...kind
  };
}

describe("specialistAvailability", () => {
  const hr = assistant("HR", true);
  const it = assistant("IT", false);
  const legal = assistant("Legal", false);

  test("lists the drafts among the specialists, in their configured order", () => {
    const shared = space([hr, it, legal]);
    assert.deepEqual(specialistAvailability(["Legal", "HR", "IT"], shared, true), {
      drafts: [legal, it],
      noneAvailable: false
    });
  });

  test("says when no specialist is published", () => {
    assert.equal(
      specialistAvailability(["IT", "Legal"], space([it, legal]), true)?.noneAvailable,
      true
    );
  });

  test("a published specialist needs an accessible model in the space, including when there are no drafts", () => {
    const lead = assistant("Lead", true, ["IT", "HR"]);
    for (const model of [null, "model-outside-space", "inaccessible-model"]) {
      const unavailable = assistant("HR", true, [], model);
      const shared = space([lead, it, unavailable]);
      shared.completion_models.push({
        id: "inaccessible-model",
        can_access: false,
        supports_tool_calling: true
      });
      assert.deepEqual(specialistAvailability(["IT", "HR"], shared, true), {
        drafts: [it],
        noneAvailable: true
      });
      assert.deepEqual(specialistAvailability(["HR"], shared, true), {
        drafts: [],
        noneAvailable: true
      });
      assert.equal(unpublishImpact("HR", shared), undefined);
    }
    const available = assistant("HR", true, [], NO_TOOLS);
    assert.deepEqual(specialistAvailability(["IT", "HR"], space([it, available]), true), {
      drafts: [it],
      noneAvailable: false
    });
    assert.equal(specialistAvailability([], space([it, available]), true), undefined);
  });

  test("is silent when every specialist is published", () => {
    assert.equal(specialistAvailability(["HR"], space([hr]), true), undefined);
  });

  test("publishing and unpublishing count only models qualified for the space", () => {
    const lead = assistant("Lead", true, ["HR", "IT"]);
    const hr = assistant("HR", true);
    const it = assistant("IT", true, [], NO_TOOLS);
    for (const classification of [
      null,
      { security_level: 1 },
      { security_level: 2 },
      { security_level: 3 }
    ]) {
      const shared = space([lead, hr, it], {
        security_classification: { security_level: 2 },
        completion_models: [
          {
            id: TOOLS,
            can_access: true,
            supports_tool_calling: true,
            security_classification: { security_level: 2 }
          },
          {
            id: NO_TOOLS,
            can_access: true,
            supports_tool_calling: false,
            security_classification: classification
          }
        ]
      });
      const qualifies = classification !== null && classification.security_level >= 2;
      assert.deepEqual(
        specialistAvailability(["IT"], shared, true),
        qualifies ? undefined : { drafts: [], noneAvailable: true }
      );
      assert.deepEqual(unpublishImpact("HR", shared)?.stranded, qualifies ? [] : [lead]);
    }
  });

  test("is silent when the assistant does not consult specialists", () => {
    assert.equal(specialistAvailability(["IT"], space([it]), false), undefined);
  });

  test("is silent where no viewers exist", () => {
    assert.equal(specialistAvailability(["IT"], space([it], { personal: true }), true), undefined);
    assert.equal(
      specialistAvailability(["IT"], space([it], { organization: true }), true),
      undefined
    );
    assert.equal(isDraftSpecialist("IT", space([it], { personal: true })), false);
  });

  test("ignores a specialist the space no longer lists", () => {
    assert.deepEqual(specialistAvailability(["gone", "IT"], space([it]), true), {
      drafts: [it],
      noneAvailable: true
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

    assert.deepEqual(impact?.consulters, [onlyIt, both]);
    assert.deepEqual(impact?.stranded, [onlyIt]);
  });

  test("an orchestrator whose other specialists are drafts is stranded too", () => {
    const it = assistant("IT", true);
    const draft = assistant("HR", false);
    const lead = assistant("Lead", true, ["HR", "IT"]);
    assert.deepEqual(unpublishImpact("IT", space([it, draft, lead]))?.stranded, [lead]);
  });

  test("is silent when nobody consults the assistant or no viewers exist", () => {
    const it = assistant("IT", true);
    const lead = assistant("Lead", true, ["IT"]);
    assert.equal(unpublishImpact("IT", space([it])), undefined);
    assert.equal(unpublishImpact("IT", space([it, lead], { organization: true })), undefined);
  });
});

describe("listConsulterNames", () => {
  test("lists every assistant that consults it, drafts included", () => {
    const it = assistant("IT", true, ["IT"]);
    const lead = assistant("Lead", false, ["IT"]);
    const other = assistant("Other", true, ["HR"]);
    assert.equal(
      listConsulterNames(
        "IT",
        space([it, lead, other], { personal: true }),
        "en",
        () => "Personal assistant"
      ),
      "Lead"
    );
  });
});

test("listNames joins names the way the locale does", () => {
  const names = [{ name: "A" }, { name: "B" }, { name: "C" }];
  assert.equal(listNames(names, "sv"), "A, B och C");
  assert.equal(listNames(names, "en"), "A, B, and C");
});
