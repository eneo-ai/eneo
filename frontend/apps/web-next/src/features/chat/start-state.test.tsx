// @vitest-environment jsdom
import { cleanup, fireEvent, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { expectNoAxeViolations } from "@/test/axe";
import { renderInApp } from "@/test/render";
import type { ChatPartner } from "@/lib/chat/types";
import { StartState } from "./start-state";

vi.mock("@/lib/navigation", () => import("@/test/navigation"));

afterEach(cleanup);

const model = (supports_tool_calling: boolean) => ({
  id: "model-1",
  name: "gpt-tools",
  supports_tool_calling
});

const partner: ChatPartner = {
  type: "assistant",
  id: "lead",
  name: "Företagslotsen",
  description: "En väg in för företagare.",
  completionModel: model(true),
  specialists: [
    { id: "bygg", name: "Bygglov och plan", href: "/spaces/s1/chat?type=assistant&id=bygg" },
    { id: "miljo", name: "Miljö", href: "/spaces/s1/chat?type=assistant&id=miljo" }
  ]
};

describe("StartState specialists", () => {
  it("names the specialists an assistant consults, each a link to its own chat", async () => {
    const { container } = renderInApp(<StartState partner={partner} />);
    const list = screen.getByRole("list", { name: "Rådfrågar vid behov" });
    const links = within(list).getAllByRole("link");
    expect(links.map((link) => link.textContent)).toEqual(["Bygglov och plan", "Miljö"]);
    expect(links[0]!.getAttribute("href")).toBe("/spaces/s1/chat?type=assistant&id=bygg");
    await expectNoAxeViolations(container);
  });

  it("starts a long list with the first few and shows the rest on a press", () => {
    const specialists = Array.from({ length: 20 }, (_, index) => ({
      id: `s-${index}`,
      name: `Specialist ${index + 1}`,
      href: `/spaces/s1/chat?type=assistant&id=s-${index}`
    }));
    renderInApp(<StartState partner={{ ...partner, specialists }} />);
    const list = screen.getByRole("list", { name: "Rådfrågar vid behov" });
    expect(within(list).getAllByRole("link")).toHaveLength(5);

    const more = screen.getByRole("button", { name: "Visa alla 20 specialister" });
    expect(more.getAttribute("aria-expanded")).toBe("false");
    expect(more.getAttribute("aria-controls")).toBe(list.id);
    fireEvent.click(more);
    expect(within(list).getAllByRole("link")).toHaveLength(20);
    // The same button stays where focus is, and takes the list back.
    expect(more.isConnected).toBe(true);
    expect(more.getAttribute("aria-expanded")).toBe("true");
    expect(more.textContent).toBe("Visa färre");
    fireEvent.click(more);
    expect(within(list).getAllByRole("link")).toHaveLength(5);
  });

  it("puts the links a press reveals after the button in the tab order (2.4.3)", () => {
    const specialists = Array.from({ length: 20 }, (_, index) => ({
      id: `s-${index}`,
      name: `Specialist ${index + 1}`,
      href: `/spaces/s1/chat?type=assistant&id=s-${index}`
    }));
    renderInApp(<StartState partner={{ ...partner, specialists }} />);
    const more = screen.getByRole("button", { name: "Visa alla 20 specialister" });
    more.focus();
    // Enter and Space press a native button; jsdom has neither, nor Tab.
    fireEvent.click(more);
    expect(document.activeElement).toBe(more);

    // Tab follows the document where nothing sets a tabindex.
    const stops = [...document.querySelectorAll<HTMLElement>("a[href], button, [tabindex]")];
    expect(stops.filter((stop) => stop.hasAttribute("tabindex"))).toEqual([]);
    const tab = () => stops[stops.indexOf(document.activeElement as HTMLElement) + 1]?.focus();

    const links = within(screen.getByRole("list", { name: "Rådfrågar vid behov" })).getAllByRole(
      "link"
    );
    for (const link of links) {
      tab();
      expect(document.activeElement).toBe(link);
    }
    // The sixth is the first one the press added.
    expect(links[5]!.textContent).toBe("Specialist 6");
  });

  it("shows a list of six whole, with no button", () => {
    const specialists = Array.from({ length: 6 }, (_, index) => ({
      id: `s-${index}`,
      name: `Specialist ${index + 1}`,
      href: `/spaces/s1/chat?type=assistant&id=s-${index}`
    }));
    renderInApp(<StartState partner={{ ...partner, specialists }} />);
    expect(screen.getAllByRole("link")).toHaveLength(6);
    expect(screen.queryByRole("button", { name: /^Visa alla/ })).toBeNull();
  });

  it("leaves them out while the model cannot call tools, since it then answers alone", () => {
    renderInApp(<StartState partner={{ ...partner, completionModel: model(false) }} />);
    expect(screen.queryByText("Rådfrågar vid behov")).toBeNull();
    expect(screen.queryByRole("link")).toBeNull();
  });

  it("names them under the greeting of a space's own assistant too", () => {
    renderInApp(
      <StartState partner={{ ...partner, type: "default-assistant", description: undefined }} />
    );
    const list = screen.getByRole("list", { name: "Rådfrågar vid behov" });
    expect(within(list).getAllByRole("link")).toHaveLength(2);
  });

  it("shows nothing for an assistant without specialists", () => {
    renderInApp(<StartState partner={{ ...partner, specialists: [] }} />);
    expect(screen.queryByText("Rådfrågar vid behov")).toBeNull();
  });
});
