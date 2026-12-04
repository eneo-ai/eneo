import { describe, expect, it } from "vitest";
import { deletionNotices, moveNotices, publicationNotices } from "./specialist-publication";

import {
  specialistAvailability,
  type SpecialistSpace
} from "@eneo/eneo-js/assistants/specialist-publication";

const TOOLS = "tools";

function assistant(name: string, published: boolean, specialist_ids: string[] = [], model = TOOLS) {
  return { id: name, name, published, specialist_ids, completion_model_id: model };
}

function space(
  assistants: ReturnType<typeof assistant>[],
  kind: Partial<Pick<SpecialistSpace, "personal" | "organization">> = {}
): SpecialistSpace {
  return {
    personal: false,
    organization: false,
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

describe("publicationNotices", () => {
  const lead = assistant("Lead", false, ["IT", "HR"]);
  const it_ = assistant("IT", false);
  const hr = assistant("HR", true);

  it("lists the drafts when publishing an orchestrator", () => {
    expect(publicationNotices(lead, space([lead, it_, hr]), t, "sv")).toEqual([
      "specialists_drafts_notice(IT)"
    ]);
  });

  it("warns of a refusal when no specialist is published", () => {
    const drafts = space([lead, it_, assistant("HR", false)]);
    expect(publicationNotices(lead, drafts, t, "sv")).toEqual([
      "specialists_none_available_notice(Lead)"
    ]);
  });

  it("names the orchestrators an unpublished specialist leaves", () => {
    const desk = assistant("Desk", true, ["HR"]);
    const guide = assistant("Guide", true, ["HR", "Other"]);
    const other = assistant("Other", true);
    const plain = assistant("Plain", true, ["HR"], "plain");
    expect(publicationNotices(hr, space([hr, desk, guide, other, plain]), t, "sv")).toEqual([
      "specialist_unpublish_consulters(HR|Desk och Guide)",
      "specialist_unpublish_stranded(Desk)"
    ]);
  });

  it("says nothing where no viewers exist", () => {
    expect(publicationNotices(lead, space([lead, it_], { organization: true }), t, "sv")).toEqual(
      []
    );
    expect(specialistAvailability(["IT"], space([it_], { personal: true }), true)).toBeUndefined();
  });
});

describe("removal notices", () => {
  it("name every consulter and the moved assistant's own specialists", () => {
    const lead = assistant("Lead", false, ["IT"]);
    const it_ = assistant("IT", true, ["HR"]);
    const shared = space([lead, it_, assistant("HR", true)], { personal: true });
    expect(deletionNotices(it_, shared, t, "en")).toEqual(["assistant_delete_consulters(Lead)"]);
    expect(moveNotices(it_, shared, t, "en")).toEqual([
      "assistant_move_consulters(Lead)",
      "assistant_move_own_specialists"
    ]);
    expect(deletionNotices(lead, shared, t, "en")).toEqual([]);
  });
});
