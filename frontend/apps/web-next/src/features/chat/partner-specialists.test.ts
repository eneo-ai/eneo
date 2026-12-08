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

  it("leaves out a Help Assistant, which is never consulted and has no chat of its own", () => {
    const specialists = partnerSpecialists(
      [
        { id: "guide", handle: "Promptguide", is_help_assistant: true },
        { id: "bygg", handle: "Bygglov", is_help_assistant: false }
      ],
      makeSpace({
        assistants: [
          { id: "guide", name: "Promptguide" },
          { id: "bygg", name: "Bygglov" }
        ]
      }),
      "organization" as SpaceRouteId
    );
    expect(specialists.map((specialist) => specialist.href)).toEqual([
      "/spaces/organization/chat?type=assistant&id=bygg"
    ]);
  });

  it("keeps only the specialists the space lists for the reader when asked to", () => {
    const space = makeSpace({ assistants: [{ id: "bygg", name: "Bygglov" }] });
    const links = [
      { id: "utkast", handle: "Utkast" },
      { id: "bygg", handle: "Bygglov" }
    ];
    const routeId = "space-1" as SpaceRouteId;
    expect(partnerSpecialists(links, space, routeId).map(({ id }) => id)).toEqual([
      "bygg",
      "utkast"
    ]);
    expect(
      partnerSpecialists(links, space, routeId, { listedOnly: true }).map(({ id }) => id)
    ).toEqual(["bygg"]);
  });
});
