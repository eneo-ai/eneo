// @vitest-environment jsdom
import { render, screen } from "@testing-library/react";
import { lazyRouteComponent } from "@tanstack/react-router";
import { Suspense, type FunctionComponent } from "react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { RootErrorBoundary } from "@/components/shell/root-error-boundary";
import { handleChunkFailure, installChunkRecovery } from "./chunk-recovery";

const reload = vi.fn();
let removeRecovery: () => void;

beforeEach(() => {
  reload.mockClear();
  vi.stubGlobal("window", Object.create(window, { location: { value: { reload } } }));
  vi.spyOn(console, "error").mockImplementation(() => {});
  removeRecovery = installChunkRecovery();
});

afterEach(() => {
  removeRecovery();
  sessionStorage.clear();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

function preloadError(error: Error) {
  const event = Object.assign(new Event("vite:preloadError", { cancelable: true }), {
    payload: error
  });
  window.dispatchEvent(event);
  return event;
}

const afterImports = () => new Promise((resolve) => setTimeout(resolve, 0));

it("lets a feature handle its own failure without spending the tab's reload", async () => {
  const failed = async () => {
    const error = new TypeError("Failed import");
    const event = preloadError(error);
    expect(event.defaultPrevented).toBe(false);
    throw error;
  };
  await failed().catch(handleChunkFailure);
  await afterImports();
  expect(reload).not.toHaveBeenCalled();

  const optional = failed().catch(handleChunkFailure);
  preloadError(new TypeError("Failed import"));
  await optional;
  await afterImports();
  expect(reload).toHaveBeenCalledOnce();
});

it("cancels a pending recovery when the listener is removed", async () => {
  preloadError(new TypeError("Failed import"));
  removeRecovery();
  await afterImports();
  expect(reload).not.toHaveBeenCalled();
});

it("shows the import failure when the document stays open instead of suspending forever", async () => {
  const Missing = lazyRouteComponent(async (): Promise<{ default: FunctionComponent }> => {
    throw new TypeError("Failed to fetch dynamically imported module: https://app.test/old.js");
  });
  await Missing.preload?.();

  render(
    <RootErrorBoundary>
      <Suspense fallback={<p>Pending route</p>}>
        <Missing />
      </Suspense>
    </RootErrorBoundary>
  );

  expect(await screen.findByRole("heading", { name: "Something went wrong" })).toBeTruthy();
  expect(screen.queryByText("Pending route")).toBeNull();
});

it("does not start another document reload for a different missing route", async () => {
  for (const name of ["first", "second"]) {
    const Missing = lazyRouteComponent(async (): Promise<{ default: FunctionComponent }> => {
      const error = new TypeError(
        `Failed to fetch dynamically imported module: https://app.test/${name}.js`
      );
      preloadError(error);
      throw error;
    });
    await Missing.preload?.();
    const view = render(
      <RootErrorBoundary>
        <Suspense fallback={<p>Pending route</p>}>
          <Missing />
        </Suspense>
      </RootErrorBoundary>
    );
    await screen.findByRole("heading", { name: "Something went wrong" });
    view.unmount();
  }

  await afterImports();
  expect(reload).toHaveBeenCalledOnce();
});

it("preserves the rejection and shares the budget with the next document", async () => {
  const error = new TypeError("Importing a module script failed");
  const event = preloadError(error);
  expect(event.defaultPrevented).toBe(false);
  expect(event.payload).toBe(error);
  await afterImports();
  expect(reload).toHaveBeenCalledOnce();

  removeRecovery();
  removeRecovery = installChunkRecovery();
  preloadError(new Error("Unable to preload CSS for /assets/old.css"));
  await afterImports();
  expect(reload).toHaveBeenCalledOnce();
});

it("does not reload while offline, and keeps the budget for a removed deployment", async () => {
  const online = vi.spyOn(navigator, "onLine", "get").mockReturnValue(false);
  const event = preloadError(new TypeError("Failed to fetch dynamically imported module"));
  expect(event.defaultPrevented).toBe(false);
  await afterImports();
  expect(reload).not.toHaveBeenCalled();

  online.mockReturnValue(true);
  preloadError(new TypeError("Failed to fetch dynamically imported module"));
  await afterImports();
  expect(reload).toHaveBeenCalledOnce();
});

it.each(["getItem", "setItem"] as const)(
  "leaves the original failure visible without reloading when storage %s fails",
  async (method) => {
    vi.spyOn(Storage.prototype, method).mockImplementation(() => {
      throw new DOMException("Storage unavailable", "SecurityError");
    });
    const event = preloadError(new TypeError("Importing a module script failed"));
    await afterImports();
    expect(event.defaultPrevented).toBe(false);
    expect(reload).not.toHaveBeenCalled();
  }
);
