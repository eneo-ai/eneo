// @vitest-environment jsdom
import { cleanup, screen } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import messages from "@/lib/i18n/messages/sv.json";
import { expectNoAxeViolations } from "@/test/axe";
import { renderInApp } from "@/test/render";
import { JsonBlock, JsonValue, readableJson } from "./run-json";

afterEach(cleanup);

const id = "sha256:9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08";

// jsdom lays nothing out: these pin the classes that keep a value within its place.
describe("JsonValue", () => {
  it("lets no value or name widen the page", () => {
    const { container } = renderInApp(
      <JsonValue value={{ "ett mycket långt fältnamn utan slut": id, lista: [id] }} />
    );
    const list = container.querySelector("dl")!;
    // A bare `1fr` starts at its content's width; `minmax(0,1fr)` at nothing.
    expect(list.className).toContain("sm:grid-cols-[minmax(8rem,max-content)_minmax(0,1fr)]");
    expect(list.className).toContain("min-w-0");
    for (const name of container.querySelectorAll("dt")) {
      expect(name.className).toContain("[overflow-wrap:anywhere]");
      expect(name.className).toContain("max-w-60");
    }
    for (const value of container.querySelectorAll("dd")) {
      expect(value.className).toContain("min-w-0");
    }
    // `anywhere` lowers the width a long word asks for; `break-word` does not.
    for (const text of screen.getAllByText(id)) {
      expect(text.className).toContain("[overflow-wrap:anywhere]");
    }
  });

  it("says an answer left empty or blank has no value", () => {
    renderInApp(<JsonValue value={{ datum: null, syfte: "", dagordning: "  " }} />);
    expect(screen.getAllByText("Inget värde")).toHaveLength(3);
  });

  it("shows a value nested deeper than three levels as a JSON block that wraps", () => {
    const { container } = renderInApp(<JsonValue value={{ a: { b: { c: { d: id } } } }} />);
    const block = container.querySelector("[data-json-block]");
    expect(block).toBeTruthy();
    expect(block?.textContent).toContain(`"d": "${id}"`);
    // Not a `<pre>` that scrolls sideways.
    expect(container.querySelector("pre.overflow-x-auto")).toBeNull();
  });
});

describe("JSON blocks", () => {
  it("keeps escaped text literal and highlights only the masked representation", async () => {
    const value = {
      'key": true': ['"a\\b" : null', -1.2e-8, false, null, "<em>test</em>"],
      credential: { $secret: "stored", value: "private" }
    };
    const { container } = renderInApp(<JsonBlock value={value} />);
    const pre = container.querySelector("pre")!;
    expect(pre.textContent).toBe(readableJson(value, messages.flow_runs_secret_stored));
    expect(pre.textContent).not.toContain("private");
    expect(pre.querySelector("em")).toBeNull();
    expect(Array.from(pre.querySelectorAll("span"), (token) => token.textContent)).toEqual([
      JSON.stringify('key": true'),
      JSON.stringify(value['key": true'][0]),
      "-1.2e-8",
      "false",
      "null",
      '"<em>test</em>"',
      '"credential"',
      JSON.stringify(`‹${messages.flow_runs_secret_stored}›`)
    ]);
    await expectNoAxeViolations(container);
  });

  it.each([[Array(200).fill(0)], [{ long: "x".repeat(4100) }]])(
    "keeps large or dense blocks selectable as one plain text node",
    (value) => {
      const { container } = renderInApp(<JsonBlock value={value} />);
      const pre = container.querySelector("pre")!;
      expect(pre.childElementCount).toBe(0);
      expect(pre.textContent).toBe(JSON.stringify(value, null, 2));
    }
  );
});
