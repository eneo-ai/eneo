// @vitest-environment jsdom
import { onlineManager } from "@tanstack/react-query";
import { act, cleanup, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { ChatPartner } from "@/lib/chat/types";
import { expectNoAxeViolations } from "@/test/axe";
import { renderInApp } from "@/test/render";
import { InsightsPanel } from "./insights-panel";

const spies = vi.hoisted(() => ({
  announce: vi.fn(),
  /** What POST answers: an immediate answer or an asynchronous job. */
  response: { answer: "De flesta frågor gäller LOU." } as
    Record<string, unknown> | Promise<Record<string, unknown>>,
  jobSignals: [] as (AbortSignal | undefined)[],
  /** The query of every statistics request. */
  statsQueries: [] as Record<string, unknown>[]
}));

vi.mock("@/lib/api/browser", () => ({
  browserApi: {
    GET: vi.fn(
      async (
        path: string,
        init?: { signal?: AbortSignal; params?: { query?: Record<string, unknown> } }
      ) => {
        if (path === "/api/v1/analysis/conversation-insights/jobs/{job_id}/") {
          spies.jobSignals.push(init?.signal);
          return { data: { status: "running" }, response: new Response() };
        }
        if (path === "/api/v1/analysis/conversation-insights/sessions/") {
          return {
            data: {
              items: [{ id: "s-1", name: "Direktupphandling" }],
              total_count: 1,
              next_cursor: null
            },
            response: new Response()
          };
        }
        spies.statsQueries.push(init?.params?.query ?? {});
        return {
          data: {
            total_conversations: 12,
            total_questions: 30,
            feedback: { positive: 7, negative: 2 }
          },
          response: new Response()
        };
      }
    ),
    POST: vi.fn(async () => ({ data: await spies.response, response: new Response() }))
  }
}));
vi.mock("@astryxdesign/core/hooks", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@astryxdesign/core/hooks")>()),
  useAnnounce: () => spies.announce
}));

afterEach(() => {
  cleanup();
  spies.announce.mockReset();
  spies.response = { answer: "De flesta frågor gäller LOU." };
  spies.jobSignals.length = 0;
  spies.statsQueries.length = 0;
});

const partner: ChatPartner & { type: "assistant" } = {
  type: "assistant",
  id: "assistant-1",
  name: "Upphandlingsassistenten",
  insightEnabled: true
};

function renderPanel() {
  return renderInApp(<InsightsPanel partner={partner} />);
}

function ask(question: string) {
  fireEvent.change(screen.getByRole("textbox", { name: /Fråga om insikter/ }), {
    target: { value: question }
  });
  fireEvent.click(screen.getByRole("button", { name: "Generera insikter" }));
}

async function chooseWeek() {
  fireEvent.click(screen.getByRole("button", { name: /Period/ }));
  fireEvent.click(await screen.findByRole("button", { name: "Senaste 7 dagarna" }));
}

describe("InsightsPanel", () => {
  it("shows an empty question at the field on submit, which takes focus", async () => {
    renderPanel();
    const question = screen.getByRole("textbox", { name: /Fråga om insikter/ });
    const generate = screen.getByRole("button", { name: "Generera insikter" });
    // Never disabled: a disabled button says nothing about what is missing.
    expect((generate as HTMLButtonElement).disabled).toBe(false);

    fireEvent.click(generate);

    expect(question.getAttribute("aria-invalid")).toBe("true");
    expect(screen.getAllByText("Detta fält är obligatoriskt").length).toBeGreaterThan(0);
    expect(document.activeElement).toBe(question);
    expect(spies.announce).not.toHaveBeenCalled();
  });

  it("shows the counts and announces the answer without reading it out", async () => {
    renderPanel();
    // Scoped to the statistics: the period picker's calendar also shows numbers.
    const stats = (await screen.findByText("Bra svar")).closest("dl")!;
    expect(within(stats).getByText("12")).toBeTruthy();
    expect(within(stats).getByText("30")).toBeTruthy();
    // How the answers were rated, each count named by its term.
    const good = within(stats).getByText("Bra svar").closest("div")!;
    expect(good.querySelector("dd")?.textContent).toBe("7");
    const bad = screen.getByText("Dåliga svar").closest("div")!;
    expect(bad.querySelector("dd")?.textContent).toBe("2");

    ask("Vad frågar folk om?");
    const answer = await screen.findByText("De flesta frågor gäller LOU.");
    expect(spies.announce).toHaveBeenCalledWith("Svaret är klart");
    // The answer is not inside a live region (that would read all of it).
    expect(answer.closest('[role="status"], [aria-live]')).toBeNull();
  });

  it("renders safe Markdown below the submitted question while the next draft changes", async () => {
    spies.response = {
      answer:
        "## Resultat\n\n**LOU** gäller. [Läs mer](https://example.com) [Osäker](javascript:alert(1)) <script>alert(1)</script>"
    };
    const { container } = renderPanel();
    ask("Vilka regler gäller?");
    fireEvent.change(screen.getByRole("textbox", { name: /Fråga om insikter/ }), {
      target: { value: "Nästa fråga" }
    });
    const heading = await screen.findByRole("heading", { name: "Resultat" });
    const result = screen.getByText("Vilka regler gäller?").parentElement!;
    expect(result.contains(heading)).toBe(true);
    expect(within(result as HTMLElement).getByText("Vilka regler gäller?")).toBeTruthy();
    expect(within(result as HTMLElement).queryByText("Nästa fråga")).toBeNull();
    expect(within(result).getByText("LOU")).toBeTruthy();
    expect(result.textContent).not.toContain("**LOU**");
    expect(within(result).getByRole("button", { name: "Läs mer" })).toBeTruthy();
    expect(within(result).queryByRole("button", { name: "Osäker" })).toBeNull();
    expect(container.querySelector('a[href^="javascript:"], script')).toBeNull();
  });

  it("stops polling an insight job when the view closes", async () => {
    spies.response = { job_id: "job-1", is_async: true };
    const view = renderPanel();
    ask("Vad frågar folk om?");
    await waitFor(() => expect(spies.jobSignals).toHaveLength(1));
    expect(screen.getByText("Tar fram insikter…")).toBeTruthy();

    view.unmount();
    expect(spies.jobSignals[0]?.aborted).toBe(true);
    await new Promise((resolve) => setTimeout(resolve, 50));
    expect(spies.jobSignals).toHaveLength(1);
    expect(spies.announce).not.toHaveBeenCalled();
  });

  it("has no axe violations", async () => {
    const { container } = renderPanel();
    await screen.findByText("Bra svar");
    ask("Vad frågar folk om?");
    await screen.findByText("De flesta frågor gäller LOU.");
    await expectNoAxeViolations(container);
  });

  it("covers the last 30 days and refetches for a preset period", async () => {
    vi.useFakeTimers({ toFake: ["Date"], now: new Date(2026, 9, 2, 12) });
    try {
      renderPanel();
      await screen.findByText("Bra svar");
      expect(spies.statsQueries[0]).toMatchObject({
        start_time: new Date("2026-09-03T00:00:00").toISOString(),
        end_time: new Date("2026-10-03T00:00:00").toISOString(),
        assistant_id: "assistant-1"
      });

      await chooseWeek();
      await waitFor(() =>
        expect(spies.statsQueries.at(-1)).toMatchObject({
          start_time: new Date("2026-09-26T00:00:00").toISOString(),
          end_time: new Date("2026-10-03T00:00:00").toISOString()
        })
      );
    } finally {
      vi.useRealTimers();
    }
  });

  it("takes an answer away with its period, and keeps its question", async () => {
    renderPanel();
    ask("Vad frågar folk om?");
    await screen.findByText("De flesta frågor gäller LOU.");

    await chooseWeek();

    await waitFor(() => expect(screen.queryByText("De flesta frågor gäller LOU.")).toBeNull());
    expect(screen.getByRole("textbox", { name: /Fråga om insikter/ })).toHaveProperty(
      "value",
      "Vad frågar folk om?"
    );

    ask("Vad frågar folk om?");
    await screen.findByText("De flesta frågor gäller LOU.");
    await chooseWeek();
    expect(screen.getByText("De flesta frågor gäller LOU.")).toBeTruthy();
  });

  it("leaves out an answer that comes when another period has been chosen", async () => {
    let answer!: (response: Record<string, unknown>) => void;
    spies.response = new Promise((resolve) => (answer = resolve));
    renderPanel();
    ask("Vad frågar folk om?");
    expect(await screen.findByText("Tar fram insikter…")).toBeTruthy();

    await chooseWeek();
    await waitFor(() => expect(screen.queryByText("Tar fram insikter…")).toBeNull());
    spies.response = { answer: "Den här veckan gäller de hyra." };
    ask("Vad frågar folk om?");
    await screen.findByText("Den här veckan gäller de hyra.");
    expect(spies.announce).toHaveBeenCalledExactlyOnceWith("Svaret är klart");

    answer({ answer: "De flesta frågor gäller LOU." });
    await new Promise((resolve) => setTimeout(resolve, 50));
    expect(screen.getByText("Den här veckan gäller de hyra.")).toBeTruthy();
    expect(screen.queryByText("De flesta frågor gäller LOU.")).toBeNull();
    expect(spies.announce).toHaveBeenCalledOnce();
  });

  it("does not send a question that was asked offline when another period has been chosen", async () => {
    const offline = Promise.reject(new TypeError("Failed to fetch"));
    offline.catch(() => {});
    spies.response = offline;
    onlineManager.setOnline(false);
    try {
      renderPanel();
      ask("Vad frågar folk om?");
      await chooseWeek();
    } finally {
      spies.response = { answer: "De flesta frågor gäller LOU." };
      act(() => onlineManager.setOnline(true));
    }

    // The statistics waited for the connection; the question did not.
    await screen.findByText("Bra svar");
    await new Promise((resolve) => setTimeout(resolve, 50));
    expect(screen.queryByText("De flesta frågor gäller LOU.")).toBeNull();
    expect(spies.announce).not.toHaveBeenCalledWith("Svaret är klart");
  });

  it("opens the period's conversations to explore", async () => {
    renderPanel();
    await screen.findByText("Bra svar");
    fireEvent.click(screen.getByRole("button", { name: "Utforska konversationer" }));
    const dialog = await screen.findByRole("dialog", { name: "Utforska konversationer" });
    expect(await within(dialog).findByRole("button", { name: /Direktupphandling/ })).toBeTruthy();
  });
});
