// @vitest-environment jsdom
import { readdirSync, readFileSync } from "node:fs";
import path from "node:path";
import { DateInput } from "@astryxdesign/core/DateInput";
import { DateRangeInput } from "@astryxdesign/core/DateRangeInput";
import { DateTimeInput } from "@astryxdesign/core/DateTimeInput";
import { FileInput } from "@astryxdesign/core/FileInput";
import { MultiSelector } from "@astryxdesign/core/MultiSelector";
import { NumberInput } from "@astryxdesign/core/NumberInput";
import { Selector } from "@astryxdesign/core/Selector";
import { TextArea } from "@astryxdesign/core/TextArea";
import { TimeInput } from "@astryxdesign/core/TimeInput";
import { createStaticSource } from "@astryxdesign/core/Typeahead";
import postcss, { type AtRule, type Rule } from "postcss";
import { describe, expect, it } from "vitest";
import { TextInput } from "@/components/astryx/text-input";
import { Tokenizer } from "@/components/astryx/tokenizer";
import { Typeahead } from "@/components/astryx/typeahead";
import { renderInApp } from "@/test/render";
import { contrastRatio, MODES, tokenColor } from "@/theme/contrast-math";
import { eneoTheme } from "@/theme/eneo";

// globals.css (section 11b) draws the focus ring of a field with a status in
// the accent: Astryx keeps the status colour on the border and draws the ring
// in --color-accent-muted, 1.2:1 on the field, so a focused field in error
// looked like one without focus (WCAG 2.4.7). The rule names each field's
// frame by its Astryx class, so these fail when an upgrade renames a frame,
// adds a field that draws the same ring, or stops drawing it (then update the
// rule, or drop it with this file).
const appDir = path.resolve(import.meta.dirname, "../../..");
const astryxDist = path.join(appDir, "node_modules/@astryxdesign/core/dist");

const rings: Rule[] = [];
const fileRings: Rule[] = [];
postcss
  .parse(readFileSync(path.join(appDir, "src/styles/globals.css"), "utf8"))
  .walkRules((rule) => {
    if (rule.selector.includes("[data-status]:focus-within")) rings.push(rule);
    if (rule.selector === ".astryx-file-input:focus-within") fileRings.push(rule);
  });
const ring = rings[0];
const selector = ring?.selector.replace(/\s+/g, " ") ?? "";

type Status = { type: "error" | "warning" | "success"; message: string };
const ERROR: Status = { type: "error", message: "Fältet måste fyllas i." };
const OPTIONS = [
  { value: "a", label: "Upphandlingsassistenten" },
  { value: "b", label: "Avtalsgranskaren" }
];
const ITEMS = [
  { id: "a", label: "Upphandlingsassistenten" },
  { id: "b", label: "Avtalsgranskaren" }
];
const source = createStaticSource(ITEMS);

/**
 * Every Astryx field that keeps its status border while focused: the
 * component (its folder in Astryx's dist), what takes focus in it, the class
 * of the frame around that, and the field with a status.
 */
const FIELDS: {
  component: string;
  control: string;
  frame: string;
  render: (status: Status) => React.ReactElement;
}[] = [
  {
    component: "TextInput",
    control: "input",
    frame: "astryx-text-input",
    render: (status) => <TextInput label="Fält" value="" onChange={() => {}} status={status} />
  },
  {
    component: "TextArea",
    control: "textarea",
    frame: "astryx-text-area",
    render: (status) => <TextArea label="Fält" value="" onChange={() => {}} status={status} />
  },
  {
    component: "NumberInput",
    control: "input",
    frame: "astryx-number-input",
    render: (status) => (
      <NumberInput label="Fält" value={null} onChange={() => {}} status={status} />
    )
  },
  {
    component: "DateInput",
    control: "input",
    frame: "astryx-date-input",
    render: (status) => (
      <DateInput label="Fält" status={status} presentation="adaptive-bottom-sheet" />
    )
  },
  {
    component: "TimeInput",
    control: "input",
    frame: "astryx-time-input",
    render: (status) => <TimeInput label="Fält" status={status} />
  },
  {
    component: "DateRangeInput",
    control: "button",
    frame: "astryx-date-range-input",
    render: (status) => (
      <DateRangeInput label="Fält" value={null} onChange={() => {}} status={status} />
    )
  },
  {
    component: "DateTimeInput",
    control: ".astryx-date-time-input-date-segment input",
    frame: "astryx-date-time-input-date-segment",
    render: (status) => <DateTimeInput label="Fält" onChange={() => {}} status={status} />
  },
  {
    component: "DateTimeInput",
    control: ".astryx-date-time-input-time-segment input",
    frame: "astryx-date-time-input-time-segment",
    render: (status) => <DateTimeInput label="Fält" onChange={() => {}} status={status} />
  },
  {
    component: "Selector",
    control: "button",
    frame: "astryx-selector",
    render: (status) => (
      <Selector
        label="Fält"
        options={OPTIONS}
        value={undefined}
        onChange={() => {}}
        status={status}
      />
    )
  },
  {
    component: "MultiSelector",
    control: "button",
    frame: "astryx-multi-selector",
    render: (status) => (
      <MultiSelector
        label="Fält"
        options={OPTIONS}
        value={[]}
        onChange={() => {}}
        status={status}
      />
    )
  },
  {
    component: "Typeahead",
    control: "input",
    frame: "astryx-typeahead",
    render: (status) => (
      <Typeahead
        label="Fält"
        searchSource={source}
        value={null}
        onChange={() => {}}
        status={status}
      />
    )
  },
  {
    component: "Tokenizer",
    control: "input",
    frame: "astryx-tokenizer",
    render: (status) => (
      <Tokenizer
        label="Fält"
        searchSource={source}
        value={ITEMS.slice(0, 1)}
        onChange={() => {}}
        status={status}
      />
    )
  }
];

/**
 * PowerSearch draws the same ring on a frame without a class of its own. The
 * app does not use it: give its frame a class and add it to the rule first.
 */
const NOT_IN_THE_APP = ["PowerSearch"];

function focusIn(field: (typeof FIELDS)[number], status: Status) {
  const { container } = renderInApp(field.render(status));
  const control = container.querySelector<HTMLElement>(field.control);
  control?.focus();
  expect(document.activeElement).toBe(control);
  return control?.closest(`.${field.frame}`) ?? null;
}

describe("the focus ring of a field with a status", () => {
  it.each(["input", "dropzone"] as const)("outlines the FileInput frame in %s mode", (mode) => {
    const { container } = renderInApp(
      <FileInput label="Underlag" mode={mode} value={null} onChange={() => {}} status={ERROR} />
    );
    const trigger = container.querySelector("button")!;
    trigger.focus();
    expect(document.activeElement).toBe(trigger);
    expect(trigger.closest(".astryx-file-input")).toBeTruthy();
    expect(fileRings[0]?.toString()).toContain("outline: 2px solid var(--color-accent)");
  });

  it("is one rule over Astryx's own, drawn inside the status border", () => {
    expect(rings).toHaveLength(1);
    const layer = ring?.parent as AtRule | undefined;
    expect(layer?.name).toBe("layer");
    expect(layer?.params).toBe("components");
    const declarations = ring?.nodes.map((node) => node.toString());
    expect(declarations).toEqual(["box-shadow: inset 0 0 0 2px var(--color-accent)"]);
  });

  it.each(MODES)("is 3:1 on the field's surface in $name mode (1.4.11)", (mode) => {
    const token = /var\((--[\w-]+)\)/.exec(ring?.toString() ?? "")?.[1] ?? "";
    // Astryx paints a field's frame in the surface colour, whatever it sits on.
    const field = tokenColor(eneoTheme.tokens, "--color-background-surface", mode);
    const drawn = tokenColor(eneoTheme.tokens, token, mode);
    expect(contrastRatio(drawn, field)).toBeGreaterThanOrEqual(3);
  });

  it.each(FIELDS)("finds the frame of a focused $component ($frame)", (field) => {
    const frame = focusIn(field, ERROR);
    expect(frame?.getAttribute("data-status")).toBe("error");
    expect([...document.querySelectorAll(selector)]).toEqual([frame]);
  });

  it.each(["warning", "success"] as const)("finds a field with a %s too", (type) => {
    const frame = focusIn(FIELDS[0]!, { type, message: "Kontrollera värdet." });
    expect([...document.querySelectorAll(selector)]).toEqual([frame]);
  });

  it("leaves a field without focus, and one without a status, alone", () => {
    const { container } = renderInApp(
      <>
        <TextInput label="Namn" value="" onChange={() => {}} status={ERROR} />
        <TextInput label="Beskrivning" value="" onChange={() => {}} />
      </>
    );
    expect(document.querySelectorAll(selector)).toHaveLength(0);
    container.querySelectorAll("input")[1]?.focus();
    expect(document.querySelectorAll(selector)).toHaveLength(0);
  });
});

describe("Astryx fields with a status", () => {
  it("still draw their focus ring in the muted accent", () => {
    const css = readFileSync(path.join(astryxDist, "astryx.css"), "utf8");
    expect(css).toMatch(
      /:focus-within[^{}]*\{box-shadow:inset 0 0 0 2px var\(--color-accent-muted\)\}/
    );
  });

  it("are the ones the rule names", () => {
    const drawing = readdirSync(astryxDist, { withFileTypes: true })
      .filter((entry) => entry.isDirectory() && entry.name !== "Field")
      .filter(({ name }) =>
        readdirSync(path.join(astryxDist, name))
          .filter((file) => file.endsWith(".js"))
          .some((file) =>
            readFileSync(path.join(astryxDist, name, file), "utf8").includes(
              "inputStatusHoverShadowStyles"
            )
          )
      )
      .map(({ name }) => name);
    const named = [...new Set(FIELDS.map(({ component }) => component)), ...NOT_IN_THE_APP];
    expect(drawing.sort()).toEqual(named.sort());
  });
});
