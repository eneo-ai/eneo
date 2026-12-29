// @vitest-environment jsdom
import { createRoute, HeadContent, Outlet } from "@tanstack/react-router";
import { act, fireEvent, screen, waitFor } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { ResourceEditor, useEditorField, EditorSaveBar } from "@/features/spaces/resource-editor";
import { renderWithRouter } from "@/test/router";
import { testAppContext, testQueryClient } from "@/test/render";
import { EneoApiError } from "./api/errors";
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

async function openEditor() {
  const save = vi.fn();
  const discard = vi.fn();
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
          patch: (text) => ({ prompt: { text } }),
          onDiscard: discard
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
  return { input, router, save, discard };
}

it("keeps edits on section changes and confirms discarding them before changing the assistant", async () => {
  const { input, router, save } = await openEditor();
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

it("waits for the pending save on navigation and keeps a failed draft available for retry", async () => {
  const { input, router, save } = await openEditor();
  const pending = Promise.withResolvers<void>();
  save.mockReturnValueOnce(pending.promise);
  fireEvent.change(input, { target: { value: "Sent" } });
  fireEvent.click(screen.getByRole("button", { name: "Spara" }));
  fireEvent.change(input, { target: { value: "Later" } });
  await act(async () => {
    void router.navigate({ href: "/assistants/b" });
  });
  const dialog = await screen.findByRole("alertdialog", { name: "Sparningen pågår" });
  expect(dialog.textContent).toContain("Ändringar du gjort efter");
  expect(screen.queryByRole("button", { name: "Lämna utan att spara" })).toBeNull();
  await act(async () => pending.reject(new Error("offline")));
  await screen.findByRole("button", { name: "Lämna utan att spara" });
  fireEvent.click(screen.getByRole("button", { name: "Avbryt" }));
  await waitFor(() => expect(screen.queryByRole("alertdialog")).toBeNull());
  expect(router.state.location.pathname).toBe("/assistants/a");
  expect(screen.getByRole<HTMLInputElement>("textbox", { name: "Prompt" }).value).toBe("Later");
  fireEvent.click(screen.getByRole("button", { name: "Spara" }));
  expect(save).toHaveBeenLastCalledWith({ prompt: { text: "Later" } });
});

it("continues a blocked departure when the submitted edit succeeds with no newer changes", async () => {
  const { input, router, save } = await openEditor();
  const pending = Promise.withResolvers<void>();
  save.mockReturnValueOnce(pending.promise);
  fireEvent.change(input, { target: { value: "Sent" } });
  fireEvent.click(screen.getByRole("button", { name: "Spara" }));
  await act(async () => {
    void router.navigate({ href: "/assistants/b" });
  });
  await screen.findByRole("alertdialog", { name: "Sparningen pågår" });
  expect(router.state.location.pathname).toBe("/assistants/a");
  await act(async () => pending.resolve());
  await waitFor(() => expect(router.state.location.pathname).toBe("/assistants/b"));
  expect(save).toHaveBeenCalledTimes(1);
});

it.each([
  { outcome: "rejection", error: new EneoApiError("invalid", { status: 422 }), releases: 1 },
  { outcome: "lost response", error: new Error("offline"), releases: 0 }
])(
  "only releases abandoned uploads after a definite rejection ($outcome)",
  async ({ error, releases }) => {
    const { input, router, save, discard } = await openEditor();
    const pending = Promise.withResolvers<void>();
    save.mockReturnValueOnce(pending.promise);
    fireEvent.change(input, { target: { value: "Sent" } });
    fireEvent.click(screen.getByRole("button", { name: "Spara" }));
    await act(async () => {
      void router.navigate({ href: "/assistants/b" });
    });
    fireEvent.click(await screen.findByRole("button", { name: "Lämna ändå" }));
    await waitFor(() => expect(router.state.location.pathname).toBe("/assistants/b"));
    expect(discard).not.toHaveBeenCalled();
    await act(async () => pending.reject(error));
    expect(discard).toHaveBeenCalledTimes(releases);
    expect(screen.getByRole<HTMLInputElement>("textbox", { name: "Prompt" }).value).toBe("Saved b");
  }
);
