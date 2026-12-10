import { page } from "@vitest/browser/context";
import { render } from "vitest-browser-svelte";
import { describe, expect, test } from "vitest";
import "../../../../app.css";

import OperationalMessageBanners from "./OperationalMessageBanners.svelte";

const info = {
  id: "info-1",
  message: "New features are coming on Monday",
  severity: "info",
  starts_at: "2026-11-18T08:00:00Z",
  ends_at: null
} as const;

const warning = {
  id: "warning-1",
  message: "<b>Maintenance</b> tonight 18–20",
  severity: "warning",
  starts_at: "2026-11-18T09:00:00Z",
  ends_at: "2026-11-18T20:00:00Z"
} as const;

describe("operational message banners", () => {
  test("a warning interrupts as an alert; info is a polite status", async () => {
    render(OperationalMessageBanners, { messages: [warning, info] });

    await expect.element(page.getByRole("alert")).toHaveTextContent(warning.message);
    await expect.element(page.getByRole("status")).toHaveTextContent(info.message);
  });

  test("shows messages in the order given", async () => {
    const { container } = render(OperationalMessageBanners, { messages: [warning, info] });
    const roles = [...container.querySelectorAll("[role]")].map((el) => el.getAttribute("role"));
    expect(roles).toEqual(["alert", "status"]);
  });

  test("renders the message as plain text, never as HTML", async () => {
    const { container } = render(OperationalMessageBanners, { messages: [warning] });
    await expect.element(page.getByRole("alert")).toBeVisible();
    expect(container.querySelector("b")).toBeNull();
  });

  test.each([[[]], [null], [undefined]])("shows nothing without messages (%s)", (messages) => {
    const { container } = render(OperationalMessageBanners, { messages });
    expect(container.querySelector('[data-testid="operational-messages"]')).toBeNull();
    expect(container.querySelector("[role]")).toBeNull();
  });
});
