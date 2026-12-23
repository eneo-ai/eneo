import { page, userEvent } from "vitest/browser";
import { render } from "vitest-browser-svelte";
import { beforeEach, describe, expect, test, vi } from "vitest";
import type { ConversationMessage } from "@eneo/eneo-js";
import "../../../../app.css";
import axe from "axe-core";
import { contrastAgainst } from "./contrastProbe";
import WidgetMessage from "./WidgetMessage.svelte";

vi.mock("$lib/paraglide/messages", () => ({
  m: new Proxy<Record<string, (params?: Record<string, unknown>) => string>>(
    {},
    {
      get: (_target, key) => (params?: Record<string, unknown>) =>
        params ? `${String(key)} ${JSON.stringify(params)}` : String(key)
    }
  )
}));

const WEB_ID = "aaaaaaaa-0000-4000-8000-000000000001";
const FILE_ID = "bbbbbbbb-0000-4000-8000-000000000002";

function reference(id: string, title: string, url: string | null) {
  return {
    id,
    metadata: { title, url, embedding_model_id: "em", size: 10 },
    group_id: null,
    website_id: null,
    original_available: true
  };
}

function message(answer: string): ConversationMessage {
  return {
    id: "message-1",
    question: "Vad kostar bygglov?",
    answer,
    references: [
      reference(WEB_ID, "Avgifter för bygglov", "https://sundsvall.se/bygglov/avgifter"),
      // The same document retrieved twice folds into one source.
      reference(WEB_ID, "Avgifter för bygglov", "https://sundsvall.se/bygglov/avgifter"),
      reference(FILE_ID, "Taxa plan- och bygglov.pdf", null)
    ],
    files: [],
    tools: { assistants: [] },
    completion_model: null
  } as unknown as ConversationMessage;
}

function renderMessage(answer = "Svaret.", showSources = true) {
  return render(WidgetMessage, {
    message: message(answer),
    index: 0,
    isLast: true,
    isLoading: false,
    showSources
  });
}

describe("WidgetMessage source links", () => {
  test("a knowledge source links out only to an absolute web address", async () => {
    render(WidgetMessage, {
      message: {
        ...message("Svaret."),
        references: [
          reference(WEB_ID, "Webbsida", "https://sundsvall.se/bygglov"),
          reference("cccccccc-0000-4000-8000-000000000003", "Skript", "javascript:alert(1)"),
          reference("dddddddd-0000-4000-8000-000000000004", "E-post", "mailto:x@example.com"),
          reference("eeeeeeee-0000-4000-8000-000000000005", "Relativ", "/intern/sida"),
          reference("ffffffff-0000-4000-8000-000000000006", "Protokollrelativ", "//evil.example")
        ]
      },
      index: 0,
      isLast: true,
      isLoading: false,
      showSources: true
    });
    await userEvent.click(page.getByRole("button", { name: /widget_sources_count/ }));
    const links = page.getByRole("link").elements() as HTMLAnchorElement[];
    expect(links.map((link) => link.getAttribute("href"))).toEqual([
      "https://sundsvall.se/bygglov"
    ]);
    // The other sources are listed, as documents without a link.
    for (const title of ["Skript", "E-post", "Relativ", "Protokollrelativ"]) {
      await expect.element(page.getByText(title, { exact: true })).toBeVisible();
    }
  });

  test("raw HTML in an answer is shown as text, never rendered", async () => {
    renderMessage('Se <img src=x onerror="alert(1)"> här.');
    await expect.element(page.getByText(/onerror/)).toBeVisible();
    expect(document.querySelectorAll("img")).toHaveLength(0);
  });
});

describe("WidgetMessage sources", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
  });

  test("keeps the source list collapsed until the visitor opens it", async () => {
    renderMessage();

    const toggle = page.getByRole("button", { name: /widget_sources_count_other/ });
    await expect.element(toggle).toHaveAttribute("aria-expanded", "false");
    await expect.element(toggle).toHaveTextContent('{"count":2}');
    expect(page.getByRole("list").elements()).toHaveLength(0);

    await toggle.click();

    await expect.element(toggle).toHaveAttribute("aria-expanded", "true");
    const link = page.getByRole("link", { name: /Avgifter för bygglov/ });
    await expect.element(link).toHaveAttribute("href", "https://sundsvall.se/bygglov/avgifter");
    await expect.element(link).toHaveAttribute("target", "_blank");
    await expect.element(page.getByText("sundsvall.se")).toBeVisible();
    await expect.element(page.getByText("widget_source_document")).toBeVisible();
  });

  test("copies a document reference for a source without a link", async () => {
    const writeText = vi.spyOn(navigator.clipboard, "writeText").mockResolvedValue();
    renderMessage();

    await page.getByRole("button", { name: /widget_sources_count_other/ }).click();
    await page.getByRole("button", { name: /widget_copy_reference_for/ }).click();

    expect(writeText).toHaveBeenCalledWith(
      `Taxa plan- och bygglov.pdf – ${location.origin}/documents/${FILE_ID}`
    );
    await expect.element(page.getByText("widget_reference_copied").first()).toBeVisible();
  });

  test("announces every copy, not only the first", async () => {
    vi.spyOn(navigator.clipboard, "writeText").mockResolvedValue();
    renderMessage();
    await page.getByRole("button", { name: /widget_sources_count_other/ }).click();
    const copy = page.getByRole("button", { name: /widget_copy_reference_for/ });
    await copy.click();
    const region = document.querySelector("section [aria-live='polite']")!;
    await vi.waitFor(() => expect(region.textContent).toContain("widget_reference_copied"));

    // Identical text set twice leaves the DOM alone and a screen reader silent,
    // so the region is emptied before it says the same thing again.
    const changes: MutationRecord[] = [];
    const observer = new MutationObserver((records) => changes.push(...records));
    observer.observe(region, { childList: true, subtree: true, characterData: true });
    await copy.click();
    await vi.waitFor(() => expect(changes.length).toBeGreaterThan(0));
    await vi.waitFor(() => expect(region.textContent).toContain("widget_reference_copied"));
    observer.disconnect();
  });

  test("shows the reference as text when the clipboard is unavailable", async () => {
    vi.spyOn(navigator.clipboard, "writeText").mockRejectedValue(new Error("denied"));
    renderMessage();

    await page.getByRole("button", { name: /widget_sources_count_other/ }).click();
    await page.getByRole("button", { name: /widget_copy_reference_for/ }).click();

    await expect.element(page.getByText(`/documents/${FILE_ID}`, { exact: false })).toBeVisible();
  });

  test("hides citations and the list when the widget does not show sources", async () => {
    renderMessage(`Bygglov kostar pengar <inref id="${FILE_ID.slice(0, 8)}"/>.`, false);

    await expect.element(page.getByText("Bygglov kostar pengar", { exact: false })).toBeVisible();
    expect(page.getByRole("button", { name: /widget_sources_count/ }).elements()).toHaveLength(0);
    expect(page.getByRole("link", { name: /widget_citation_label/ }).elements()).toHaveLength(0);
  });

  test("folds finished tool activity into one line that opens to a timeline", async () => {
    const call = (id: string, timezone: string) => ({
      server_name: "TimeMCP",
      tool_name: "get_current_time",
      arguments: { timezone },
      tool_call_id: id,
      result_status: "completed"
    });
    render(WidgetMessage, {
      message: {
        ...message("Klockan är 14:02."),
        tool_calls: [call("c1", "Europe/Stockholm"), call("c2", "Asia/Tokyo")]
      } as unknown as ConversationMessage,
      index: 0,
      isLast: true,
      isLoading: false
    });

    const summary = page.getByRole("button", { name: /Get current time/ });
    await expect.element(summary).toHaveAttribute("aria-expanded", "false");
    await expect.element(summary).toHaveTextContent("internal_tool_steps_count");
    expect(page.getByText("Asia/Tokyo").elements()).toHaveLength(0);
    expect(page.getByText("get_current_time").elements()).toHaveLength(0);

    await summary.click();

    expect(page.getByText("Europe/Stockholm").query()).toBeNull();
    expect(page.getByText("Asia/Tokyo").query()).toBeNull();
    await expect.element(page.getByText("Get current time", { exact: true })).toBeVisible();
    await expect.element(page.getByText(/widget_activity_via/)).toHaveTextContent("TimeMCP");
  });

  test("a knowledge search is one sentence that credits no server", async () => {
    render(WidgetMessage, {
      message: {
        ...message("Colombianskt kaffe är ett säkert val."),
        tool_calls: [
          {
            server_name: "knowledge",
            tool_name: "search_knowledge",
            arguments: { query: "kaffe rekommendationer tips" },
            tool_call_id: "k1",
            result_status: "completed"
          }
        ]
      } as unknown as ConversationMessage,
      index: 0,
      isLast: true,
      isLoading: false
    });

    const activity = page.getByRole("group", { name: "widget_activity" });
    await expect
      .element(activity)
      .toHaveTextContent(
        'tool_search_knowledge_query_done {"query":"kaffe rekommendationer tips"}'
      );
    // The label already says where it searched.
    expect(page.getByText(/widget_activity_via/).elements()).toHaveLength(0);
    expect(activity.getByRole("button").elements()).toHaveLength(0);
  });

  test("several searches sum up without their queries and list each when opened", async () => {
    const search = (id: string, query: string) => ({
      server_name: "knowledge",
      tool_name: "search_knowledge",
      arguments: { query },
      tool_call_id: id,
      result_status: "completed"
    });
    render(WidgetMessage, {
      message: {
        ...message("Bryggkaffe passar."),
        tool_calls: [search("k1", "kaffe"), search("k2", "bryggkaffe")]
      } as unknown as ConversationMessage,
      index: 0,
      isLast: true,
      isLoading: false
    });

    const summary = page.getByRole("button", { name: /tool_search_knowledge_done/ });
    await expect
      .element(summary)
      .toHaveTextContent(/tool_search_knowledge_done · internal_tool_steps_count/);
    expect(summary.element().textContent).not.toContain("bryggkaffe");

    await summary.click();

    await expect.element(page.getByText(/"query":"bryggkaffe"/)).toBeVisible();
    await expect.element(page.getByText(/"query":"kaffe"/)).toBeVisible();
    expect(page.getByText(/widget_activity_via/).elements()).toHaveLength(0);
  });

  test("an external step credits its server inside the sentence, not beside it", async () => {
    render(WidgetMessage, {
      message: {
        ...message("Klockan är 14:02."),
        tool_calls: [
          {
            server_name: "TimeMCP",
            tool_name: "get_current_time",
            tool_call_id: "c1",
            result_status: "completed"
          }
        ]
      } as unknown as ConversationMessage,
      index: 0,
      isLast: true,
      isLoading: false
    });

    const via = page.getByText(/widget_activity_via/);
    await expect.element(via).toHaveTextContent("TimeMCP");
    // Part of the label's text, so it wraps with the sentence instead of
    // standing in a squeezed column of its own.
    const label = page.getByText("Get current time", { exact: false });
    expect(label.element().contains(via.element())).toBe(true);
  });

  test.each(["light", "dark"] as const)(
    "tells which service a step used in text that meets 4.5:1 (%s)",
    async (scheme) => {
      // The embed page always sets a scheme (the tokens only exist under
      // one) and paints the panel with the primary background.
      document.documentElement.dataset.theme = scheme;
      document.body.classList.add("bg-primary");
      const call = (id: string) => ({
        server_name: "TimeMCP",
        tool_name: "get_current_time",
        arguments: { timezone: "UTC" },
        tool_call_id: id,
        result_status: "completed"
      });
      try {
        // One step shows "via" beside it; several fold into a list that ends with it.
        for (const calls of [[call("c1")], [call("c1"), call("c2")]]) {
          const { unmount } = render(WidgetMessage, {
            message: {
              ...message("Klockan är 14:02."),
              tool_calls: calls
            } as unknown as ConversationMessage,
            index: 0,
            isLast: true,
            isLoading: false
          });
          const summary = page.getByRole("button", { name: /Get current time/ });
          if (summary.elements().length > 0) await summary.click();
          const via = page.getByText(/widget_activity_via/).element();
          expect(contrastAgainst(getComputedStyle(via).color, via)).toBeGreaterThanOrEqual(4.5);
          unmount();
        }
      } finally {
        delete document.documentElement.dataset.theme;
        document.body.classList.remove("bg-primary");
      }
    }
  );

  test("keeps tool activity out of view when the widget hides it", async () => {
    render(WidgetMessage, {
      message: {
        ...message("Klockan är 14:02."),
        tool_calls: [
          {
            server_name: "TimeMCP",
            tool_name: "get_current_time",
            tool_call_id: "c1",
            result_status: "completed"
          }
        ]
      } as unknown as ConversationMessage,
      index: 0,
      isLast: true,
      isLoading: false,
      showActivity: false
    });

    await expect.element(page.getByText("Klockan är 14:02.")).toBeVisible();
    expect(page.getByText(/Get current time/).elements()).toHaveLength(0);
    expect(page.getByText(/TimeMCP/).elements()).toHaveLength(0);
  });

  test("shows only the latest step while the assistant is still working", async () => {
    render(WidgetMessage, {
      message: {
        ...message(""),
        mcp_tool_calls: [
          {
            server_name: "TimeMCP",
            tool_name: "get_current_time",
            arguments: { timezone: "UTC" },
            tool_call_id: "c1",
            result_status: "completed"
          },
          {
            server_name: "TimeMCP",
            tool_name: "convert_time",
            arguments: { timezone: "Asia/Tokyo" },
            tool_call_id: "c2",
            result_status: "pending"
          }
        ]
      } as unknown as ConversationMessage,
      index: 0,
      isLast: true,
      isLoading: true
    });

    await expect.element(page.getByText("Convert time…")).toBeVisible();
    expect(page.getByText("UTC").elements()).toHaveLength(0);
    expect(page.getByRole("button", { name: /internal_tool_steps_count/ }).elements()).toHaveLength(
      0
    );
  });

  test("citations, the open source list and tool activity pass axe", async () => {
    render(WidgetMessage, {
      message: {
        ...message(`Bygglov kostar pengar <inref id="${FILE_ID.slice(0, 8)}"/>.`),
        tool_calls: [
          {
            server_name: "TimeMCP",
            tool_name: "get_current_time",
            arguments: { timezone: "Europe/Stockholm" },
            tool_call_id: "c1",
            result_status: "completed"
          },
          {
            server_name: "TimeMCP",
            tool_name: "get_current_time",
            arguments: { timezone: "Asia/Tokyo" },
            tool_call_id: "c2",
            result_status: "completed"
          }
        ]
      } as unknown as ConversationMessage,
      index: 0,
      isLast: true,
      isLoading: false
    });
    await page.getByRole("button", { name: /widget_sources_count_other/ }).click();
    await page.getByRole("button", { name: /Get current time/ }).click();
    expect(page.getByText("Asia/Tokyo").query()).toBeNull();
    await expect.element(page.getByText("Get current time", { exact: true })).toBeVisible();

    // A lone list item outside a page: the page-level rules (landmarks, h1,
    // list parent) are covered by the chat's axe test; this checks the
    // message's own markup.
    const result = await axe.run(document, {
      rules: {
        "color-contrast": { enabled: false },
        "landmark-one-main": { enabled: false },
        "page-has-heading-one": { enabled: false },
        region: { enabled: false },
        listitem: { enabled: false }
      }
    });
    expect(
      JSON.stringify(
        result.violations.map((v) => ({
          id: v.id,
          targets: v.nodes.map((n) => n.target.join(" "))
        }))
      )
    ).toBe("[]");
  });

  test("numbers the tool results an answer cites as sources after the knowledge", async () => {
    const tool = (
      id: string,
      uri: string,
      meta: Record<string, unknown> | null,
      content?: string
    ) => ({
      id,
      uri,
      meta,
      content: content ?? null,
      mime_type: "text/plain"
    });
    render(WidgetMessage, {
      message: {
        ...message(
          'Skatten betalas i april <inref id="c0ffee01"/> <inref id="c0ffee02"/>. ' +
            'Klockan är 14 <inref id="c0ffee03"/>. Källa <inref id="c0ffee05"/>.'
        ),
        mcp_tool_references: [
          // Two passages of one page cited side by side: one source, one marker.
          tool(
            "c0ffee01-0000-4000-8000-000000000001",
            "https://www.skatteverket.se/skatt#chunk-1",
            {
              title: "Skatteverket"
            }
          ),
          tool(
            "c0ffee02-0000-4000-8000-000000000002",
            "https://www.skatteverket.se/skatt#chunk-2",
            {
              title: "Skatteverket"
            }
          ),
          tool("c0ffee03-0000-4000-8000-000000000003", "time://now", { title: "Aktuell tid" }),
          tool("c0ffee04-0000-4000-8000-000000000004", "https://ociterad.example", {
            title: "Ociterad"
          }),
          // The older shape: raw passage, no metadata.
          tool("c0ffee05-0000-4000-8000-000000000005", "https://example.org/sida", null, "Utdrag")
        ]
      } as unknown as ConversationMessage,
      index: 0,
      isLast: true,
      isLoading: false
    });

    const citations = page.getByRole("link", { name: /widget_citation_label/ });
    await expect.element(citations.first()).toBeVisible();
    expect(citations.elements().map((citation) => citation.textContent)).toEqual(["3", "4", "5"]);

    const toggle = page.getByRole("button", { name: /widget_sources_count_other/ });
    await expect.element(toggle).toHaveTextContent('{"count":5}');
    await toggle.click();
    await expect
      .element(page.getByRole("link", { name: /Skatteverket/ }))
      .toHaveAttribute("href", "https://www.skatteverket.se/skatt#chunk-1");
    await expect.element(page.getByRole("link", { name: /example\.org/ })).toBeVisible();
    await expect.element(page.getByText("Aktuell tid")).toBeVisible();
    await expect.element(page.getByText("widget_source_tool")).toBeVisible();
    expect(page.getByText("Ociterad").elements()).toHaveLength(0);
    // Only the knowledge document can be looked up in Eneo by its id.
    expect(page.getByRole("button", { name: /widget_copy_reference_for/ }).elements()).toHaveLength(
      1
    );
  });

  test("lists knowledge the assistant searched like the rest of its knowledge", async () => {
    const writeText = vi.spyOn(navigator.clipboard, "writeText").mockResolvedValue();
    const passage = (id: string, document: string, meta: Record<string, unknown>) => ({
      id,
      uri: `eneo://info-blob/${document}#chunk-2`,
      mime_type: "text/plain",
      content: null,
      meta: { info_blob_id: document, ...meta }
    });
    render(WidgetMessage, {
      message: {
        ...message(
          'Bygglovet kostar enligt taxan <inref id="c0ffee01"/>, se avgifterna <inref id="c0ffee02"/>.'
        ),
        references: [],
        mcp_tool_references: [
          passage("c0ffee01-0000-4000-8000-000000000001", FILE_ID, {
            title: "Taxa plan- och bygglov.pdf"
          }),
          passage("c0ffee02-0000-4000-8000-000000000002", WEB_ID, {
            title: "Avgifter för bygglov",
            url: "https://sundsvall.se/bygglov/avgifter"
          })
        ]
      } as unknown as ConversationMessage,
      index: 0,
      isLast: true,
      isLoading: false
    });

    const citations = page.getByRole("link", { name: /widget_citation_label/ });
    await expect.element(citations.first()).toBeVisible();
    expect(citations.elements().map((citation) => citation.textContent)).toEqual(["1", "2"]);

    await page.getByRole("button", { name: /widget_sources_count_other/ }).click();
    await expect
      .element(page.getByRole("link", { name: /Avgifter för bygglov/ }))
      .toHaveAttribute("href", "https://sundsvall.se/bygglov/avgifter");
    expect(page.getByText("widget_source_tool").elements()).toHaveLength(0);
    await page.getByRole("button", { name: /widget_copy_reference_for/ }).click();
    expect(writeText).toHaveBeenCalledWith(
      `Taxa plan- och bygglov.pdf – ${location.origin}/documents/${FILE_ID}`
    );
  });

  test("an inline citation opens the list and focuses its source", async () => {
    renderMessage(`Bygglov kostar pengar <inref id="${FILE_ID.slice(0, 8)}"/>.`);

    const citation = page.getByRole("link", { name: /widget_citation_label/ });
    await expect.element(citation).toHaveTextContent("2");
    expect(page.getByRole("list").elements()).toHaveLength(0);

    await userEvent.click(citation);

    const entry = page.getByText("Taxa plan- och bygglov.pdf");
    await expect.element(entry).toBeVisible();
    expect(document.activeElement?.id).toBe("widget-source-0-1");
  });
});

test("visitors can expand a published specialist answer with independent source and activity settings", async () => {
  const turn = message("Samlat svar");
  turn.widget_specialist_answers = [
    {
      ordinal: 1,
      name: "Bibliotek",
      answer: "Öppet till 18.",
      sources: [{ title: "Öppettider", url: "https://example.org/hours" }],
      activity: ["Katalogsökning"]
    }
  ];
  render(WidgetMessage, {
    message: turn,
    index: 0,
    isLast: true,
    isLoading: true,
    showSpecialists: true,
    showSources: false,
    showActivity: true
  });
  const control = page.getByText(/widget_specialist_answer_by/);
  await expect.element(control).toBeVisible();
  await userEvent.click(control);
  await expect.element(page.getByText("Öppet till 18.")).toBeVisible();
  await expect.element(page.getByText("Katalogsökning")).toBeVisible();
  await expect.element(page.getByText("Öppettider")).not.toBeInTheDocument();
});
