// @vitest-environment jsdom
import { cleanup, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { EneoUIMessage } from "@/lib/chat/types";
import { mapSessionMessages } from "@/lib/chat/map-session";
import { expectNoAxeViolations } from "@/test/axe";
import { renderInApp } from "@/test/render";
import { setViewport } from "@/test/setup-dom";
import { ChatMessage, PendingAnswer } from "./chat-message";

type Part = EneoUIMessage["parts"][number];

afterEach(cleanup);

const assistant = { id: "assistant-1", name: "Upphandlingsassistenten" };

const question: EneoUIMessage = {
  id: "q-1",
  role: "user",
  parts: [{ type: "text", text: "Jämför policyn mot LOU." }],
  metadata: {
    files: [
      {
        id: "file-1",
        name: "Upphandlingspolicy 2024.pdf",
        mimetype: "application/pdf",
        size: 188_416
      } as NonNullable<NonNullable<EneoUIMessage["metadata"]>["files"]>[number]
    ]
  }
};

const answer: EneoUIMessage = {
  id: "a-1",
  role: "assistant",
  metadata: {
    completionModel: { id: "m", name: "claude-haiku", nickname: "Claude Haiku 4.5" },
    createdAt: null
  },
  parts: [
    {
      type: "source-document",
      sourceId: "abcd1234-0000",
      mediaType: "text/plain",
      title: "LOU 19 kap."
    } as Part,
    {
      type: "text",
      text: [
        "## Sammanfattning",
        "",
        'Gränsen stämmer<inref id="abcd1234"/>.',
        "",
        "| Kommun | Avvikelse |",
        "| --- | --- |",
        "| Sundsvall | Hög |"
      ].join("\n"),
      state: "done"
    }
  ]
};

function renderMessages(ui: React.ReactNode) {
  return renderInApp(ui);
}

describe("ChatMessage", () => {
  it.each(["incomplete", "complete", null] as const)(
    "restores a saved answer with status %s without changing its text",
    (status) => {
      const [, saved] = mapSessionMessages([
        {
          id: "partial",
          question: "När är det öppet?",
          answer: "Biblioteket öppnar",
          answer_status: status,
          references: [],
          files: [],
          generated_files: [],
          tools: { assistants: [] }
        }
      ]);
      renderMessages(<ChatMessage message={saved!} assistant={assistant} />);
      expect(screen.getByText("Biblioteket öppnar")).not.toBeNull();
      const notice = screen.queryByText("Svaret avbröts och kan vara ofullständigt.");
      expect(Boolean(notice)).toBe(status === "incomplete");
    }
  );

  it("keeps a document preview button when a heading uses its internal link ID", () => {
    const file = { id: "file-1", name: "Plan.pdf", mimetype: "application/pdf", size: 33 };
    const message: EneoUIMessage = {
      ...answer,
      parts: [{ type: "text", text: '<h3 id="eneo-doc-0">Planering</h3>\n\nLäs Plan.pdf här.' }]
    };
    renderMessages(
      <ChatMessage
        message={message}
        assistant={assistant}
        documents={[{ latest: file, versions: [file] }]}
      />
    );
    expect(screen.getByRole("button", { name: /Förhandsgranska Plan.pdf/ }).textContent).toBe(
      "Plan.pdf"
    );
  });

  it("keeps an inline citation button when a heading uses its internal link ID", () => {
    const message: EneoUIMessage = {
      ...answer,
      parts: [
        ...answer.parts.filter((part) => part.type === "source-document"),
        {
          type: "text",
          text: `<h3 id="${answer.id}-cite-1">Lagstöd</h3>\n\nSe lagen<inref id="abcd1234"/>.`
        }
      ]
    };
    const open = vi.fn();
    renderMessages(<ChatMessage message={message} assistant={assistant} onActivityToggle={open} />);
    const paragraph = screen.getByText(/Se lagen/).closest("p")!;
    const chip = within(paragraph).getByRole("button", { name: /Källa 1/ });
    fireEvent.click(chip);
    expect(open).toHaveBeenCalledWith(chip, { tab: "sources", source: 0 });
  });

  it("shows no part of a citation that the answer was stopped in", () => {
    const message: EneoUIMessage = {
      ...answer,
      parts: [{ type: "text", text: 'Se lagen <inref id="abcd' }]
    };
    renderMessages(<ChatMessage message={message} assistant={assistant} />);
    expect(screen.getByText(/Se lagen/).textContent?.trim()).toBe("Se lagen");
  });

  it.each([false, true])(
    "keeps the text after a citation that is never finished (streaming: %s)",
    (isStreaming) => {
      const text = 'Ansök <inref id="abcd1234"/\n\nSista dagen är **31 mars**.';
      const message: EneoUIMessage = { ...answer, parts: [{ type: "text", text }] };
      const { container } = renderMessages(
        <ChatMessage message={message} assistant={assistant} isStreaming={isStreaming} />
      );
      expect(container.textContent).toContain("Sista dagen är 31 mars.");
    }
  );

  it("keeps authored fragments, HTML attributes, links and code separate from answer controls", () => {
    const file = { id: "file-1", name: "Plan.pdf", mimetype: "application/pdf", size: 33 };
    const text = [
      "[Rubrik](#eneo-doc-0) [Källtext](#a-1-cite-1) [Prefix](#user-content-eneo-doc-0)",
      '<a href="#eneo-doc-0" data-answer-control="#eneo-doc-0">Ankare</a>',
      "[Plan.pdf](https://example.com/doc) och `Plan.pdf`",
      "<pre>Plan.pdf</pre>"
    ].join("\n\n");
    const message = {
      ...answer,
      parts: answer.parts.map((part) => (part.type === "text" ? { ...part, text } : part))
    };
    renderMessages(
      <ChatMessage
        message={message}
        assistant={assistant}
        documents={[{ latest: file, versions: [file] }]}
      />
    );
    for (const [name, href] of [
      ["Rubrik", "#eneo-doc-0"],
      ["Källtext", "#a-1-cite-1"],
      ["Prefix", "#user-content-eneo-doc-0"],
      ["Ankare", "#eneo-doc-0"],
      ["Plan.pdf", "https://example.com/doc"]
    ] as const) {
      expect(screen.getByRole("link", { name }).getAttribute("href")).toBe(href);
    }
    expect(screen.queryByRole("button", { name: /Förhandsgranska Plan/ })).toBeNull();
  });

  it("links to a heading in an earlier text part of the same answer", () => {
    const message: EneoUIMessage = {
      ...answer,
      parts: [
        { type: "text", text: '<h3 id="budget">Budget</h3>', state: "done" },
        { type: "reasoning", text: "Kontrollera summan.", state: "done" },
        { type: "text", text: "[Se budget](#budget)", state: "done" }
      ]
    };
    renderMessages(<ChatMessage message={message} assistant={assistant} />);
    const heading = screen.getByRole("heading", { name: "Budget" });
    const link = screen.getByRole("link", { name: "Se budget" });
    expect(heading.id).toBeTruthy();
    expect(link.getAttribute("href")).toBe(`#${heading.id}`);
  });

  it("only retargets local fragments with a sanitized id in this answer", () => {
    const other: EneoUIMessage = {
      ...answer,
      id: "another-answer",
      parts: [{ type: "text", text: '<h3 id="unrelated">Annat svar</h3>' }]
    };
    const message: EneoUIMessage = {
      ...answer,
      parts: [
        { type: "text", text: '<h3 id="räkning">Räkning</h3>' },
        {
          type: "text",
          text: [
            "[Belopp](#r%C3%A4kning)",
            "[Redan rätt](#user-content-r%C3%A4kning)",
            "[Externt](https://example.com/#r%C3%A4kning)",
            "[Sidan](#main-content)",
            "[Annat](#unrelated)",
            "[Felaktigt](#%AA)"
          ].join("\n\n")
        }
      ]
    };
    renderMessages(
      <>
        <ChatMessage message={other} assistant={assistant} />
        <ChatMessage message={message} assistant={assistant} />
      </>
    );
    expect(screen.getByRole("heading", { name: "Räkning" }).id).toBe("user-content-räkning");
    for (const [name, href] of [
      ["Belopp", "#user-content-r%C3%A4kning"],
      ["Redan rätt", "#user-content-r%C3%A4kning"],
      ["Externt", "https://example.com/#r%C3%A4kning"],
      ["Sidan", "#main-content"],
      ["Annat", "#unrelated"],
      ["Felaktigt", "#%AA"]
    ] as const) {
      expect(screen.getByRole("link", { name }).getAttribute("href")).toBe(href);
    }
  });

  it("updates a forward link as its target appears and disappears during streaming", async () => {
    function turn(text: string) {
      const message: EneoUIMessage = {
        ...answer,
        parts: [
          { type: "text", text: "[Hoppa](#cost)", state: "done" },
          { type: "text", text, state: "streaming" }
        ]
      };
      return <ChatMessage message={message} assistant={assistant} isStreaming />;
    }
    const { rerender } = renderMessages(turn("Pågår"));
    const href = () => screen.getByRole("link", { name: "Hoppa" }).getAttribute("href");
    expect(href()).toBe("#cost");
    rerender(turn('<h3 id="cost">Kostnad</h3>'));
    await waitFor(() => expect(href()).toBe("#user-content-cost"));
    rerender(turn('<h3 id="other">Nytt avsnitt</h3>'));
    await waitFor(() => expect(href()).toBe("#cost"));
  });

  it("shows imported document properties in the inline citation preview", async () => {
    const message = {
      ...answer,
      parts: answer.parts.map((part) =>
        part.type === "source-document"
          ? {
              ...part,
              providerMetadata: {
                eneo: {
                  source_metadata: [
                    { name: "Department", label: "Avdelning", kind: "text", value: "Äldreomsorg" }
                  ]
                }
              }
            }
          : part
      )
    };
    renderMessages(
      <ChatMessage message={message} assistant={assistant} onActivityToggle={() => {}} />
    );
    const paragraph = screen.getByText(/Gränsen stämmer/).closest("p")!;
    const citation = within(paragraph).getByRole("button", { name: "Källa 1: LOU 19 kap." });
    fireEvent.focus(citation);
    expect(await screen.findByText("Äldreomsorg")).toBeTruthy();
  });

  it("opens each recorded consultation, including a follow-up to the same specialist, with its own sources", async () => {
    const step = {
      id: "first",
      assistant_id: "it",
      assistant_name: "IT-drift",
      ordinal: 1,
      question: "Hur många datorer?",
      answer: 'Tolv datorer.<inref id="abcd1234"/>',
      status: "complete" as const,
      references: [
        {
          id: "abcd1234-0000",
          tool_call_id: "reused",
          uri: "https://example.org/inventering",
          meta: { sourceType: "web-search", title: "Inventering" }
        }
      ]
    };
    const tools = ["first-result", "second-result"].map((step_id) => ({
      step_id,
      server_name: "IT",
      tool_name: "check",
      tool_call_id: "reused"
    }));
    const [, saved] = mapSessionMessages([
      {
        id: "parent",
        question: "Är vi redo?",
        answer: "Piloten kan starta.",
        references: [],
        files: [],
        generated_files: [],
        tools: { assistants: [] },
        consultations: [
          { ...step, tool_calls: tools },
          {
            ...step,
            id: "follow",
            ordinal: 2,
            question: "Var hämtas de?",
            answer: "Skåp B4.",
            references: []
          },
          {
            ...step,
            id: "interrupt",
            question: "Vilket avtal gäller?",
            references: [],
            ordinal: 3,
            assistant_id: "inkop",
            assistant_name: "Inköp",
            status: "awaiting_approval",
            answer: "",
            approval_id: "expired",
            awaiting_tool_call_ids: ["call"],
            tool_calls: [
              {
                step_id: "stable-step",
                tool_call_id: "call",
                tool_name: "check",
                server_name: "Inköp",
                result_status: "pending"
              }
            ]
          }
        ]
      }
    ]);
    const { container } = renderMessages(<ChatMessage message={saved!} assistant={assistant} />);
    const trace = screen.getByRole("button", { name: /Visa steg.*assistenter: 2.*frågor: 3/ });
    expect(trace.getAttribute("aria-expanded")).toBe("false");
    fireEvent.click(trace);
    fireEvent.click(screen.getByRole("button", { name: /1\. IT-drift.*Klar/ }));
    fireEvent.click(screen.getByRole("button", { name: /2\. IT-drift.*Klar/ }));
    expect(screen.getByText("Hur många datorer?")).toBeTruthy();
    expect(screen.getByText("Skåp B4.")).toBeTruthy();
    const citation = screen.getByRole("button", { name: /Källa 1: Inventering/i });
    fireEvent.click(citation);
    expect(document.activeElement?.textContent).toContain("Inventering");
    expect(document.activeElement?.tagName).toBe("LI");
    // Both provider calls have the same ID. The source belongs to the reply only.
    const calls = screen.getByRole("group", { name: "Verktyg" });
    expect(within(calls).queryByText("Inventering")).toBeNull();
    expect(screen.getByRole("button", { name: /3\. Inköp.*Ofullständigt/ })).toBeTruthy();
    expect(screen.queryByRole("button", { name: /godkänn|approve/i })).toBeNull();
    await expectNoAxeViolations(container);
  });

  it("announces the active specialist without changing the disclosure's accessible name", () => {
    const live: EneoUIMessage = {
      id: "live",
      role: "assistant",
      parts: [
        {
          type: "data-consultation",
          id: "step",
          data: {
            id: "step",
            ordinal: 1,
            assistant_id: "it",
            assistant_name: "IT-drift",
            question: "Är datorerna klara?",
            answer: "",
            status: "running"
          }
        }
      ]
    };
    renderMessages(<ChatMessage message={live} assistant={assistant} isStreaming />);
    const toggle = screen.getByRole("button", { name: "Visa steg · assistenter: 1 · frågor: 1" });
    const status = screen.getByText(/IT-drift · Arbetar/);
    expect(status.closest('[role="status"]')).toBeTruthy();
    expect(toggle.contains(status)).toBe(false);
  });

  it("shows who actually answered a saved group message when its author differs from the chat assistant", () => {
    const [, saved] = mapSessionMessages([
      {
        question: "När samlas vi?",
        answer: "På måndag.",
        files: [],
        references: [],
        generated_files: [],
        tools: { assistants: [{ id: "specialist", handle: "Drift" }] }
      }
    ]);
    renderMessages(<ChatMessage assistant={assistant} message={saved!} />);
    expect(screen.getByText("@Drift")).toBeTruthy();
  });

  it("sets answers in the app's sans with a reading line height (the serif voice stays one token away)", () => {
    const { container } = renderMessages(<ChatMessage message={answer} assistant={assistant} />);
    expect(container.querySelector(".font-sans.leading-\\[1\\.7\\]")).toBeTruthy();
    expect(container.querySelector(".font-voice")).toBeNull();
  });

  it("identifies the user's question and shows its attachment as a file token", () => {
    renderMessages(<ChatMessage message={question} assistant={assistant} />);
    const article = screen.getByRole("article", { name: "Ditt meddelande" });
    expect(within(article).getByText("Jämför policyn mot LOU.")).toBeTruthy();
    const file = within(article).getByRole("button", { name: /Upphandlingspolicy 2024\.pdf/ });
    expect(file.textContent).toContain("184 kB");
  });

  it("renders an answer: named by its sender, with model, activity pill, table and citation", () => {
    const onActivityToggle = vi.fn();
    renderMessages(
      <ChatMessage message={answer} assistant={assistant} onActivityToggle={onActivityToggle} />
    );
    const article = screen.getByRole("article", {
      name: /svar från upphandlingsassistenten/i
    });
    expect(within(article).getByText("Claude Haiku 4.5")).toBeTruthy();
    expect(article.querySelector("table")).not.toBeNull();
    expect(within(article).getByRole("heading", { level: 3, name: "Sammanfattning" })).toBeTruthy();

    // The inline citation (the source list under the answer is named alike).
    const text = within(article)
      .getByText(/Gränsen stämmer/)
      .closest("p")!;
    const citation = within(text).getByRole("button", { name: "Källa 1: LOU 19 kap." });
    fireEvent.click(citation);
    expect(onActivityToggle).toHaveBeenCalledWith(citation, { tab: "sources", source: 0 });

    const pill = within(article).getByRole("button", { name: /aktivitet: .*1 källa/i });
    fireEvent.click(pill);
    expect(onActivityToggle).toHaveBeenLastCalledWith(pill);
  });

  it("numbers only cited MCP excerpts when several share one document title", () => {
    const onActivityToggle = vi.fn();
    const blobId = "11111111-1111-1111-1111-111111111111";
    const references = [0, 1, 2].map((chunk) => ({
      id: `${String(chunk + 1).repeat(8)}-aaaa-4aaa-8aaa-aaaaaaaaaaaa`,
      uri: `eneo://info-blob/${blobId}#chunk-${chunk}`,
      mime_type: "text/plain",
      content: `Excerpt ${chunk}`,
      meta: { title: "kaffe_tips", info_blob_id: blobId }
    }));
    const message: EneoUIMessage = {
      id: "coffee-answer",
      role: "assistant",
      parts: [
        { type: "data-mcp-tool-references", data: { mcp_tool_references: references } },
        {
          type: "text",
          text: 'Smak<inref id="11111111"/>. Rostning<inref id="33333333"/>.',
          state: "done"
        }
      ]
    };

    renderMessages(
      <ChatMessage message={message} assistant={assistant} onActivityToggle={onActivityToggle} />
    );
    const text = screen.getByText(/Smak/).closest("p")!;
    const citations = within(text).getAllByRole("button", { name: /^Källa [12]: kaffe_tips/ });
    expect(citations.map((citation) => citation.textContent)).toEqual(["1", "2"]);
    expect(citations.map((citation) => citation.getAttribute("aria-label"))).toEqual([
      "Källa 1: kaffe_tips · Utdrag 1",
      "Källa 2: kaffe_tips · Utdrag 3"
    ]);
    expect(screen.getByRole("button", { name: /aktivitet: .*2 källor/i })).toBeTruthy();
    fireEvent.click(citations[1]!);
    expect(onActivityToggle).toHaveBeenCalledWith(citations[1], {
      tab: "sources",
      source: 1
    });
  });

  it("opens the activity from the more menu, even when it is already open", async () => {
    const onActivityToggle = vi.fn();
    renderMessages(
      <ChatMessage
        message={answer}
        assistant={assistant}
        activityExpanded
        onActivityToggle={onActivityToggle}
      />
    );
    const more = screen.getByRole("button", { name: "Fler åtgärder" });
    fireEvent.click(more);
    const menu = document.getElementById(more.getAttribute("aria-controls") ?? "")!;
    fireEvent.click(within(menu).getByRole("menuitem", { name: "Visa aktivitet" }));
    // With a tab the panel opens or switches; without one the pill's toggle would close it.
    expect(onActivityToggle).toHaveBeenCalledWith(more, { tab: "steps" });
  });

  it("opens the more menu as wide as its longest label, centred on its button, on a phone and with a mouse", () => {
    for (const size of ["phone", "desktop"] as const) {
      setViewport(size);
      renderMessages(
        <ChatMessage message={answer} assistant={assistant} onActivityToggle={vi.fn()} canDebug />
      );
      const more = screen.getByRole("button", { name: "Fler åtgärder" });
      fireEvent.click(more);
      const menu = document.getElementById(more.getAttribute("aria-controls") ?? "")!;
      // MoreMenu puts its className on the menu, not on its button: a size
      // meant for the button made the menu a 44 px square showing "K…".
      expect(
        menu.className.split(/\s+/).filter((name) => /(^|:)(size|w|h|max-w|max-h)-/.test(name))
      ).toEqual([]);
      // Start-aligned, a button near the right edge left the menu only the
      // space to its right; centred, it slides along the row to fit. Astryx
      // writes a layer's place as self-alignment: below its button, centred on it.
      const layer = menu.closest<HTMLElement>("[popover]")!;
      expect({
        block: layer.style.getPropertyValue("align-self"),
        inline: layer.style.getPropertyValue("justify-self")
      }).toEqual({ block: "self-start", inline: "anchor-center" });
      const labels = within(menu)
        .getAllByRole("menuitem")
        .map((item) => item.textContent);
      expect(labels).toEqual([
        "Kopiera som formaterad text",
        "Kopiera som markdown",
        "Visa aktivitet",
        "Felsök"
      ]);
      cleanup();
    }
  });

  it("lists the answer's sources under it, numbered, each opening its source (decision 6)", async () => {
    const onActivityToggle = vi.fn();
    const { container } = renderMessages(
      <ChatMessage message={answer} assistant={assistant} onActivityToggle={onActivityToggle} />
    );
    const list = screen.getByRole("list", { name: "Källor" });
    const row = within(list).getByRole("button", { name: "Källa 1: LOU 19 kap." });
    fireEvent.click(row);
    expect(onActivityToggle).toHaveBeenCalledWith(expect.any(HTMLElement), {
      tab: "sources",
      source: 0
    });
    await expectNoAxeViolations(container);
  });

  it("says what each answer action does on touch (decision 7)", () => {
    setViewport("phone");
    renderMessages(
      <ChatMessage
        message={{ ...answer, metadata: { ...answer.metadata, createdAt: null } }}
        assistant={assistant}
        feedback={{ value: null, onChange: vi.fn() }}
      />
    );
    // Words, not icons; each named as before ("Kopiera" shown, "Kopiera svaret" read).
    const copy = screen.getByRole("button", { name: "Kopiera svaret" });
    expect(copy.textContent).toBe("Kopiera");
    for (const name of ["Kopiera svaret", "Bra svar", "Dåligt svar"]) {
      const button = screen.getByRole("button", { name });
      expect(button.querySelector("svg")).toBeNull();
      expect(button.textContent).toContain(name === "Kopiera svaret" ? "Kopiera" : name);
    }
  });

  it("offers copy and more actions; thumbs where the answer can be rated", () => {
    const onChange = vi.fn();
    const { rerender } = renderMessages(<ChatMessage message={answer} assistant={assistant} />);
    expect(screen.getByRole("button", { name: "Kopiera svaret" })).toBeTruthy();
    expect(screen.getByRole("button", { name: "Fler åtgärder" })).toBeTruthy();
    expect(screen.queryByRole("group", { name: "Betygsätt svaret" })).toBeNull();

    rerender(
      <ChatMessage message={answer} assistant={assistant} feedback={{ value: 1, onChange }} />
    );
    const rating = screen.getByRole("group", { name: "Betygsätt svaret" });
    const good = within(rating).getByRole("button", { name: "Bra svar" });
    expect(good.getAttribute("aria-pressed")).toBe("true");
    const bad = within(rating).getByRole("button", { name: "Dåligt svar" });
    expect(bad.getAttribute("aria-pressed")).toBe("false");
    fireEvent.click(bad);
    expect(onChange).toHaveBeenLastCalledWith(-1);
    // Pressing the chosen thumb again clears the rating.
    fireEvent.click(good);
    expect(onChange).toHaveBeenLastCalledWith(null);
  });

  it("shows skeleton lines, not actions, while an answer streams", () => {
    const streaming: EneoUIMessage = { id: "a-2", role: "assistant", parts: [] };
    const { container } = renderMessages(
      <ChatMessage message={streaming} assistant={assistant} isStreaming />
    );
    expect(container.querySelectorAll('[aria-hidden="true"] .astryx-skeleton')).toHaveLength(3);
    expect(screen.getByText("Assistenten tänker…")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Kopiera svaret" })).toBeNull();
  });

  it("has no axe violations for a question, an answer and a pending answer", async () => {
    const { container } = renderMessages(
      <div role="log" aria-label="Konversation">
        <ChatMessage message={question} assistant={assistant} />
        <ChatMessage
          message={answer}
          assistant={assistant}
          feedback={{ value: -1, onChange: vi.fn() }}
        />
        <PendingAnswer assistant={assistant} />
      </div>
    );
    await expectNoAxeViolations(container);
  });
});

describe("ChatMessage debug action", () => {
  it("offers Felsök in the answer's menu only to viewers who may debug", () => {
    const onActivityToggle = vi.fn();
    const { rerender } = renderMessages(
      <ChatMessage message={answer} assistant={assistant} onActivityToggle={onActivityToggle} />
    );
    fireEvent.click(screen.getByRole("button", { name: "Fler åtgärder" }));
    expect(screen.queryByRole("menuitem", { name: "Felsök" })).toBeNull();
    fireEvent.keyDown(document.activeElement ?? document.body, { key: "Escape" });

    rerender(
      <ChatMessage
        message={answer}
        assistant={assistant}
        onActivityToggle={onActivityToggle}
        canDebug
      />
    );
    const more = screen.getByRole("button", { name: "Fler åtgärder" });
    fireEvent.click(more);
    fireEvent.click(screen.getByRole("menuitem", { name: "Felsök" }));
    // Opens the panel's Felsök tab; the panel returns focus to the menu button.
    expect(onActivityToggle).toHaveBeenCalledWith(more, { tab: "debug" });
  });
});
