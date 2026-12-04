import { describe, expect, it } from "vitest";
import { makeSpace } from "@/features/spaces/testing/space-fixture";
import type { SpaceRouteId } from "@/features/spaces/space";
import { partnerSpecialists } from "./partner-specialists";

describe("partnerSpecialists", () => {
  it("links each specialist to its own chat, by name, with the icon the space lists for it", () => {
    const space = makeSpace({
      assistants: [
        { id: "miljo", name: "Miljö", icon_id: "icon-miljo" },
        { id: "bygg", name: "Bygglov", icon_id: null }
      ]
    });
    const specialists = partnerSpecialists(
      [
        { id: "miljo", handle: "Miljö", default_description: null, user_description: null },
        { id: "bygg", handle: "Bygglov", default_description: null, user_description: null }
      ],
      space,
      "space-1" as SpaceRouteId
    );
    expect(specialists).toEqual([
      {
        id: "bygg",
        name: "Bygglov",
        iconId: null,
        href: "/spaces/space-1/chat?type=assistant&id=bygg"
      },
      {
        id: "miljo",
        name: "Miljö",
        iconId: "icon-miljo",
        href: "/spaces/space-1/chat?type=assistant&id=miljo"
      }
    ]);
  });
});
