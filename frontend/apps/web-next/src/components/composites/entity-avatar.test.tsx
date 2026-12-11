// @vitest-environment jsdom
import { cleanup, fireEvent, render } from "@testing-library/react";
import { afterEach, expect, it } from "vitest";
import { EntityAvatar } from "./entity-avatar";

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
