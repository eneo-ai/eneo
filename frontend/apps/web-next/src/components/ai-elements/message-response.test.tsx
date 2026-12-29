// @vitest-environment jsdom
import { cleanup, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { useMemo } from "react";
import { afterEach, beforeAll, describe, expect, it, vi } from "vitest";
import { expectNoAxeViolations } from "@/test/axe";
import { renderInApp } from "@/test/render";
import { resolveInrefs } from "@/lib/chat/inref";
import {
  CitationSourcesProvider,
  citationComponents,
  citationNumber,
  rehypeCitations
} from "./citation";
import { answerHeadingLevel } from "./markdown-components";
import { katexStore } from "./math";
import { MessageResponse } from "./message";

afterEach(cleanup);
// Typeset formulas from the first render; math-load.test.tsx covers KaTeX arriving later.
beforeAll(() => katexStore.load());

const SOURCES = [
  { title: "Upphandlingspolicy 2024", url: "https://intranat.kommun.se/policy" },
  { title: "LOU 19 kap." }
];
const SOURCE_IDS = ["a5477f85-1111", "b3291cc0-2222"];

const ANSWER = [
  "## Sammanfattning",
  "",
  'Gränsen stämmer med tröskelvärdet<inref id="a5477f85"/>, men efterannonsering saknas<inref id="b3291cc0"/>.',
  "",
  "| Kommun | Avvikelse |",
  "| --- | --- |",
  "| Sundsvall | Hög |",
  "| Umeå | Medel |",
  "",
  "1. Lägg till krav på efterannonsering.",
  "2. Inför stickprov.",
  "",
  "```json",
  '{ "gräns": 700000 }',
  "```"
].join("\n");

function Answer({
  text,
  onOpenSource
}: {
  text: string;
  onOpenSource: (index: number, trigger: HTMLElement) => void;
}) {
  // Memoized like the chat does, so blocks are not re-parsed every render.
  const rehypePlugins = useMemo(() => [rehypeCitations(SOURCES.length, "msg-1")], []);
  return (
    <CitationSourcesProvider value={SOURCES} prefix="msg-1" onOpenSource={onOpenSource}>
      <MessageResponse rehypePlugins={rehypePlugins} components={citationComponents}>
        {resolveInrefs(text, SOURCE_IDS)}
      </MessageResponse>
    </CitationSourcesProvider>
  );
}

function renderAnswer(
  onOpenSource: (index: number, trigger: HTMLElement) => void = vi.fn(),
  text = ANSWER
) {
  return renderInApp(<Answer text={text} onOpenSource={onOpenSource} />);
}

describe("MessageResponse", () => {
  // Regression: passing rehypePlugins replaced Streamdown's defaults (GFM), so
  // tables rendered as raw `| a | b |` text.
  it("renders GFM tables as real tables while citations still resolve", () => {
    const { container } = renderAnswer();

    const table = container.querySelector("table");
    expect(table).not.toBeNull();
    expect(container.textContent).not.toContain("| Kommun |");
    const headers = within(table!).getAllByRole("columnheader");
    expect(headers.map((th) => th.textContent)).toEqual(["Kommun", "Avvikelse"]);
    for (const th of headers) expect(th.getAttribute("scope")).toBe("col");
    expect(within(table!).getAllByRole("row")).toHaveLength(3);

    // Chips open the source in the activity panel: buttons, not dead in-page links.
    const first = screen.getByRole("button", { name: "Källa 1: Upphandlingspolicy 2024" });
    expect(first.textContent).toBe("1");
    expect(first.hasAttribute("href")).toBe(false);
    expect(screen.getByRole("button", { name: "Källa 2: LOU 19 kap." })).toBeTruthy();
  });

  it("puts tables and code blocks in named scroll regions", async () => {
    renderAnswer();
    // Astryx ScrollableArea: a named region that joins the tab order only when
    // the table overflows (jsdom has no layout, so it never does here).
    const tableRegion = screen.getByRole("region", { name: "Tabell" });
    expect(tableRegion.querySelector("table")).not.toBeNull();
    expect(tableRegion.hasAttribute("tabindex")).toBe(false);

    const codeRegion = await screen.findByRole("region", { name: "Kodblock (json)" });
    expect(codeRegion.getAttribute("tabindex")).toBe("0");
    expect(codeRegion.textContent).toContain("700000");
    expect(screen.getByRole("button", { name: "Kopiera kod" })).toBeTruthy();
  });

  it("keeps list numbering and starts answer headings at h3", () => {
    const { container } = renderAnswer();
    const list = container.querySelector("ol");
    expect(list?.className).toContain("list-decimal");
    expect(list?.querySelectorAll("li")).toHaveLength(2);
    expect(screen.getByRole("heading", { level: 3, name: "Sammanfattning" })).toBeTruthy();
    expect(answerHeadingLevel(1)).toBe(3);
    expect(answerHeadingLevel(3)).toBe(4);
    expect(answerHeadingLevel(6)).toBe(6);
  });

  it("opens the cited source", () => {
    const onOpenSource = vi.fn();
    renderAnswer(onOpenSource);
    const chip = screen.getByRole("button", { name: "Källa 2: LOU 19 kap." });
    fireEvent.click(chip);
    expect(onOpenSource).toHaveBeenCalledWith(1, chip);
  });

  it("leaves raw numeric brackets plain while rendering a validated inref as a chip", () => {
    const { container } = renderAnswer(
      vi.fn(),
      'Literal [1] and [3]. Cited<inref id="a5477f85"/>.'
    );
    expect(container.textContent).toContain("Literal [1] and [3].");
    const chips = screen.getAllByRole("button", { name: /^Källa \d+:/ });
    expect(chips).toHaveLength(1);
    expect(chips[0]?.textContent).toBe("1");
  });

  it("shows an out-of-range private marker as plain text", () => {
    const { container } = renderAnswer(vi.fn(), "Out of range \uE0003\uE001.");
    expect(container.textContent).toContain("Out of range [3].");
    expect(screen.queryByRole("button", { name: /^Källa \d+:/ })).toBeNull();
  });

  // Links outside this message's numbered sources remain ordinary links.
  it("keeps other links plain, even when they look like citation markers", () => {
    renderAnswer(
      vi.fn(),
      [
        "Se [policyn](https://evil.example/lou-cite-1),",
        "[ett annat svar](#msg-2-cite-1) och [en saknad källa](#msg-1-cite-9)."
      ].join(" ")
    );
    expect(screen.queryByRole("button", { name: /^Källa/ })).toBeNull();
    const external = screen.getByRole("link", { name: "policyn" });
    expect(external.getAttribute("href")).toBe("https://evil.example/lou-cite-1");
    expect(external.getAttribute("target")).toBe("_blank");
    expect(screen.getByText("ett annat svar")).toBeTruthy();
    expect(screen.getByText("en saknad källa")).toBeTruthy();
  });

  it.each(["irc://chat.example/room", "xmpp:user@example.com", "streamdown:external"])(
    "keeps URLs outside the content policy inert: %s",
    (href) => {
      const { container } = renderAnswer(vi.fn(), `[Källtext](${href}) ![Bildtext](${href})`);
      expect(screen.getByText("Källtext")).toBeTruthy();
      expect(screen.queryByRole("link", { name: "Källtext" })).toBeNull();
      expect(container.querySelector("img[src]")).toBeNull();
    }
  );

  it.each([
    "javascript:alert(1)",
    "JaVaScRiPt:alert(1)",
    "java&#x09;script:alert(1)",
    "data:text/html;base64,PHNjcmlwdD4="
  ])("removes unsafe URLs from answer links and images: %s", (url) => {
    const { container } = renderAnswer(
      vi.fn(),
      `<a href="${url}">Källtext</a><img src="${url}" alt="Bildtext" />`
    );
    expect(container.textContent).toContain("Källtext");
    expect(container.querySelector("a[href], img[src]")).toBeNull();
  });

  it("isolates answer IDs from the page and keeps links to those headings working", () => {
    renderAnswer(vi.fn(), '<h3 id="main-content">Avsnitt</h3>\n\n[Hoppa](#main-content)');
    const heading = screen.getByRole("heading", { name: "Avsnitt" });
    expect(heading.id).toBeTruthy();
    expect(heading.id).not.toBe("main-content");
    expect(screen.getByRole("link", { name: "Hoppa" }).getAttribute("href")).toBe(`#${heading.id}`);
  });

  it("keeps safe links, relative citations and image URLs usable", () => {
    renderAnswer(
      vi.fn(),
      [
        "[Webb](https://example.com/source)",
        "[E-post](mailto:user@example.com)",
        "[Telefon](tel:+461234567)",
        "[Avsnitt](#section)",
        "![Bildtext](https://example.com/image.png)"
      ].join("\n\n")
    );
    for (const [name, href] of [
      ["Webb", "https://example.com/source"],
      ["E-post", "mailto:user@example.com"],
      ["Telefon", "tel:+461234567"],
      ["Avsnitt", "#section"]
    ]) {
      expect(screen.getByRole("link", { name }).getAttribute("href")).toBe(href);
    }
    expect(screen.getByRole("img", { name: "Bildtext" }).getAttribute("src")).toBe(
      "https://example.com/image.png"
    );
  });

  it("keeps an incomplete streaming link inert until its destination arrives", () => {
    const { rerender } = renderAnswer(vi.fn(), "[Källtext](");
    expect(screen.getByText("Källtext")).toBeTruthy();
    expect(screen.queryByRole("link", { name: "Källtext" })).toBeNull();
    rerender(<Answer text="[Källtext](https://example.com)" onOpenSource={vi.fn()} />);
    expect(screen.getByRole("link", { name: "Källtext" }).getAttribute("href")).toBe(
      "https://example.com/"
    );
  });

  it("shows a finished text in full, also after a sign that could begin a tag", () => {
    const text = "Om a <b gäller taxan.\n\nSista dagen är **31 mars**.";
    const { container } = renderInApp(<MessageResponse>{text}</MessageResponse>);
    expect(container.textContent).toContain("Om a <b gäller taxan.");
    expect(container.textContent).toContain("Sista dagen är 31 mars.");
  });

  it("keeps the inert image loading placeholder until the image URL arrives", () => {
    const { container, rerender } = renderAnswer(vi.fn(), "![Bildtext](");
    expect(container.querySelector('[data-streamdown="image-placeholder"]')).not.toBeNull();
    expect(container.querySelector("img[src]")).toBeNull();
    rerender(<Answer text="![Bildtext](https://example.com/image.png)" onOpenSource={vi.fn()} />);
    expect(container.querySelector('[data-streamdown="image-placeholder"]')).toBeNull();
    expect(screen.getByRole("img", { name: "Bildtext" }).getAttribute("src")).toBe(
      "https://example.com/image.png"
    );
  });

  it("matches only this message's markers within its sources", () => {
    expect(citationNumber("#msg-1-cite-2", "msg-1", 2)).toBe(2);
    expect(citationNumber("#msg-1-cite-3", "msg-1", 2)).toBeNull();
    expect(citationNumber("#msg-1-cite-0", "msg-1", 2)).toBeNull();
    expect(citationNumber("#msg-2-cite-1", "msg-1", 2)).toBeNull();
    expect(citationNumber("https://x.se/#msg-1-cite-1", "msg-1", 2)).toBeNull();
    expect(citationNumber("#msg-1-cite-1x", "msg-1", 2)).toBeNull();
    expect(citationNumber(undefined, "msg-1", 2)).toBeNull();
  });

  it("has no axe violations", async () => {
    const { container } = renderAnswer();
    await waitFor(() =>
      expect(screen.getByRole("region", { name: "Kodblock (json)" })).toBeTruthy()
    );
    await expectNoAxeViolations(container);
  });

  it("gives display formulas a named scroll region while keeping inline math inline", async () => {
    const { container } = renderAnswer(vi.fn(), "Med $x$:\n\n\\[x^2 + y^2 = z^2\\]");
    const formula = screen.getByRole("region", { name: "Formel" });
    expect(formula.querySelector("math")?.getAttribute("display")).toBe("block");
    expect(container.querySelectorAll("math")).toHaveLength(2);
    expect(container.querySelector("p")?.querySelector("math")).not.toBeNull();
    expect(formula.hasAttribute("tabindex")).toBe(false);
    await expectNoAxeViolations(container);
  });
});
