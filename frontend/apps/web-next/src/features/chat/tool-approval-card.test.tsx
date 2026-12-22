// @vitest-environment jsdom
import { cleanup, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { ToolApprovalData } from "@/lib/chat/types";
import messages from "@/lib/i18n/messages/sv.json";
import { expectNoAxeViolations } from "@/test/axe";
import { renderInApp } from "@/test/render";
import { setViewport } from "@/test/setup-dom";
import { ToolApprovalCard } from "./message-parts";
import {
  ToolApprovalsContext,
  ToolDecisionBar,
  useToolApprovalState,
  type PublicationCheck
} from "./tool-approvals";

const api = vi.hoisted(() => ({
  POST: vi.fn(async () => ({ data: {}, response: new Response() }))
}));
vi.mock("@/lib/api/browser", () => ({ browserApi: api }));

afterEach(() => {
  cleanup();
  api.POST.mockClear();
});

const lookup = { server_name: "lou", tool_name: "troskelvarden", tool_call_id: "call-1" };
const register = { server_name: "diarium", tool_name: "sok_arende", tool_call_id: "call-2" };

/** A call on Eneo's own flows server (the flow chat's), waiting for approval. */
function flowsCall(id: string, tool: string, args: Record<string, unknown>) {
  return {
    server_name: "flows",
    tool_name: tool,
    tool_call_id: id,
    is_internal: true,
    arguments: args
  };
}

function renderCard(data: ToolApprovalData) {
  return renderInApp(<ToolApprovalCard data={data} />);
}

/** The approve-tools request bodies sent so far. */
function decisionsSent() {
  return api.POST.mock.calls.map((call) => (call as unknown[])[1]);
}

function PublicationRequest({
  data,
  check,
  phone = false
}: {
  data: ToolApprovalData;
  check: PublicationCheck;
  phone?: boolean;
}) {
  const approvals = useToolApprovalState();
  return (
    <ToolApprovalsContext value={{ ...approvals, publication: { id: data.approval_id, check } }}>
      {phone ? (
        <ToolDecisionBar data={data} assistantName="Flödesassistenten" />
      ) : (
        <ToolApprovalCard data={data} />
      )}
    </ToolApprovalsContext>
  );
}

describe("flow publication approval", () => {
  const publish = flowsCall("publish", "publish_flow", { expected_revision: 0 });
  const request: ToolApprovalData = {
    approval_id: "approval",
    status: "pending",
    tools: [publish]
  };

  it("rechecks the local draft at click time and never silently approves a later save", async () => {
    let blocked = false;
    const check = vi.fn(() => (blocked ? { message: "Spara först" } : undefined));
    renderInApp(<PublicationRequest data={request} check={check} />);
    expect(screen.getByText("Utkastets revision: 0")).toBeTruthy();
    const button = screen.getByRole("button", { name: "Publicera flödet" });
    blocked = true;
    fireEvent.click(button);
    expect(check).toHaveBeenLastCalledWith(0);
    expect(api.POST).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Avvisa: Publicera flödet" }));
    await waitFor(() => expect(decisionsSent()).toHaveLength(1));
    expect(decisionsSent()[0]).toMatchObject({
      body: [{ approved: false, tool_call_id: "publish" }]
    });
  });

  it("only lets the current workspace approve a publish request", () => {
    renderCard(request);
    expect(screen.queryByRole("button", { name: /Godkänn|^Publicera/ })).toBeNull();
    expect(screen.getByText(messages.flows_publish_unavailable)).toBeTruthy();
    expect(screen.getByRole("button", { name: /Avvisa/ })).toBeTruthy();
  });

  it("keeps keyboard focus on the reason if publication becomes unavailable", () => {
    const view = renderInApp(<PublicationRequest data={request} check={() => undefined} />);
    screen.getByRole("button", { name: "Publicera flödet" }).focus();
    view.rerender(
      <PublicationRequest data={request} check={() => ({ message: "Utkastet har ändrats." })} />
    );
    const reason = screen.getByText("Utkastet har ändrats.");
    expect(reason.getAttribute("role")).toBe("status");
    expect(document.activeElement).toBe(reason);
    expect(api.POST).not.toHaveBeenCalled();
  });

  it("asks for decisions on the other calls before publishing on a phone", async () => {
    setViewport("phone");
    renderInApp(
      <PublicationRequest
        phone
        data={{ ...request, tools: [publish, lookup] }}
        check={() => undefined}
      />
    );
    expect(screen.queryByRole("button", { name: /Godkänn alla/ })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Granska 2 verktyg" }));
    const sheet = within(await screen.findByRole("dialog"));
    expect(sheet.queryByRole("button", { name: /Godkänn alla|^Publicera/ })).toBeNull();
    fireEvent.click(sheet.getByRole("button", { name: "Avvisa lou/troskelvarden" }));
    const publishAction = await sheet.findByRole("button", { name: "Publicera flödet" });
    publishAction.focus();
    fireEvent.keyDown(publishAction, { key: "Escape" });
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    const bar = screen.getByRole("region", { name: "Publicera det sparade utkastet?" });
    await waitFor(() => expect(bar.contains(document.activeElement)).toBe(true));
    fireEvent.click(within(bar).getByRole("button", { name: "Publicera flödet" }));
    await waitFor(() => expect(decisionsSent()).toHaveLength(2));
    expect(decisionsSent().map((d) => (d as { body: unknown }).body)).toEqual([
      [{ approved: false, tool_call_id: "call-1" }],
      [{ approved: true, tool_call_id: "publish" }]
    ]);
  });
});

describe("ToolApprovalCard", () => {
  it("names each decision after its tool and records the decision", async () => {
    renderCard({ approval_id: "approval-1", status: "pending", tools: [lookup] });
    const card = screen.getByRole("region", { name: "Väntar på godkännande" });

    // The visible text stays short; the accessible name says which tool.
    const approve = within(card).getByRole("button", { name: "Godkänn lou/troskelvarden" });
    expect(approve.textContent).toBe("Godkänn");
    expect(within(card).getByRole("button", { name: "Avvisa lou/troskelvarden" })).toBeTruthy();
    // One tool: no "all" actions.
    expect(within(card).queryByRole("button", { name: /alla/ })).toBeNull();

    fireEvent.click(approve);
    await waitFor(() => expect(within(card).getByText("Godkänt")).toBeTruthy());
    expect(decisionsSent()).toEqual([
      {
        params: { query: { approval_id: "approval-1" } },
        body: [{ tool_call_id: "call-1", approved: true }]
      }
    ]);
    expect(screen.getByRole("region", { name: "Verktygsgodkännande" })).toBeTruthy();
    expect(within(card).queryByRole("button")).toBeNull();
  });

  it("tells several pending tools apart and denies them all at once", async () => {
    renderCard({ approval_id: "approval-2", status: "pending", tools: [lookup, register] });
    expect(screen.getByRole("button", { name: "Godkänn lou/troskelvarden" })).toBeTruthy();
    expect(screen.getByRole("button", { name: "Godkänn diarium/sok_arende" })).toBeTruthy();
    expect(screen.getByRole("button", { name: "Godkänn alla (2)" })).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: "Avvisa alla" }));
    await waitFor(() => expect(screen.getAllByText("Nekat")).toHaveLength(2));
    expect(decisionsSent()).toEqual([
      {
        params: { query: { approval_id: "approval-2" } },
        body: [
          { tool_call_id: "call-1", approved: false },
          { tool_call_id: "call-2", approved: false }
        ]
      }
    ]);
  });

  it("denies one tool and keeps asking about the other", async () => {
    renderCard({ approval_id: "approval-3", status: "pending", tools: [lookup, register] });
    fireEvent.click(screen.getByRole("button", { name: "Avvisa diarium/sok_arende" }));
    await waitFor(() => expect(screen.getByText("Nekat")).toBeTruthy());
    expect(screen.getByRole("button", { name: "Godkänn lou/troskelvarden" })).toBeTruthy();
    // A single tool is left, so the "all" actions go away.
    expect(screen.queryByRole("button", { name: "Avvisa alla" })).toBeNull();
  });

  it("keeps focus on a busy Godkänn and sends one decision", async () => {
    api.POST.mockReturnValueOnce(new Promise(() => {}));
    renderCard({ approval_id: "approval-1", status: "pending", tools: [lookup, register] });
    const approve = screen.getByRole("button", { name: "Godkänn lou/troskelvarden" });
    approve.focus();

    fireEvent.click(approve);

    await waitFor(() => expect(approve.getAttribute("aria-busy")).toBe("true"));
    expect(approve.hasAttribute("disabled")).toBe(false);
    expect(document.activeElement).toBe(approve);
    fireEvent.click(approve);
    fireEvent.click(screen.getByRole("button", { name: "Avvisa alla" }));
    expect(api.POST).toHaveBeenCalledTimes(1);
  });

  it("shows a decision that arrived with the stream, without actions", () => {
    // Decided elsewhere (another tab, or an earlier turn): the decided
    // data-tool-approval part names each tool's outcome.
    renderCard({
      approval_id: "a1",
      status: "approved",
      tools: [
        { ...lookup, approved: true },
        { ...register, approved: false }
      ]
    });

    expect(screen.getByRole("heading", { name: "Verktygsgodkännande" })).toBeTruthy();
    expect(screen.queryAllByRole("button")).toEqual([]);
    expect(screen.getByText("Godkänt")).toBeTruthy();
    expect(screen.getByText("Nekat")).toBeTruthy();
  });

  it("shows tools that timed out as denied, without actions", () => {
    renderCard({ approval_id: "approval-4", status: "timeout_denied", tools: [lookup, register] });
    const card = screen.getByRole("region", { name: "Verktygsgodkännande" });
    expect(within(card).getAllByText("Avvisad, tiden gick ut")).toHaveLength(2);
    expect(within(card).queryByRole("button")).toBeNull();
  });

  it("shows each tool by its title and what it will be given (decision 12)", async () => {
    renderCard({
      approval_id: "a-4",
      status: "pending",
      tools: [
        {
          ...register,
          title: "Sök ärende i diariet",
          arguments: { arendenummer: "BN 2026-0412", falt: ["status", "handlingar"] }
        }
      ]
    });
    const card = screen.getByRole("region", { name: "Väntar på godkännande" });
    expect(within(card).getByText("Sök ärende i diariet")).toBeTruthy();
    expect(within(card).getByText("diarium/sok_arende")).toBeTruthy();
    // Scalars in one line; everything, objects too, behind "Visa alla argument".
    expect(within(card).getByText("arendenummer: BN 2026-0412")).toBeTruthy();
    fireEvent.click(within(card).getByRole("button", { name: "Visa alla argument" }));
    await waitFor(() => expect(within(card).getByText(/"handlingar"/)).toBeTruthy());
    expect(within(card).getByRole("button", { name: "Godkänn Sök ärende i diariet" })).toBeTruthy();
  });

  it("names a call of Eneo's own flows server by what it will do, without its ids", () => {
    renderCard({
      approval_id: "a-run",
      status: "pending",
      tools: [
        flowsCall("call-1", "run_flow", {
          expected_flow_version: 3,
          idempotency_key: "run-key-1",
          inputs: { text: "Hej" }
        })
      ]
    });
    const card = screen.getByRole("region", { name: "Väntar på godkännande" });
    expect(within(card).getByText("Starta en körning av flödet").className).not.toContain(
      "font-mono"
    );
    expect(
      within(card).getByRole("button", { name: "Godkänn: Starta en körning av flödet" })
    ).toBeTruthy();
    expect(
      within(card).getByRole("button", { name: "Avvisa: Starta en körning av flödet" })
    ).toBeTruthy();
    expect(within(card).getByText(/Version 3/)).toBeTruthy();
    const details = within(card).getByRole("button", {
      name: "Visa indata och detaljer",
      expanded: false
    });
    expect(within(card).queryByText(/run_flow|idempotency_key/)).toBeNull();
    fireEvent.click(details);
    expect(details.getAttribute("aria-expanded")).toBe("true");
    expect(within(card).getByText("Indata till flödet")).toBeTruthy();
    const text = within(card).getByText("Hej");
    const key = within(card).getByText("run-key-1");
    expect(text.compareDocumentPosition(key) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });

  it("opens a single run's input directly from Review on a phone", async () => {
    setViewport("phone");
    const run = flowsCall("call-1", "run_flow", {
      expected_flow_version: 2,
      inputs: { text: "Släckt gatlykta" }
    });
    renderInApp(
      <ToolDecisionBar
        data={{ approval_id: "run", status: "pending", tools: [run] }}
        assistantName="Flödesassistenten"
      />
    );
    fireEvent.click(screen.getByRole("button", { name: /Granska.*Starta en körning/ }));
    const sheet = within(await screen.findByRole("dialog"));
    expect(sheet.getByText("Släckt gatlykta")).toBeTruthy();
    expect(
      sheet.getByRole("button", { name: "Visa indata och detaljer", expanded: true })
    ).toBeTruthy();
    expect(api.POST).not.toHaveBeenCalled();
  });

  it("shows which version a batch would run before offering approval on a phone", async () => {
    setViewport("phone");
    const run = flowsCall("call-2", "run_flow", { expected_flow_version: 3, inputs: {} });
    renderInApp(
      <ToolDecisionBar
        data={{ approval_id: "batch", status: "pending", tools: [lookup, run] }}
        assistantName="Flödesassistenten"
      />
    );
    expect(screen.queryByRole("button", { name: /Godkänn alla/ })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Granska 2 verktyg" }));
    const sheet = within(await screen.findByRole("dialog"));
    expect(sheet.getByText(/Version 3/)).toBeTruthy();
    expect(sheet.getByRole("button", { name: "Godkänn alla (2)" })).toBeTruthy();
    expect(api.POST).not.toHaveBeenCalled();
  });

  it("names a review call by its action, and one it does not know neutrally", () => {
    const review = {
      run_id: "run-1",
      checkpoint_id: "checkpoint-1",
      expected_checkpoint_revision: 2
    };
    renderCard({
      approval_id: "a-review",
      status: "pending",
      tools: [
        flowsCall("call-1", "review_run", { ...review, action: "reject" }),
        flowsCall("call-2", "review_run", { ...review, action: "approve_and_continue" }),
        flowsCall("call-3", "review_run", { ...review, action: "something_new" })
      ]
    });
    expect(
      screen.getByRole("button", { name: "Avvisa: Underkänn steget och avbryt körningen" })
    ).toBeTruthy();
    expect(
      screen.getByRole("button", { name: "Godkänn: Fortsätt körningen med steget godkänt" })
    ).toBeTruthy();
    expect(screen.getByRole("button", { name: "Godkänn: Svara på granskningen" })).toBeTruthy();
  });

  it("keeps naming a call to an external server named flows by its server and id", () => {
    renderCard({
      approval_id: "a-external",
      status: "pending",
      tools: [
        { ...flowsCall("call-1", "publish_flow", { expected_revision: 4 }), is_internal: false }
      ]
    });
    expect(screen.getByRole("button", { name: "Godkänn flows/publish_flow" })).toBeTruthy();
    expect(screen.getByText("expected_revision: 4")).toBeTruthy();
    expect(screen.queryByText("Publicera flödet")).toBeNull();
  });

  it("has no axe violations", async () => {
    const { container } = renderCard({
      approval_id: "approval-5",
      status: "pending",
      tools: [lookup, register]
    });
    await expectNoAxeViolations(container);
  });
});
