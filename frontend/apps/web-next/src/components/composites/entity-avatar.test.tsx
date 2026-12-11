// @vitest-environment jsdom
import { cleanup, fireEvent, render } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { EntityAvatar } from "./entity-avatar";

// Vitest's jsdom environment exposes the page's JSDOM instance under this name.
declare const jsdom: { reconfigure(options: { url: string }): void };

afterEach(cleanup);

it("falls back to the initials when the image does not load", () => {
  const { container } = render(
    <EntityAvatar id="time" name="Time MCP" src="/api/v1/icons/time/" />
  );
  const tile = container.firstElementChild!;
  expect(tile.getAttribute("aria-hidden")).toBe("true");
  fireEvent.error(tile.querySelector("img")!);
  expect(tile.querySelector("img")).toBeNull();
  expect(tile.getAttribute("data-initials")).toBe("TM");
});

it("tries a failed image again only once its source has changed and come back", () => {
  const src = "/api/v1/icons/time/";
  const { container, rerender } = render(<EntityAvatar name="Time MCP" src={src} />);
  fireEvent.error(container.querySelector("img")!);

  rerender(<EntityAvatar name="Time MCP" src={src} />);
  expect(container.querySelector("img")).toBeNull();

  rerender(<EntityAvatar name="Time MCP" src={null} />);
  rerender(<EntityAvatar name="Time MCP" src={src} />);
  expect(container.querySelector("img")?.getAttribute("src")).toBe(src);
});

it("never requests an image the content security policy would block", () => {
  const { container } = render(
    <EntityAvatar id="time" name="Time MCP" src="https://mcp.example.test/icon.png" />
  );
  const tile = container.firstElementChild!;
  expect(tile.querySelector("img")).toBeNull();
  expect(tile.getAttribute("data-initials")).toBe("TM");
});

it("shows images from this origin and inline data", () => {
  for (const src of [`${window.location.origin}/api/v1/icons/a/`, "data:image/png;base64,AAAA"]) {
    const { container, unmount } = render(<EntityAvatar name="Time MCP" src={src} />);
    expect(container.querySelector("img")?.getAttribute("src")).toBe(src);
    unmount();
  }
});

describe("on an https page, where the content security policy upgrades insecure requests", () => {
  const page = window.location.href;
  beforeEach(() => jsdom.reconfigure({ url: "https://eneo.example.test/admin/mcp" }));
  afterEach(() => jsdom.reconfigure({ url: page }));

  it("shows an http image for the page's host as the https URL the browser would fetch", () => {
    const { container } = render(
      <EntityAvatar name="Time MCP" src="http://eneo.example.test/icons/time.png" />
    );
    expect(container.querySelector("img")?.getAttribute("src")).toBe(
      "https://eneo.example.test/icons/time.png"
    );
  });

  it("requests no http image that is another origin once upgraded", () => {
    for (const src of [
      "http://mcp.example.test/icon.png",
      "http://eneo.example.test:8080/icon.png"
    ]) {
      const { container, unmount } = render(<EntityAvatar name="Time MCP" src={src} />);
      expect(container.querySelector("img")).toBeNull();
      unmount();
    }
  });
});
