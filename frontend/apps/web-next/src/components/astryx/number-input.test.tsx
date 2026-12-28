// @vitest-environment jsdom
import { act, fireEvent, screen } from "@testing-library/react";
import { useState } from "react";
import { describe, expect, it, vi } from "vitest";
import { expectNoAxeViolations } from "@/test/axe";
import { renderInApp } from "@/test/render";
import { NumberInput } from "./number-input";

// Guards frontend/patches/@astryxdesign%2Fcore@0.7.17.patch: without it Astryx
// commits the nearest bound of a number outside the range.
function renderField(initial: { min?: number; max?: number } = { min: 1000, max: 2_000_000 }) {
  const onChange = vi.fn();
  const onEntryErrorChange = vi.fn();
  let setRange: (range: typeof initial) => void = () => {};
  function Budget() {
    const [value, setValue] = useState(50_000);
    const [range, setRangeState] = useState(initial);
    setRange = setRangeState;
    return (
      <NumberInput
        label="Daglig budget"
        value={value}
        {...range}
        isIntegerOnly
        onEntryErrorChange={onEntryErrorChange}
        onChange={(next) => {
          onChange(next);
          setValue(next);
        }}
      />
    );
  }
  renderInApp(<Budget />);
  const field = screen.getByRole<HTMLInputElement>("spinbutton", { name: "Daglig budget" });
  const write = (text: string) => {
    act(() => field.focus());
    fireEvent.change(field, { target: { value: text } });
  };
  return {
    field,
    onChange,
    onEntryErrorChange,
    write,
    leave: () => act(() => field.blur()),
    setRange: (range: typeof initial) => act(() => setRange(range))
  };
}

/** The field's error, or null when it has none. */
const problem = (field: HTMLElement) =>
  field.getAttribute("aria-invalid") === "true"
    ? (field.getAttribute("aria-describedby") ?? "")
        .split(" ")
        .map((id) => document.getElementById(id)?.textContent)
        .join(" ")
    : null;

const RANGE = /Ange ett heltal från 1\s000 till 2\s000\s000\./;

describe("NumberInput", () => {
  it.each(["5", "2000001"])("keeps %s, outside the range, and says what it takes", async (text) => {
    const { field, onChange, onEntryErrorChange, write, leave } = renderField();
    write(text);
    fireEvent.keyDown(field, { key: "Enter" });
    expect(problem(field)).toMatch(RANGE);
    leave();

    expect(field.value).toBe(text);
    expect(problem(field)).toMatch(RANGE);
    expect(field.getAttribute("aria-valuenow")).toBe("50000");
    expect(onEntryErrorChange).toHaveBeenLastCalledWith(
      expect.objectContaining({ kind: "outOfRange", value: Number(text) })
    );
    expect(onChange).not.toHaveBeenCalled();
    await expectNoAxeViolations(document.body);
  });

  it("says the same of text that is no whole number", () => {
    const { field, onChange, write, leave } = renderField();
    write("1500,5");
    leave();
    expect(field.value).toBe("1500,5");
    expect(problem(field)).toMatch(RANGE);
    expect(onChange).not.toHaveBeenCalled();
  });

  // Copied from a page in English, where it is 128 thousand. In Swedish it is 128.
  it.each(["128,000", "128.000", "$128,000", "128,000 €", "128,000+", "128,000 €\u200B"])(
    "does not take %s for a much smaller number",
    (text) => {
      const { field, onChange, write, leave } = renderField({ min: 1 });
      write(text);
      fireEvent.keyDown(field, { key: "Enter" });
      expect(problem(field)).toMatch(/Ange ett heltal, 1 eller högre\./);
      leave();
      expect(field.value).toBe(text);
      expect(problem(field)).toMatch(/Ange ett heltal, 1 eller högre\./);
      expect(onChange).not.toHaveBeenCalled();
    }
  );

  it("does not change when the page is scrolled with the pointer over it", () => {
    const { field, onChange } = renderField();
    act(() => field.focus());
    fireEvent.wheel(field, { deltaY: 100 });
    fireEvent.wheel(field, { deltaY: -100 });
    expect(onChange).not.toHaveBeenCalled();
    expect(field.value).toBe("50000");
  });

  it.each([
    ["1000", [[1000]]],
    ["2000000", [[2_000_000]]],
    ["128 000", [[128_000]]],
    ["1.500.000", [[1_500_000]]],
    ["128 000 €", [[128_000]]],
    ["1,500,000+", [[1_500_000]]],
    // As it was: nothing to commit, but the field is no longer in error.
    ["50000", []]
  ])("takes the correction %s", (text, commits) => {
    const { field, onChange, onEntryErrorChange, write, leave } = renderField();
    write("5");
    leave();
    write(text);
    leave();
    expect(problem(field)).toBeNull();
    expect(onEntryErrorChange).toHaveBeenLastCalledWith(null);
    expect(onChange.mock.calls).toEqual(commits);
  });

  it.each([
    ["5", { min: 1000 }],
    // Within the range, once it is read as 128.
    ["128,000", { min: 1 }]
  ])("steps from the committed number, not from %s, which it rejects", (text, range) => {
    const { field, onChange, write } = renderField(range);
    write(text);
    fireEvent.keyDown(field, { key: "Enter" });
    fireEvent.keyDown(field, { key: "ArrowUp" });
    expect(onChange.mock.calls).toEqual([[50_001]]);
    expect(field.value).toBe("50001");
    expect(problem(field)).toBeNull();
  });

  // It was refused, and a new range is not the person asking for it again.
  it.each(["Enter", "leaving the field"])(
    "uses a number that a new range allows only after %s",
    async (confirmation) => {
      const { field, onChange, onEntryErrorChange, write, leave, setRange } = renderField();
      write("500");
      leave();
      const refused = expect.objectContaining({ kind: "outOfRange", value: 500 });
      setRange({ min: 600, max: 2_000_000 });
      expect(problem(field)).toMatch(/från 600 till/);

      setRange({ min: 100, max: 2_000_000 });
      expect(field.value).toBe("500");
      expect(problem(field)).toMatch(/Talet är tillåtet nu\. Gå till fältet/);
      expect(onEntryErrorChange).toHaveBeenLastCalledWith(refused);
      expect(onChange).not.toHaveBeenCalled();
      await expectNoAxeViolations(document.body);

      act(() => field.focus());
      if (confirmation === "Enter") fireEvent.keyDown(field, { key: "Enter" });
      else leave();
      expect(onChange.mock.calls).toEqual([[500]]);
      expect(onEntryErrorChange).toHaveBeenLastCalledWith(null);
      expect(problem(field)).toBeNull();
    }
  );

  it("speaks of the number in the field, not of the one it refused before", () => {
    const { field, onEntryErrorChange, write, leave, setRange } = renderField({
      min: 1000,
      max: 500_000
    });
    write("700000");
    leave();
    setRange({ min: 1000, max: 800_000 });
    expect(problem(field)).toMatch(/Talet är tillåtet nu/);

    write("900000");
    expect(problem(field)).toMatch(/från 1\s000 till 800\s000\./);
    expect(onEntryErrorChange).toHaveBeenLastCalledWith(
      expect.objectContaining({ kind: "outOfRange", value: 900_000 })
    );
    setRange({ min: 1000, max: 1_000_000 });
    expect(problem(field)).toMatch(/Talet är tillåtet nu/);
  });

  it("does not commit while the number is still being typed", () => {
    const { field, onChange, write, leave, setRange } = renderField();
    write("5");
    fireEvent.keyDown(field, { key: "Enter" });
    write("50");
    setRange({ min: 1, max: 2_000_000 });
    expect(onChange).not.toHaveBeenCalled();
    leave();
    expect(onChange.mock.calls).toEqual([[50]]);
  });

  it("names the lower bound alone when there is no upper one", () => {
    const { field, write, leave } = renderField({ min: 1 });
    write("0");
    leave();
    expect(problem(field)).toMatch(/Ange ett heltal, 1 eller högre\./);
  });
});
