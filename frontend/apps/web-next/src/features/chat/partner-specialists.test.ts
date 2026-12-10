import { describe, expect, it } from "vitest";
import { makeSpace } from "@/features/spaces/testing/space-fixture";
import type { SpaceRouteId } from "@/features/spaces/space";
import { partnerSpecialists } from "./partner-specialists";

describe("partnerSpecialists", () => {
  it("links each specialist to its own chat, by name, with the icon the space lists for it", () => {
    const space = makeSpace({
      assistants: [
        { id: "miljo", name: "Miljö", published: true, icon_id: "icon-miljo" },
        { id: "bygg", name: "Bygglov", published: true, icon_id: null }
      ]
    });
    const { specialists } = partnerSpecialists(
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
    const { specialists } = partnerSpecialists(
      [
        { id: "guide", handle: "Promptguide", is_help_assistant: true },
        { id: "bygg", handle: "Bygglov", is_help_assistant: false }
      ],
      makeSpace({
        assistants: [
          { id: "guide", name: "Promptguide", published: true },
          { id: "bygg", name: "Bygglov", published: true }
        ]
      }),
      "organization" as SpaceRouteId
    );
    expect(specialists.map((specialist) => specialist.href)).toEqual([
      "/spaces/organization/chat?type=assistant&id=bygg"
    ]);
  });

  it("uses the consultable links in a shared chat and keeps private specialists available", () => {
    const space = makeSpace({ assistants: [{ id: "bygg", name: "Bygglov", published: true }] });
    const links = [
      { id: "utkast", handle: "Utkast" },
      { id: "bygg", handle: "Bygglov" }
    ];
    const routeId = "space-1" as SpaceRouteId;
    space.applications!.assistants.items.push({
      ...space.applications!.assistants.items[0]!,
      id: "utkast",
      published: false
    });
    expect(partnerSpecialists(links, space, routeId).specialists.map(({ id }) => id)).toEqual([
      "bygg"
    ]);
    expect(
      partnerSpecialists(links, { ...space, personal: true }, routeId).specialists.map(
        ({ id }) => id
      )
    ).toEqual(["bygg", "utkast"]);
    expect(
      partnerSpecialists(links, space, routeId, ["bygg"]).specialists.map(({ id }) => id)
    ).toEqual(["bygg"]);
  });
  it("offers delegated tools in a draft test only for configured ordinary specialists", () => {
    const space = makeSpace({ assistants: [] });
    const routeId = "space-1" as SpaceRouteId;
    const help = { id: "guide", handle: "Promptguide", is_help_assistant: true };
    expect(partnerSpecialists([help], space, routeId)).toEqual({
      specialists: [],
      hasConfiguredSpecialists: false
    });
    expect(partnerSpecialists([help, { id: "draft", handle: "Utkast" }], space, routeId)).toEqual({
      specialists: [],
      hasConfiguredSpecialists: true
    });
  });
});
