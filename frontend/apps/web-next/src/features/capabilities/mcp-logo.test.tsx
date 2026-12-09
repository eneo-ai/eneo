// @vitest-environment jsdom
import { cleanup, render } from "@testing-library/react";
import { afterEach, expect, it } from "vitest";
import { McpLogo } from "./mcp-logo";

afterEach(cleanup);

it("is hidden from assistive technology and filled in the text colour", () => {
  const { container } = render(<McpLogo />);
  const mark = container.querySelector("svg")!;
  expect(mark.getAttribute("aria-hidden")).toBe("true");
  expect(mark.querySelector("path")?.getAttribute("fill")).toBe("currentColor");
  expect(mark.querySelector("path")?.getAttribute("stroke")).toBe("none");
});
