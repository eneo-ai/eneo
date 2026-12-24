import { page } from "@vitest/browser/context";
import { render } from "vitest-browser-svelte";
import { writable } from "svelte/store";
import { beforeEach, describe, expect, test, vi } from "vitest";
import { expectNoAxeViolations } from "$lib/test/axe";
import "../app.css";

type PageStoreValue = { error: App.Error | null; url: URL };

const state = vi.hoisted(() => ({
  page: undefined as unknown as ReturnType<typeof writable<PageStoreValue>>,
  writeText: vi.fn<(value: string) => Promise<void>>()
}));

vi.mock("$app/stores", async () => {
  const { writable: createStore } = await import("svelte/store");
  state.page = createStore<PageStoreValue>({ error: null, url: new URL("https://eneo.test/") });
  return { page: state.page };
});

vi.mock("$app/navigation", () => ({ goto: vi.fn() }));

vi.mock("$lib/paraglide/messages", () => ({
  m: new Proxy<Record<string, (args?: Record<string, unknown>) => string>>(
    {},
    {
      get: (_target, key) => (args?: Record<string, unknown>) =>
        args ? `${String(key)}:${Object.values(args).join(",")}` : String(key)
    }
  )
}));

vi.mock("$lib/paraglide/runtime", () => ({
  localizeHref: (href: string) => href
}));

import ErrorPage from "./+error.svelte";

const TRACE_ID = "0af7651916cd43dd8448eb211c80319c";

function showError(error: App.Error) {
  state.page.set({ error, url: new URL("https://eneo.test/spaces/space-1/chat?tab=history") });
  render(ErrorPage);
}

describe("error page", () => {
  beforeEach(async () => {
    await page.viewport(1280, 800);
    state.writeText.mockClear().mockResolvedValue(undefined);
    Object.defineProperty(navigator, "clipboard", {
      value: { writeText: state.writeText },
      configurable: true
    });
  });

  test("session expiry submits recovery as a POST with a no-JavaScript fallback", async () => {
    const submit = vi.fn((event: SubmitEvent) => event.preventDefault());
    document.addEventListener("submit", submit);
    try {
      showError({ status: 401, message: "Unauthorized", code: 0 });
      await expect.element(page.getByRole("button", { name: "login_again" })).toBeVisible();
      expect(submit).toHaveBeenCalledOnce();
      const form = document.querySelector("form");
      expect(form?.method).toBe("post");
      expect(form?.getAttribute("action")).toBe("/logout?/logout");
      expect(form && new FormData(form).get("message")).toBe("expired");
    } finally {
      document.removeEventListener("submit", submit);
    }
  });

  test("announces the failure through a heading inside an alert", async () => {
    showError({ status: 500, message: "Upstream server error", code: 0 });

    const alert = page.getByRole("alert");
    await expect.element(alert).toBeVisible();
    await expect
      .element(page.getByRole("heading", { level: 1 }))
      .toHaveTextContent("error_status_message:500,Upstream server error");
  });

  test("offers a retry that re-requests the failed url from the server", async () => {
    showError({ status: 500, message: "Upstream server error", code: 0 });

    const retry = page.getByRole("link", { name: "error_try_again" });
    await expect.element(retry).toBeVisible();
    expect(retry.element().getAttribute("href")).toBe("/spaces/space-1/chat?tab=history");
    expect(retry.element().hasAttribute("data-sveltekit-reload")).toBe(true);
    expect(retry.element().getBoundingClientRect().height).toBeGreaterThanOrEqual(44);
  });

  test.each([403, 404])(
    "offers the way home, not advice about an outage, for a refused or missing page (%s)",
    async (status) => {
      showError({ status, message: "Space not available", code: 0 });

      await expect.element(page.getByRole("link", { name: "home" })).toHaveAttribute("href", "/");
      expect(page.getByText("were_experiencing_difficulties").elements()).toHaveLength(0);
      expect(page.getByRole("button", { name: "delete_cookies" }).elements()).toHaveLength(0);
    }
  );

  test("lets a person whose account is inactive sign out, since no page will open", async () => {
    showError({ status: 403, message: "User is inactive", code: 9019 });

    const signOut = page.getByRole("button", { name: "logout" });
    await expect.element(signOut).toBeVisible();
    expect(signOut.element().getBoundingClientRect().height).toBeGreaterThanOrEqual(44);
    const form = (signOut.element() as HTMLButtonElement).form;
    expect(form?.method).toBe("post");
    expect(form?.getAttribute("action")).toBe("/logout?/logout");
    expect(page.getByRole("link", { name: "home" }).elements()).toHaveLength(0);
    await expectNoAxeViolations();
  });

  test.each(["light", "dark"])("has readable contrast in the %s theme", async (theme) => {
    document.documentElement.dataset.theme = theme;
    try {
      showError({ status: 500, message: "Upstream server error", code: 0, traceId: TRACE_ID });
      await expect.element(page.getByRole("button", { name: "delete_cookies" })).toBeVisible();
      await expectNoAxeViolations();
    } finally {
      delete document.documentElement.dataset.theme;
    }
  });

  test("prefers the localized message for a known backend error code", async () => {
    // 9033 is MODEL_NOT_AVAILABLE; the backend sends English, the app has a
    // translation, and the toasts already use it.
    showError({ status: 400, message: "Completion model not available", code: 9033 });

    await expect
      .element(page.getByRole("heading", { level: 1 }))
      .toHaveTextContent("error_status_message:400,eneo_error_9033");
  });

  test("says that something went wrong when the answer had no message for a person", async () => {
    showError({ status: 502, message: "", code: 0 });

    await expect
      .element(page.getByRole("heading", { level: 1 }))
      .toHaveTextContent("error_status_message:502,request_failed");
  });

  test("has no status to show when the server did not answer", async () => {
    showError({ status: 0, message: "", code: 0 });

    const heading = page.getByRole("heading", { level: 1 });
    await expect.element(heading).toHaveTextContent(/^error_connecting_to_server$/);
  });

  test("shows the trace id and copies it for a support report", async () => {
    showError({ status: 404, message: "Space not found", code: 0, traceId: TRACE_ID });

    await expect.element(page.getByText(TRACE_ID)).toBeVisible();

    const copy = page.getByRole("button", { name: "copy_error_reference_id" });
    const box = copy.element().getBoundingClientRect();
    expect(box.height).toBeGreaterThanOrEqual(44);

    await copy.click();

    expect(state.writeText).toHaveBeenCalledWith(TRACE_ID);
    await expect.element(page.getByRole("status")).toHaveTextContent("copied_to_clipboard");
  });

  test("keeps a long message and the trace id inside a phone-sized screen", async () => {
    await page.viewport(375, 700);
    showError({
      status: 500,
      message: "Kunde inte hämta assistenten eftersom tjänsten inte svarade i tid",
      code: 0,
      traceId: TRACE_ID
    });

    await expect.element(page.getByText(TRACE_ID)).toBeVisible();
    expect(document.documentElement.scrollWidth).toBeLessThanOrEqual(375);
  });

  test("tells the user to select the reference id when the clipboard refuses", async () => {
    // A denied clipboard write must not leave a rejected promise behind: this
    // is the error page, and a second error here has nowhere to go.
    state.writeText.mockRejectedValue(new Error("Write permission denied."));
    showError({ status: 404, message: "Space not found", code: 0, traceId: TRACE_ID });

    await page.getByRole("button", { name: "copy_error_reference_id" }).click();

    await expect.element(page.getByRole("status")).toHaveTextContent("copy_failed_select_manually");
    // The id stays on screen so it can be selected by hand.
    await expect.element(page.getByText(TRACE_ID)).toBeVisible();
  });

  test("leaves the reference id out when the failure carries no trace id", async () => {
    showError({ status: 500, message: "Upstream server error", code: 0 });

    await expect.element(page.getByRole("heading", { level: 1 })).toBeVisible();
    expect(page.getByText("error_reference_id").elements()).toHaveLength(0);
  });
});
