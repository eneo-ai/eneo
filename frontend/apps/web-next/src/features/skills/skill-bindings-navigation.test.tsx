// @vitest-environment jsdom
import { createRoute } from "@tanstack/react-router";
import { act, fireEvent, screen, waitFor } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { ResourceEditor, EditorSaveBar } from "@/features/spaces/resource-editor";
import { testQueryClient } from "@/test/render";
import { renderWithRouter } from "@/test/router";
import { SkillBindingsEditor } from "./skill-bindings-section";

it.each(["app", "assistant"] as const)(
  "keeps a %s draft across section changes and cancelled departures",
  async (resource) => {
    const queryClient = testQueryClient();
    const key = [resource, "resource", "skills"];
    queryClient.setQueryDefaults(key, { staleTime: Infinity });
    queryClient.setQueryData(key, {
      bindings: [
        {
          skill_id: "notes",
          skill_revision_id: "v1",
          revision_number: 1,
          display_name: "Mötesanteckningar",
          position: 1,
          is_active: true,
          activation_mode: "always",
          source: "space"
        }
      ],
      runtime: null
    });
    const save = vi.fn();
    const { router } = await renderWithRouter(
      <ResourceEditor save={save}>
        <SkillBindingsEditor
          resource={resource}
          resourceId="resource"
          spaceId="space"
          organizationSpace={false}
          canEdit
          canCreate={false}
        />
        <EditorSaveBar />
      </ResourceEditor>,
      {
        queryClient,
        route: "/edit",
        routes: (root) =>
          ["/edit", "/skills"].map((path) =>
            createRoute({ getParentRoute: () => root, path, component: () => null })
          )
      }
    );
    fireEvent.click(await screen.findByRole("button", { name: /Koppla loss Mötesanteckningar/ }));
    const go = async (href: string) =>
      act(async () => {
        void router.navigate({ href });
      });
    await go("/edit?section=content");
    await waitFor(() => expect(router.state.location.searchStr).toBe("?section=content"));
    expect(screen.queryByRole("alertdialog")).toBeNull();
    await go("/skills");
    await screen.findByRole("alertdialog");
    fireEvent.click(screen.getByRole("button", { name: "Avbryt" }));
    await waitFor(() => expect(screen.queryByRole("alertdialog")).toBeNull());
    expect(router.state.location.pathname).toBe("/edit");
    expect(screen.queryByRole("button", { name: /Koppla loss Mötesanteckningar/ })).toBeNull();
    await go("/skills");
    fireEvent.click(await screen.findByRole("button", { name: "Lämna utan att spara" }));
    await waitFor(() => expect(router.state.location.pathname).toBe("/skills"));
    expect(save).not.toHaveBeenCalled();
  }
);
