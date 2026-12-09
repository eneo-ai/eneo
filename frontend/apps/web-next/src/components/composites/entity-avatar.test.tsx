// @vitest-environment jsdom
import { cleanup, fireEvent, render } from "@testing-library/react";
import { afterEach, expect, it } from "vitest";
import { EntityAvatar } from "./entity-avatar";

afterEach(cleanup);

it("falls back to the initials when the image does not load", () => {
  const { container } = render(
    <EntityAvatar id="time" name="Time MCP" src="https://mcp.example.test/icon.png" />
  );
  const tile = container.firstElementChild!;
  expect(tile.getAttribute("aria-hidden")).toBe("true");
  fireEvent.error(tile.querySelector("img")!);
  expect(tile.querySelector("img")).toBeNull();
  expect(tile.getAttribute("data-initials")).toBe("TM");
});
