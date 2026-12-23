// @vitest-environment jsdom
import { fireEvent, screen } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { renderInApp } from "@/test/render";
import { WidgetThemeFields } from "./widget-theme-fields";

it("keeps a corner radius outside its range in the field until it is corrected", () => {
  const onChange = vi.fn();
  const onHeld = vi.fn();
  renderInApp(
    <WidgetThemeFields
      theme={{ primary_color: "#1F4E79", radius: 12 }}
      onChange={onChange}
      onHeld={onHeld}
    />
  );
  const radius = screen.getByRole<HTMLInputElement>("spinbutton", { name: "Hörnradie" });
  const enter = (value: string) => {
    fireEvent.focus(radius);
    fireEvent.change(radius, { target: { value } });
    fireEvent.blur(radius);
  };

  enter("50");
  expect(radius.value).toBe("50");
  expect(radius.getAttribute("aria-invalid")).toBe("true");
  expect(onHeld).toHaveBeenLastCalledWith(true);
  expect(onChange).not.toHaveBeenCalled();

  enter("24");
  expect(onHeld).toHaveBeenLastCalledWith(false);
  expect(onChange.mock.calls).toEqual([[{ radius: 24 }]]);
});
