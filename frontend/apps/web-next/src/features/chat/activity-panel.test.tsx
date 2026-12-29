// @vitest-environment jsdom
import { cleanup, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { useEffect, useState } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { EneoUIMessage } from "@/lib/chat/types";
import { expectNoAxeViolations } from "@/test/axe";
import { renderInApp } from "@/test/render";
import { observedElements, reportResize, setViewport } from "@/test/setup-dom";
import { StepList } from "./activity-steps";
import { deriveActivity } from "./activity";
import { ActivityPanelBody, type ActivityTab } from "./activity-panel";
import { ActivityPill } from "./activity-pill";
import { sourceAnchorId } from "./activity-sources";
import type { TurnDurations } from "./activity-timings";
import { SidePanel } from "./side-panel/side-panel";
import { SidePanelStore } from "./side-panel/side-panel-store";

type Part = EneoUIMessage["parts"][number];

afterEach(cleanup);

const knowledge = [{ id: "group-1", name: "Upphandlingspolicy", kind: "collection" as const }];

const message: EneoUIMessage = {
  id: "answer-1",
  role: "assistant",
  metadata: {
    completionModel: { id: "m", name: "claude-haiku", nickname: "Claude Haiku 4.5" },
    tokens: { completion: 1842 }
  },
  parts: [
    {
      type: "source-document",
      sourceId: "doc-1",
      mediaType: "text/plain",
      title: "Upphandlingspolicy 2024.pdf",
      providerMetadata: { eneo: { group_id: "group-1" } }
    } as Part,
    {
      type: "source-document",
      sourceId: "doc-2",
      mediaType: "text/plain",
      title: "LOU 19 kap.",
      providerMetadata: { eneo: { metadata: { url: "https://riksdagen.se/lou" } } }
    } as Part,
    { type: "reasoning", text: "Jämför policyn mot LOU.", state: "done" },
    {
      type: "dynamic-tool",
      toolName: "lou_troskelvarden",
      toolCallId: "call-1",
      state: "output-available",
      input: { ar: 2026 },
      output: { status: "succeeded" },
      providerMetadata: { eneo: { server_name: "lou", approved: true } }
    } as Part,
    { type: "text", text: "Gränsen är 700 000 kr[1].", state: "done" }
  ]
};

const durations: TurnDurations = {
  totalMs: 14_600,
  stepMs: { knowledge: 2_100, "reasoning-0": 1_200, "tool-call-1": 600, answer: 5_900 },
  tokens: null,
  finishedAt: null
};

const EMPTY_CONTENTS = { views: [], documents: [], uploads: [] };

/**
 * The activity as the chat shows it: the pill in the conversation, the body
 * as the side panel's occupant: beside the conversation on a desktop (1008 px
 * beside the SideNav), a bottom sheet on a phone (decision 14).
 */
function Harness({
  initialSource = null,
  variant = "side"
}: {
  initialSource?: number | null;
  variant?: "side" | "sheet";
}) {
  setViewport(variant === "sheet" ? "phone" : "desktop");
  const [open, setOpen] = useState(initialSource !== null);
  const [tab, setTab] = useState<ActivityTab>(initialSource !== null ? "sources" : "steps");
  const [panel] = useState(() => new SidePanelStore(() => Promise.reject(new Error("unused"))));
  const activity = deriveActivity(message, { knowledge });
  // jsdom has no layout: the region is measured as a browser would.
  useEffect(() => {
    for (const element of observedElements()) {
      reportResize(element, { width: variant === "sheet" ? 390 : 1008, height: 800 });
    }
  }, [variant]);
  return (
    <SidePanel
      panel={panel}
      messages={[message]}
      contents={EMPTY_CONTENTS}
      versionsOf={() => []}
      exportOf={() => null}
      saverOf={() => null}
      latestActivity={null}
      activity={
        open
          ? {
              detail: "4 steg",
              onClose: () => setOpen(false),
              body: (
                <ActivityPanelBody
                  messageId={message.id}
                  activity={activity}
                  durations={durations}
                  sessionId={null}
                  tab={tab}
                  onTabChange={setTab}
                  focusSource={initialSource}
                />
              )
            }
          : null
      }
    >
      <ActivityPill
        activity={activity}
        durations={durations}
        expanded={open}
        onToggle={() => setOpen((value) => !value)}
      />
    </SidePanel>
  );
}

describe("ActivityPill", () => {
  it("summarises steps, time and sources and is a disclosure for the panel", () => {
    renderInApp(<Harness />);
    const pill = screen.getByRole("button", { name: /aktivitet: 4 steg · 14,6 s · 2 källor/i });
    expect(pill.getAttribute("aria-expanded")).toBe("false");
    expect(pill.hasAttribute("aria-controls")).toBe(false);

    fireEvent.click(pill);
    expect(pill.getAttribute("aria-expanded")).toBe("true");
    expect(pill.getAttribute("aria-controls")).toBe("chat-activity-panel");
    expect(document.getElementById("chat-activity-panel")).not.toBeNull();
  });

  it("names the running step while an answer streams", () => {
    const live = deriveActivity(
      {
        ...message,
        parts: [{ ...(message.parts[3] as Part), state: "input-available" } as Part]
      },
      { streaming: true }
    );
    renderInApp(
      <ActivityPill activity={live} durations={null} expanded={false} onToggle={vi.fn()} />
    );
    expect(
      screen.getByRole("button", { name: /aktivitet: lou_troskelvarden…|lou troskelvarden…/i })
    ).toBeTruthy();
  });
});

describe("ActivityPanel", () => {
  it("moves focus to the selected tab, lists steps with durations and closes on Escape", async () => {
    renderInApp(<Harness />);
    const pill = screen.getByRole("button", { name: /aktivitet:/i });
    fireEvent.click(pill);

    const panel = screen.getByRole("complementary", { name: "Aktivitet för svaret" });
    const stepsTab = within(panel).getByRole("tab", { name: "Steg" });
    await waitFor(() => expect(document.activeElement).toBe(stepsTab));
    expect(stepsTab.getAttribute("aria-selected")).toBe("true");

    const steps = within(panel).getByRole("tabpanel", { name: "Steg" });
    expect(within(steps).getByText("Sökte i kunskap")).toBeTruthy();
    expect(within(steps).getByText("Upphandlingspolicy")).toBeTruthy();
    expect(within(steps).getByText("Resonerade")).toBeTruthy();
    expect(within(steps).getByText("Skrev svaret")).toBeTruthy();
    expect(within(steps).getByText("Claude Haiku 4.5 · 1 842 tokens")).toBeTruthy();
    expect(within(steps).getByText("Godkänt")).toBeTruthy();
    expect(within(steps).getByText("1,2 s")).toBeTruthy();
    expect(within(steps).getAllByText("Klar").length).toBeGreaterThan(0);
    expect(within(panel).getByText("Totalt 14,6 s")).toBeTruthy();

    fireEvent.keyDown(stepsTab, { key: "Escape" });
    expect(screen.queryByRole("complementary", { name: "Aktivitet för svaret" })).toBeNull();
    expect(pill.getAttribute("aria-expanded")).toBe("false");
  });

  it("tells how many documents a search found, as long as that is known", () => {
    const session: Part = {
      type: "data-session",
      data: {
        session_id: "session-1",
        completion_model: null,
        files: [],
        web_search_references: [],
        mcp_tool_references: []
      }
    };
    const steps = (parts: Part[]) => (
      <StepList
        activity={deriveActivity({ ...message, parts }, { knowledge })}
        durations={null}
        sessionId={null}
      />
    );
    const view = renderInApp(steps([session, ...message.parts]));
    expect(screen.getByText("2 träffar")).toBeTruthy();

    // Opened again: only the cited documents are saved with the answer.
    view.rerender(steps(message.parts));
    expect(screen.getByText("Sökte i kunskap")).toBeTruthy();
    expect(screen.getByText("Upphandlingspolicy")).toBeTruthy();
    expect(screen.queryByText(/träff/)).toBeNull();
  });

  it("keeps reasoning and tool call details behind disclosures", () => {
    renderInApp(<Harness />);
    fireEvent.click(screen.getByRole("button", { name: /aktivitet:/i }));
    const reasoning = screen.getByRole("button", { name: "Resonemang" });
    expect(reasoning.getAttribute("aria-expanded")).toBe("false");
    fireEvent.click(reasoning);
    expect(reasoning.getAttribute("aria-expanded")).toBe("true");
    expect(screen.getByText("Jämför policyn mot LOU.")).toBeTruthy();
    // The tool call: the server named above the rows, a row with the tool's
    // readable name and its arguments, which opens to the argument list.
    expect(screen.getByText("lou")).toBeTruthy();
    const call = screen.getByRole("button", { name: /Lou troskelvarden/ });
    expect(call.textContent).toContain("ar: 2026");
    expect(call.getAttribute("aria-expanded")).toBe("false");
    fireEvent.click(call);
    expect(call.getAttribute("aria-expanded")).toBe("true");
    expect(screen.getByText("Argument")).toBeTruthy();
    expect(screen.getByText("ar")).toBeTruthy();
    expect(screen.getByText("2026")).toBeTruthy();
  });

  it("switches to numbered sources with where they come from", () => {
    renderInApp(<Harness />);
    fireEvent.click(screen.getByRole("button", { name: /aktivitet:/i }));
    fireEvent.click(screen.getByRole("tab", { name: /källor/i }));
    const sources = screen.getByRole("tabpanel", { name: "Källor" });
    const items = within(sources).getAllByRole("listitem");
    expect(items).toHaveLength(2);
    expect(items[0]!.textContent).toContain("Upphandlingspolicy 2024.pdf");
    expect(items[0]!.textContent).toContain("Upphandlingspolicy");
    const link = within(items[1]!).getByRole("link", { name: /LOU 19 kap\./ });
    expect(link.getAttribute("href")).toBe("https://riksdagen.se/lou");
    expect(link.getAttribute("target")).toBe("_blank");
    expect(items[1]!.textContent).toContain("riksdagen.se");
  });

  it("shows each source a search found something in with its kind and name", async () => {
    const found = (sourceId: string, ids: Record<string, string>): Part =>
      ({
        type: "source-document",
        sourceId,
        mediaType: "text/plain",
        title: sourceId,
        providerMetadata: { eneo: ids }
      }) as Part;
    const activity = deriveActivity(
      {
        ...message,
        parts: [
          found("doc-1", { group_id: "group-1" }),
          found("doc-2", { website_id: "site-1" }),
          found("doc-3", { integration_knowledge_id: "item-1" }),
          found("doc-4", { integration_knowledge_id: "item-2" })
        ]
      },
      {
        knowledge: [
          ...knowledge,
          { id: "site-1", name: "LOU-vägledning", kind: "website" },
          { id: "import-1", name: "Byggnad", kind: "sharepoint", itemIds: ["item-1", "item-2"] }
        ]
      }
    );
    renderInApp(<StepList activity={activity} durations={null} sessionId={null} />);
    const step = screen.getByText("Sökte i kunskap").closest("li")!;
    const origins = within(step).getAllByRole("listitem");
    expect(origins.map((origin) => origin.textContent)).toEqual([
      "Samling: Upphandlingspolicy",
      "Webbplats: LOU-vägledning",
      "SharePoint: Byggnad"
    ]);
    expect(origins[2]!.querySelector("img")?.getAttribute("src")).toBe(
      "/integration-logos/sharepoint.png"
    );
    await expectNoAxeViolations(document.body);
  });

  /** The sources of an answer that was given one and cites none. */
  function uncited(state: "streaming" | "done") {
    const excerpt: Part = {
      type: "data-mcp-tool-references",
      data: {
        mcp_tool_references: [
          {
            id: "aaaaaaaa-1111",
            uri: "eneo://info-blob/policy#chunk-1",
            mime_type: "text/plain",
            content: "Gränsen är 700 000 kr.",
            meta: { title: "Upphandlingspolicy" },
            tool_call_id: "call-1"
          }
        ]
      }
    } as Part;
    const session: Part = {
      type: "data-session",
      data: {
        session_id: "session-1",
        completion_model: null,
        files: [],
        web_search_references: [],
        mcp_tool_references: []
      }
    };
    return (
      <ActivityPanelBody
        messageId={message.id}
        activity={deriveActivity(
          { ...message, parts: [session, excerpt, { type: "text", text: "Jag vet inte.", state }] },
          { streaming: state === "streaming" }
        )}
        durations={null}
        sessionId={null}
        tab="sources"
        onTabChange={vi.fn()}
        focusSource={null}
      />
    );
  }

  it("leaves focus among the sources when what was read is not one of them any more", async () => {
    const view = renderInApp(uncited("streaming"));
    const trigger = screen.getByRole("button", { name: /^Upphandlingspolicy/ });
    trigger.focus();
    fireEvent.click(trigger);
    const dialog = await screen.findByRole("dialog", { name: /^Upphandlingspolicy/ });

    // The answer is finished, and cites nothing.
    view.rerender(uncited("done"));
    expect(trigger.isConnected).toBe(false);
    expect(screen.getByRole("dialog", { name: /^Upphandlingspolicy/ })).toBe(dialog);
    expect(within(dialog).getByText("Gränsen är 700 000 kr.")).toBeTruthy();

    fireEvent.click(within(dialog).getByRole("button", { name: "Klar" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    const sources = screen.getByRole("tabpanel", { name: "Källor" });
    await waitFor(() => expect(document.activeElement).toBe(sources));
  });

  it("keeps focus among the sources when the one that has it goes", async () => {
    const view = renderInApp(uncited("streaming"));
    screen.getByRole("button", { name: /^Upphandlingspolicy/ }).focus();

    view.rerender(uncited("done"));

    const sources = screen.getByRole("tabpanel", { name: "Källor" });
    await waitFor(() => expect(document.activeElement).toBe(sources));
  });

  it("takes no focus when a source goes that did not have it", async () => {
    const view = renderInApp(uncited("streaming"));
    (document.activeElement as HTMLElement).blur();

    view.rerender(uncited("done"));

    await new Promise(requestAnimationFrame);
    expect(document.activeElement).toBe(document.body);
  });

  it("focuses the source a citation opened", async () => {
    renderInApp(<Harness initialSource={1} />);
    const target = document.getElementById(sourceAnchorId(message.id, 2));
    await waitFor(() => expect(document.activeElement).toBe(target));
  });

  // Where the conversation would keep less than 480 px beside it (phones,
  // iPads upright, 200–400% zoom) the panel is a modal sheet.
  it("focuses the cited source in the bottom sheet once it has opened", async () => {
    renderInApp(<Harness initialSource={1} variant="sheet" />);
    const sheet = await screen.findByRole("dialog", { name: "Aktivitet för svaret" });
    const target = document.getElementById(sourceAnchorId(message.id, 2));
    expect(sheet.contains(target)).toBe(true);
    await waitFor(() => expect(document.activeElement).toBe(target));
  });

  it("points the pill at the sheet it opens", async () => {
    renderInApp(<Harness variant="sheet" />);
    const pill = screen.getByRole("button", { name: /aktivitet:/i });
    fireEvent.click(pill);
    const sheet = await screen.findByRole("dialog", { name: "Aktivitet för svaret" });
    const controlled = document.getElementById(pill.getAttribute("aria-controls") ?? "");
    expect(controlled).not.toBeNull();
    expect(sheet.contains(controlled)).toBe(true);
    await expectNoAxeViolations(sheet);
  });

  it("has no axe violations with either tab open", async () => {
    renderInApp(<Harness />);
    fireEvent.click(screen.getByRole("button", { name: /aktivitet:/i }));
    await expectNoAxeViolations(document.body);
    fireEvent.click(screen.getByRole("tab", { name: /källor/i }));
    await expectNoAxeViolations(document.body);
  });
});

it.each([true, false])(
  "labels an unresolved spreadsheet attempt without claiming completion (streaming: %s)",
  (streaming) => {
    const activity = deriveActivity(
      {
        id: "retrying",
        role: "assistant",
        parts: [
          {
            type: "dynamic-tool",
            toolName: "query_table",
            toolCallId: "failed-query",
            state: "output-error",
            errorText: "Invalid query",
            input: { sql: "SELECT SUM(cost) FROM t" },
            callProviderMetadata: {
              eneo: { server_name: "Spreadsheet", is_bundled: true, purpose: "file_analysis" }
            }
          }
        ]
      },
      { streaming }
    );
    renderInApp(<StepList activity={activity} durations={null} sessionId={null} />);
    expect(
      screen.getAllByText(streaming ? "Tidigare försök" : "Misslyckades").length
    ).toBeGreaterThan(0);
    expect(screen.queryByText("Beräknade sammanställning")).toBeNull();
    expect(screen.getAllByText("Beräknar sammanställning").length).toBeGreaterThan(0);
  }
);
