// @vitest-environment jsdom
import { cleanup, screen, within } from "@testing-library/react";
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

  it("leaves them out while the model cannot call tools, since it then answers alone", () => {
    renderInApp(<StartState partner={{ ...partner, completionModel: model(false) }} />);
    expect(screen.queryByText("Rådfrågar vid behov")).toBeNull();
    expect(screen.queryByRole("link")).toBeNull();
  });

  it("shows nothing for an assistant without specialists", () => {
    renderInApp(<StartState partner={{ ...partner, specialists: [] }} />);
    expect(screen.queryByText("Rådfrågar vid behov")).toBeNull();
  });
});
