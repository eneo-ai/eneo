import assert from "node:assert/strict";
import { describe, test } from "node:test";
import {
  publicationAvailability,
  listNames,
  specialistAvailability,
  removalImpact
} from "./specialist-publication.js";

const TOOLS = "model-with-tools";
const NO_TOOLS = "model-without-tools";

function assistant(name, published, configured_specialist_ids = [], completion_model_id = TOOLS) {
  return { id: name, name, published, configured_specialist_ids, completion_model_id };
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
      assert.equal(removalImpact("HR", "unpublish", shared, "en"), undefined);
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
      assert.deepEqual(
        removalImpact("HR", "unpublish", shared, "en")?.stranded,
        qualifies ? "" : "Lead"
      );
    }
  });

  test("is silent when the assistant does not consult specialists", () => {
    assert.equal(specialistAvailability(["IT"], space([it]), false), undefined);
  });

  test("personal chat can consult unpublished specialists", () => {
    assert.equal(specialistAvailability(["IT"], space([it], { personal: true }), true), undefined);
  });

  test("ignores a specialist the space no longer lists", () => {
    assert.deepEqual(specialistAvailability(["gone", "IT"], space([it]), true), {
      drafts: [it],
      noneAvailable: true
    });
  });
});

describe("publicationAvailability", () => {
  const draft = assistant("IT", false);
  const hr = assistant("HR", true);
  test("uses editor links even when the ordinary chat list is empty", () => {
    const lead = { ...assistant("Lead", false, ["IT"]), specialist_ids: [] };
    assert.deepEqual(publicationAvailability("Lead", space([lead, draft])), {
      drafts: [draft],
      noneAvailable: true
    });
  });
  test("does not infer configuration from chat links or other drafts in the space", () => {
    const lead = {
      ...assistant("Lead", false),
      configured_specialist_ids: null,
      specialist_ids: ["IT"]
    };
    assert.equal(publicationAvailability("Lead", space([lead, draft, hr])), undefined);
    assert.equal(removalImpact("IT", "delete", space([lead, draft]), "en"), undefined);
  });
  test("a non-tool model answers on its own", () => {
    assert.equal(
      publicationAvailability("Lead", space([assistant("Lead", false, ["IT"], NO_TOOLS), draft])),
      undefined
    );
  });
});

describe("removalImpact", () => {
  const it = assistant("IT", true);
  const hr = assistant("HR", true);
  const draft = assistant("Draft", false);
  const desk = assistant("Desk", true, ["IT"]);
  const guide = assistant("Guide", true, ["IT", "HR"]);
  const mixed = assistant("Mixed", true, ["IT", "Draft"]);
  const team = space([it, hr, draft, desk, guide, mixed]);

  test("unpublishing keeps the last link and prevents ordinary chat", () => {
    assert.deepEqual(removalImpact("IT", "unpublish", team, "en"), {
      names: "Desk, Guide, and Mixed",
      stranded: "Desk and Mixed"
    });
  });
  test("deleting the last link restores standalone answers, leaving only drafts does not", () => {
    assert.deepEqual(removalImpact("IT", "delete", team, "en"), {
      names: "Desk, Guide, and Mixed",
      stranded: "Mixed"
    });
  });
  test("deleting a draft removes saved links even if that draft was absent from chat", () => {
    assert.deepEqual(removalImpact("Draft", "delete", team, "en"), {
      names: "Mixed",
      stranded: ""
    });
  });
  test("deletion also affects unpublished and non-tool assistants", () => {
    const shared = space([
      it,
      assistant("Draft lead", false, ["IT"]),
      assistant("Plain", true, ["IT"], NO_TOOLS)
    ]);
    assert.equal(removalImpact("IT", "unpublish", shared, "en"), undefined);
    assert.deepEqual(removalImpact("IT", "delete", shared, "en"), {
      names: "Draft lead and Plain",
      stranded: ""
    });
  });
  test("personal chat still uses drafts", () => {
    assert.equal(
      removalImpact("IT", "unpublish", space([it, desk], { personal: true }), "sv"),
      undefined
    );
  });
});

test("listNames joins names the way the locale does", () => {
  const names = [{ name: "A" }, { name: "B" }, { name: "C" }];
  assert.equal(listNames(names, "sv"), "A, B och C");
  assert.equal(listNames(names, "en"), "A, B, and C");
});
