// @vitest-environment jsdom
import { cleanup, fireEvent, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { renderInApp } from "@/test/render";
import { browserApi } from "@/lib/api/browser";
import { PublishDialog } from "./publish-dialog";

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

function show(pending: boolean, onOpenChange = vi.fn()) {
  renderInApp(
    <PublishDialog
      open
      onOpenChange={onOpenChange}
      name="Avtalsguiden"
      published={false}
      pending={pending}
      publishHint="Synlig för alla i ytan."
      onConfirm={() => {}}
    />
  );
  return onOpenChange;
}

it("stays open on Escape while publishing", async () => {
  const onOpenChange = show(true);
  const dialog = await screen.findByRole("alertdialog", { name: /Avtalsguiden/ });

  fireEvent.keyDown(dialog, { key: "Escape" });

  expect(onOpenChange).not.toHaveBeenCalled();
  expect(screen.getByText("Synlig för alla i ytan.")).toBeDefined();
});

it("closes on Escape when idle", async () => {
  const onOpenChange = show(false);

  fireEvent.keyDown(await screen.findByRole("alertdialog"), { key: "Escape" });

  await waitFor(() => expect(onOpenChange).toHaveBeenCalledWith(false));
});

it("warns before publishing a linked draft and checks again when reopened", async () => {
  const request = vi.spyOn(browserApi, "GET").mockResolvedValue({
    data: { serves_active_widget: false, exposed_on_publication: true },
    response: new Response()
  });
  const dialog = (
    <PublishDialog
      open
      onOpenChange={() => {}}
      name="Biblioteket"
      assistantId="specialist"
      notices={["Biblioteket kan inte svara i vanliga chattar."]}
      published={false}
      pending={false}
      onConfirm={() => {}}
    />
  );
  const first = renderInApp(dialog);
  expect(
    screen.getByRole("alertdialog", { description: /Biblioteket kan inte svara/ })
  ).toBeTruthy();
  expect(await screen.findByText(/När du publicerar assistenten/)).toBeTruthy();
  first.unmount();
  request.mockRejectedValue(new Error("offline"));
  renderInApp(dialog);
  expect(await screen.findByText(/Om en aktiv widget/)).toBeTruthy();
});

it("warns before unpublishing an assistant used by a live widget", async () => {
  vi.spyOn(browserApi, "GET").mockResolvedValue({
    data: { serves_active_widget: true, widget_exposure: "active" },
    response: new Response()
  });
  renderInApp(
    <PublishDialog
      open
      onOpenChange={() => {}}
      name="Biblioteket"
      assistantId="specialist"
      published
      pending={false}
      onConfirm={() => {}}
    />
  );
  expect(await screen.findByText(/enda tillgängliga specialist/)).toBeTruthy();
  expect(screen.queryByText(/När du publicerar assistenten/)).toBeNull();
});
