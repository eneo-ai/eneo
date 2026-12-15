import { describe, expect, it } from "vitest";
import { makeSpace } from "@/features/spaces/testing/space-fixture";
import { specialistNotices, specialistSpace } from "./specialist-publication";

import {
  specialistAvailability,
  type SpecialistSpace
} from "@eneo/eneo-js/assistants/specialist-publication";

const TOOLS = "tools";

function assistant(
  name: string,
  published: boolean,
  configured_specialist_ids: string[] = [],
  model = TOOLS
) {
  return { id: name, name, published, configured_specialist_ids, completion_model_id: model };
}

function space(
  assistants: ReturnType<typeof assistant>[],
  kind: Partial<Pick<SpecialistSpace, "personal">> = {}
): SpecialistSpace {
  return {
    name: "Space",
    personal: false,
    security_classification: null,
    completion_models: [
      { id: TOOLS, can_access: true, supports_tool_calling: true },
      { id: "plain", can_access: true, supports_tool_calling: false }
    ],
    applications: { assistants },
    ...kind
  };
}

// Echoes the key and its values, so assertions read what was asked for.
const t = (key: string, values?: Record<string, string>) =>
  values ? `${key}(${Object.values(values).join("|")})` : key;

describe("publication notices", () => {
  const lead = assistant("Lead", false, ["IT", "HR"]);
  const it_ = assistant("IT", false);
  const hr = assistant("HR", true);

  it("lists the drafts when publishing an orchestrator", () => {
    expect(specialistNotices(lead, "publish", space([lead, it_, hr]), t, "sv")).toEqual([
      "specialists_drafts_named(IT)"
    ]);
  });

  it("warns of a refusal when no specialist is published", () => {
    const drafts = space([lead, it_, assistant("HR", false)]);
    expect(specialistNotices(lead, "publish", drafts, t, "sv")).toEqual([
      "specialists_none_available_notice(Lead)"
    ]);
  });

  it("names the orchestrators an unpublished specialist leaves", () => {
    const desk = assistant("Desk", true, ["HR"]);
    const guide = assistant("Guide", true, ["HR", "Other"]);
    const other = assistant("Other", true);
    const plain = assistant("Plain", true, ["HR"], "plain");
    expect(
      specialistNotices(hr, "unpublish", space([hr, desk, guide, other, plain]), t, "sv")
    ).toEqual([
      "specialist_unpublish_consulters(HR|Desk och Guide)",
      "specialist_removal_blocks_chat(Desk)"
    ]);
  });

  it("keeps personal drafts available in chat", () => {
    expect(specialistAvailability(["IT"], space([it_], { personal: true }), true)).toBeUndefined();
  });
});

describe("removal notices", () => {
  it("names the personal chat when it alone uses the assistant being deleted", () => {
    const specialist = assistant("HR", true);
    const personal = specialistSpace(
      makeSpace({
        assistants: [specialist],
        overrides: {
          personal: true,
          default_assistant: {
            id: "default",
            name: "Default",
            specialists: [{ id: specialist.id }]
          }
        }
      })
    );
    expect(specialistNotices(specialist, "delete", personal, t, "sv")).toEqual([
      "assistant_delete_consulters(personal_assistant)"
    ]);
  });

  it("names the assistant left with drafts when the published specialist is deleted", () => {
    const lead = assistant("Lead", true, ["HR", "IT"]);
    const hr = assistant("HR", true);
    const shared = space([lead, hr, assistant("IT", false)]);
    expect(specialistNotices(hr, "delete", shared, t, "en")).toEqual([
      "assistant_delete_consulters(Lead)",
      "specialist_removal_blocks_chat(Lead)"
    ]);
  });
});
