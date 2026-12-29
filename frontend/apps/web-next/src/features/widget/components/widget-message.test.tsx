// @vitest-environment jsdom
import { fireEvent, screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { renderInApp } from "@/test/render";
import CITATION_FORMS from "../../../../../../../backend/tests/fixtures/citation_forms.json";
import type { WidgetMessage as Message } from "./use-widget-conversation";
import { WidgetMessage } from "./widget-message";

function reference(id: string, title: string, url: string | null) {
  return {
    id,
    metadata: { title, url, embedding_model_id: "em", size: 10 },
    group_id: null,
    website_id: null,
    original_available: true
  };
}

function message(references: ReturnType<typeof reference>[]): Message {
  return {
    id: "message-1",
    question: "Vad kostar bygglov?",
    answer: "Svaret.",
    references,
    files: [],
    generated_files: [],
    tools: { assistants: [] },
    mcp_tool_references: [],
    completion_model: null
  } as unknown as Message;
}

describe("WidgetMessage source links", () => {
  it("opens the cited source even when a heading uses the citation marker", () => {
    const turn = {
      ...message([reference("aaaaaaaa-0000-4000-8000-000000000001", "Taxan", null)]),
      answer: '<h3 id="widget-0-cite-1">Avgifter</h3>\n\nSe taxan<inref id="aaaaaaaa"/>.'
    };
    renderInApp(
      <ol>
        <WidgetMessage message={turn} index={0} isLast isLoading={false} />
      </ol>
    );
    const citation = screen.getByRole("link", { name: "Källa 1" });
    expect(citation.getAttribute("href")).toBe("#widget-0-source-0");
    fireEvent.click(citation);
    const sources = screen.getByRole("region", { name: "Källor" });
    expect(within(sources).getByText("Taxan")).toBeTruthy();
  });

  it.each(CITATION_FORMS)("numbers a source that the answer cites as %j", (form) => {
    const turn = {
      ...message([reference("aaaaaaaa-0000-4000-8000-000000000001", "Taxan", null)]),
      answer: `Se taxan${form.replace("{}", "aaaaaaaa")}.`
    };
    renderInApp(
      <ol>
        <WidgetMessage message={turn} index={0} isLast isLoading={false} />
      </ol>
    );
    expect(screen.getByRole("link", { name: "Källa 1" }).closest("p")?.textContent).toBe(
      "Se taxan1."
    );
  });

  it("shows no part of a reference that the answer was stopped in", () => {
    renderInApp(
      <ol>
        <WidgetMessage
          message={{ ...message([]), answer: 'Se taxan <inref id="aaaa' }}
          index={0}
          isLast
          isLoading={false}
        />
      </ol>
    );
    expect(screen.getByText(/Se taxan/).textContent?.trim()).toBe("Se taxan");
  });

  it("a knowledge source links out only to an absolute web address", () => {
    renderInApp(
      <ol>
        <WidgetMessage
          message={message([
            reference(
              "aaaaaaaa-0000-4000-8000-000000000001",
              "Webbsida",
              "https://sundsvall.se/bygglov"
            ),
            reference("cccccccc-0000-4000-8000-000000000003", "Skript", "javascript:alert(1)"),
            reference("dddddddd-0000-4000-8000-000000000004", "E-post", "mailto:x@example.com"),
            reference("eeeeeeee-0000-4000-8000-000000000005", "Relativ", "/intern/sida"),
            reference("ffffffff-0000-4000-8000-000000000006", "Protokollrelativ", "//evil.example")
          ])}
          index={0}
          isLast
          isLoading={false}
        />
      </ol>
    );
    fireEvent.click(screen.getByRole("button", { name: /5 källor/ }));
    const sources = screen.getByRole("region", { name: "Källor" });
    expect(
      within(sources)
        .getAllByRole("link")
        .map((link) => link.getAttribute("href"))
    ).toEqual(["https://sundsvall.se/bygglov"]);
    // The other sources are listed, as documents without a link.
    for (const title of ["Skript", "E-post", "Relativ", "Protokollrelativ"]) {
      expect(within(sources).getByText(title)).toBeTruthy();
    }
  });
});

it.each([
  [false, false, false],
  [true, false, false],
  [true, true, false],
  [true, false, true]
])(
  "respects specialist, source and activity visibility (%s, %s, %s)",
  (showSpecialists, showSources, showActivity) => {
    const turn = {
      ...message([]),
      widget_specialist_answers: [
        {
          ordinal: 1,
          name: "Biblioteket",
          answer: "Öppet till fem",
          sources: [{ title: "Öppettider", url: "https://example.org/tider" }],
          activity: ["Bibliotekssök"]
        }
      ]
    };
    renderInApp(
      <ol>
        <WidgetMessage
          message={turn}
          index={0}
          isLast
          isLoading={false}
          showSpecialists={showSpecialists}
          showSources={showSources}
          showActivity={showActivity}
        />
      </ol>
    );
    const summary = screen.queryByText(/Svar från Biblioteket/);
    expect(Boolean(summary)).toBe(showSpecialists);
    if (summary) fireEvent.click(summary);
    expect(Boolean(screen.queryByText("Öppet till fem"))).toBe(showSpecialists);
    expect(Boolean(screen.queryByText("Öppettider"))).toBe(showSpecialists && showSources);
    expect(Boolean(screen.queryByText("Bibliotekssök"))).toBe(showSpecialists && showActivity);
  }
);
