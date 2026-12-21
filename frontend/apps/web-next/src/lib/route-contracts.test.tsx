// @vitest-environment jsdom
import { createRoute, HeadContent, Outlet } from "@tanstack/react-router";
import { act, fireEvent, screen, waitFor } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { ResourceEditor, useEditorField, EditorSaveBar } from "@/features/spaces/resource-editor";
import { renderWithRouter } from "@/test/router";
import { testAppContext, testQueryClient } from "@/test/render";
import { sessionKeys } from "./api/session";
import { resourceTitle, spaceTitle } from "./route-head";
import { requirePermission } from "./route-helpers";

it("uses the deepest title and falls back to its page name with the parent space", async () => {
  const { router } = await renderWithRouter(<HeadContent />, {
    route: "/spaces/personal/assistants/a",
    routes: (root) => {
      const app = createRoute({ getParentRoute: () => root, id: "_app", component: Outlet });
      const space = createRoute({
        getParentRoute: () => app,
        path: "spaces/$spaceId",
        loader: () => ({ name: "Backend name", personal: true, organization: false }),
        head: ({ matches, match }) => spaceTitle(matches, match.context.t),
        component: Outlet
      });
      const resource = createRoute({
        getParentRoute: () => space,
        path: "assistants/$assistantId",
        loader: ({ params }) => (params.assistantId === "missing" ? undefined : { name: "Avtal" }),
        head: resourceTitle("assistants"),
        component: () => <h1>Resource</h1>
      });
      return [app.addChildren([space.addChildren([resource])])];
    }
  });
  await waitFor(() => expect(document.title).toBe("Avtal · Personligt · Eneo"));
  await act(() => router.navigate({ href: "/spaces/personal/assistants/missing" }));
  await waitFor(() => expect(document.title).toBe("Assistenter · Personligt · Eneo"));
  expect(document.querySelectorAll("title")).toHaveLength(1);
});

it("performs the permission redirect as internal navigation", async () => {
  const queryClient = testQueryClient();
  queryClient.setQueryData(sessionKeys.me, testAppContext({ permissions: [] }).user);
  const { router } = await renderWithRouter(null, {
    route: "/admin",
    queryClient,
    routes: (root) => [
      createRoute({
        getParentRoute: () => root,
        path: "/admin",
        beforeLoad: () => requirePermission({ queryClient }, "admin", "/public"),
        component: () => <h1>Administration</h1>
      }),
      createRoute({ getParentRoute: () => root, path: "/public", component: () => <h1>Public</h1> })
    ]
  });
  expect(await screen.findByRole("heading", { name: "Public" })).toBeTruthy();
  expect(router.state.location.pathname).toBe("/public");
  expect(screen.queryByRole("heading", { name: "Administration" })).toBeNull();
});

it("keeps edits on section changes and confirms discarding them before changing the assistant", async () => {
  const save = vi.fn();
  const { router } = await renderWithRouter(null, {
    route: "/assistants/a",
    routes: (root) => {
      const editor = createRoute({
        getParentRoute: () => root,
        path: "/assistants/$assistantId",
        remountDeps: ({ params }) => params.assistantId,
        component: Editor
      });
      function Editor() {
        const { assistantId } = editor.useParams();
        return (
          <ResourceEditor save={save}>
            <Prompt assistantId={assistantId} />
            <EditorSaveBar />
          </ResourceEditor>
        );
      }
      function Prompt({ assistantId }: { assistantId: string }) {
        const field = useEditorField({
          key: "prompt",
          value: "Saved " + assistantId,
          patch: (text) => ({ prompt: { text } })
        });
        return (
          <input
            aria-label="Prompt"
            value={field.value}
            onChange={(event) => field.setValue(event.target.value)}
          />
        );
      }
      return [editor];
    }
  });
  const input = await screen.findByRole("textbox", { name: "Prompt" });
  fireEvent.change(input, { target: { value: "Draft A" } });
  await act(() => router.navigate({ href: "/assistants/a?tab=advanced" }));
  expect(screen.getByRole("textbox", { name: "Prompt" })).toBe(input);
  expect(save).not.toHaveBeenCalled();
  await act(async () => {
    void router.navigate({ href: "/assistants/b" });
  });
  await screen.findByRole("alertdialog");
  expect(screen.getByRole<HTMLInputElement>("textbox", { name: "Prompt" }).value).toBe("Draft A");
  fireEvent.click(screen.getByRole("button", { name: "Lämna utan att spara" }));
  await waitFor(() => expect(router.state.location.pathname).toBe("/assistants/b"));
  expect(save).not.toHaveBeenCalled();
  expect(screen.getByRole<HTMLInputElement>("textbox", { name: "Prompt" }).value).toBe("Saved b");
});
