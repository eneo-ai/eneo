import { describe, expect, it } from "vitest";
import type { IntegrationKnowledge } from "@/features/knowledge/knowledge";
import { makeIntegration } from "@/features/spaces/testing/space-fixture";
import { partnerKnowledge } from "./partner-knowledge";

const integration = (overrides: Record<string, unknown>) =>
  makeIntegration(overrides) as unknown as IntegrationKnowledge;

describe("partnerKnowledge", () => {
  it("names every kind of knowledge an assistant has", () => {
    expect(
      partnerKnowledge({
        groups: [{ id: "g1", name: "Upphandling" }],
        websites: [
          { id: "w1", name: "LOU-vägledning", url: "https://www.riksdagen.se" },
          { id: "w2", name: " ", url: "https://www.upphandlingsmyndigheten.se" }
        ],
        integration_knowledge_list: [
          integration({ id: "i1", name: "Styrdokument" }),
          integration({ id: "i2", name: "Handbok", integration_type: "confluence" })
        ]
      })
    ).toEqual([
      { id: "g1", name: "Upphandling", kind: "collection" },
      { id: "w1", name: "LOU-vägledning", kind: "website" },
      { id: "w2", name: "https://www.upphandlingsmyndigheten.se", kind: "website" },
      { id: "i1", name: "Styrdokument", kind: "sharepoint", itemIds: ["i1"] },
      { id: "i2", name: "Handbok", kind: "confluence", itemIds: ["i2"] }
    ]);
  });

  it("names what was imported from SharePoint together as the one source it is elsewhere", () => {
    const together = { wrapper_id: "import-1", wrapper_name: "Byggnad" };
    expect(
      partnerKnowledge({
        integration_knowledge_list: [
          integration({ id: "i1", name: "Bygglov", ...together }),
          integration({ id: "i2", name: "Detaljplaner", ...together })
        ]
      })
    ).toEqual([{ id: "import-1", name: "Byggnad", kind: "sharepoint", itemIds: ["i1", "i2"] }]);
  });

  it("keeps the assistant's order, so the first one named is the first it was given", () => {
    const together = { wrapper_id: "import-1", wrapper_name: "Byggnad" };
    const names = partnerKnowledge({
      integration_knowledge_list: [
        integration({ id: "i1", name: "Bygglov", ...together }),
        integration({ id: "i2", name: "Avtal" }),
        integration({ id: "i3", name: "Detaljplaner", ...together })
      ]
    }).map((origin) => origin.name);
    expect(names).toEqual(["Byggnad", "Avtal"]);
  });

  it("has nothing to name for an assistant without knowledge", () => {
    expect(partnerKnowledge({})).toEqual([]);
    expect(
      partnerKnowledge({ groups: null, websites: null, integration_knowledge_list: null })
    ).toEqual([]);
  });
});
