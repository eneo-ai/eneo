import { describe, expect, it } from "vitest";
import { makeSpace } from "@/features/spaces/testing/space-fixture";
import { specialistRelations } from "./specialists";

const models = [
  { id: "tools", name: "gpt-tools", supports_tool_calling: true },
  { id: "plain", name: "gpt-plain", supports_tool_calling: false }
];

function space(assistants: unknown[]) {
  return makeSpace({ assistants, overrides: { completion_models: models } });
}

const names = (items: { name: string }[]) => items.map((item) => item.name);

describe("specialistRelations", () => {
  it("names both directions, by name", () => {
    const relations = specialistRelations(
      space([
        {
          id: "lead",
          name: "Företagslotsen",
          completion_model_id: "tools",
          specialist_ids: ["miljo", "bygg"]
        },
        { id: "bygg", name: "Bygglov", completion_model_id: "tools", specialist_ids: [] },
        { id: "miljo", name: "Miljö", completion_model_id: "plain" }
      ])
    );
    expect(names(relations.consults("lead"))).toEqual(["Bygglov", "Miljö"]);
    expect(names(relations.consultedBy("bygg"))).toEqual(["Företagslotsen"]);
    expect(relations.consults("bygg")).toEqual([]);
    expect(relations.consultedBy("lead")).toEqual([]);
  });

  it("lets one assistant be a specialist of several and consult others itself", () => {
    const relations = specialistRelations(
      space([
        { id: "a", name: "Arkiv", completion_model_id: "tools", specialist_ids: ["c"] },
        { id: "b", name: "Bygg", completion_model_id: "tools", specialist_ids: ["c", "a"] },
        { id: "c", name: "Juridik", completion_model_id: "tools", specialist_ids: [] }
      ])
    );
    expect(names(relations.consultedBy("c"))).toEqual(["Arkiv", "Bygg"]);
    expect(names(relations.consults("a"))).toEqual(["Juridik"]);
    expect(names(relations.consultedBy("a"))).toEqual(["Bygg"]);
  });

  it("an assistant whose model cannot call tools answers alone and has no specialists", () => {
    const relations = specialistRelations(
      space([
        { id: "lead", name: "Lotsen", completion_model_id: "plain", specialist_ids: ["s"] },
        { id: "gone", name: "Utan modell", completion_model_id: null, specialist_ids: ["s"] },
        { id: "s", name: "Specialist", completion_model_id: "tools" }
      ])
    );
    expect(relations.answersAlone("lead")).toBe(true);
    expect(relations.answersAlone("gone")).toBe(true);
    expect(relations.consults("lead")).toEqual([]);
    expect(relations.consultedBy("s")).toEqual([]);
    expect(relations.answersAlone("s")).toBe(false);
  });

  it("leaves out a specialist the reader is not given", () => {
    const relations = specialistRelations(
      space([
        { id: "lead", name: "Lotsen", completion_model_id: "tools", specialist_ids: ["hidden"] }
      ])
    );
    expect(relations.consults("lead")).toEqual([]);
    expect(relations.answersAlone("lead")).toBe(false);
  });
});
