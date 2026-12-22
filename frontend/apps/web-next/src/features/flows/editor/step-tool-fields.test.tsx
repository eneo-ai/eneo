// @vitest-environment jsdom
import { cleanup, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { useState } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import messages from "@/lib/i18n/messages/sv.json";
import { expectNoAxeViolations } from "@/test/axe";
import { renderInApp } from "@/test/render";
import { makeFlow, makeStep } from "../flow-fixtures";
import type { ToolConfig } from "./step-configs";
import { variableGroups } from "./step-variables";

const api = vi.hoisted(() => ({
  routes: {} as Record<string, (init: never) => { status?: number; body: unknown }>
}));

vi.mock("@/lib/api/browser", async () => {
  const { apiStub } = await import("./testing/fixtures");
  return {
    browserApi: apiStub(new Proxy({}, { get: (_target, key: string) => api.routes[key] })).client
  };
});

import { ToolFields } from "./step-tool-fields";

afterEach(() => {
  cleanup();
  api.routes = {};
});

it("says at the argument when a form field's value cannot be the type the tool takes", async () => {
  api.routes["GET /api/v1/flows/{id}/tool-options"] = () => ({
    body: {
      items: [
        {
          mcp_server_id: "s-1",
          mcp_server_name: "Räknare",
          mcp_server_security_level: null,
          tool_id: "sum",
          tool_name: "Summera",
          tool_description: null,
          refusal: null,
          input_schema: {
            properties: {
              values: { type: "array", items: { type: "number" } },
              count: { type: "integer" }
            }
          }
        }
      ]
    }
  });
  const flow = makeFlow({
    metadata_json: {
      form_schema: {
        fields: [
          { name: "deltagare", label: "Deltagare", type: "list" },
          { name: "antal", label: "Antal", type: "number" }
        ]
      }
    },
    steps: [makeStep(1)]
  });
  renderInApp(
    <ToolFields
      flowId={flow.id}
      tool={{
        mcp_server_id: "s-1",
        tool_id: "sum",
        arguments: { values: "{{flow_input.deltagare}}", count: "{{flow_input.antal}}" }
      }}
      onChange={() => {}}
      groups={variableGroups({ flow, stepOrder: 1 })}
    />
  );
  const values = await screen.findByRole("textbox", { name: /^values/ });
  expect(values.getAttribute("aria-invalid")).toBe("true");
  expect(
    screen.getAllByText(
      "Formulärfältet ”Deltagare” passar inte här: verktyget vill ha typen lista med tal. Välj ett annat värde."
    ).length
  ).toBeGreaterThan(0);
  expect(screen.getByRole("textbox", { name: /^count/ }).getAttribute("aria-invalid")).not.toBe(
    "true"
  );
});

it("says a personal space has no tools for a flow, instead of asking an administrator", async () => {
  api.routes["GET /api/v1/flows/{id}/tool-options"] = () => ({
    body: { items: [], security_classifications_enabled: false }
  });
  renderInApp(<ToolFields flowId="flow-1" tool={null} onChange={() => {}} groups={[]} personal />);
  expect(await screen.findByText(messages.flow_step_editor_tools_personal)).toBeTruthy();
  expect(screen.queryByText(messages.flow_step_editor_tools_none)).toBeNull();
});

it("keeps arguments through refused and cancelled choices and clears them only on confirmation", async () => {
  const server = {
    mcp_server_id: "s",
    mcp_server_name: "Register",
    input_schema: { properties: { query: { type: "string" } } }
  };
  api.routes["GET /api/v1/flows/{id}/tool-options"] = () => ({
    body: {
      items: [
        { ...server, tool_name: "Ärenden", tool_id: "cases", refusal: null },
        { ...server, tool_name: "Arkiv", tool_id: "archive", refusal: "tool_switched_off" },
        { ...server, tool_name: "Beslut", tool_id: "decisions", refusal: null }
      ]
    }
  });
  const onChange = vi.fn();
  renderInApp(
    <ToolFields
      flowId="flow-1"
      tool={{ mcp_server_id: "s", tool_id: "cases", arguments: { query: "utkast" } }}
      groups={[]}
      onChange={onChange}
    />
  );
  const selector = await screen.findByRole("combobox");
  expect(screen.getByText(/Ändra inställningar → Formulär för körningar/)).toBeTruthy();
  expect(screen.queryByRole("button", { name: "Läs värde till query" })).toBeNull();
  selector.focus();
  fireEvent.click(selector);
  const blocked = await screen.findByRole("option", { name: /Arkiv/ });
  expect(blocked.getAttribute("aria-disabled")).toBe("true");
  fireEvent.click(blocked);
  expect(screen.queryByRole("alertdialog")).toBeNull();
  expect(onChange).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("option", { name: "Beslut" }));
  const dialog = await screen.findByRole("alertdialog");
  expect(dialog.textContent).toContain("Beslut (Register)");
  expect(dialog.textContent).not.toContain("utkast");
  await expectNoAxeViolations(dialog);
  fireEvent.click(within(dialog).getByRole("button", { name: messages.cancel }));
  await waitFor(() => expect(document.activeElement).toBe(selector));
  expect(onChange).not.toHaveBeenCalled();
  expect(screen.getByDisplayValue("utkast")).toBeTruthy();

  fireEvent.click(selector);
  fireEvent.click(await screen.findByRole("option", { name: "Beslut" }));
  fireEvent.click(
    await screen.findByRole("button", { name: messages.flow_step_editor_tool_switch_confirm })
  );
  expect(onChange).toHaveBeenCalledExactlyOnceWith({
    mcp_server_id: "s",
    tool_id: "decisions",
    arguments: {}
  });
});

describe("an argument's field", () => {
  const SQL = [
    "SELECT    x.pump,",
    "CASE WHEN MONTH(b.Readdatetime) >= 10 THEN YEAR(b.Readdatetime)",
    "ELSE YEAR(b.Readdatetime) - 1 END AS season_year",
    "FROM readings b JOIN pumps x ON x.id = b.pump_id",
    "GROUP BY x.pump ORDER BY x.pump, manad"
  ].join("\n");

  function renderArguments(args: Record<string, unknown> = {}, standalone = false) {
    api.routes["GET /api/v1/flows/{id}/tool-options"] = () => ({
      body: {
        items: [
          {
            mcp_server_id: "s-1",
            mcp_server_name: "Databas",
            mcp_server_security_level: null,
            tool_id: "query",
            tool_name: "Fråga",
            tool_description: null,
            refusal: null,
            input_schema: {
              properties: {
                sql: { type: "string" },
                values: { type: "array", items: { type: "number" } },
                count: { type: "integer" },
                active: { type: "boolean" },
                note: {}
              }
            }
          }
        ]
      }
    });
    const flow = makeFlow({
      metadata_json: {
        form_schema: {
          fields: [
            { name: "namn", label: "Namn", type: "text" },
            { name: "case_id", label: "Diarienummer", type: "text" },
            { name: "owner", label: "Ansvarig", type: "text" },
            { name: "reviewer", label: "Ansvarig", type: "text" },
            { name: "deltagare", label: "Deltagare", type: "list" },
            { name: "antal", label: "Antal", type: "number" }
          ]
        }
      },
      steps: [
        makeStep(1, {
          user_description: "Hämta ärende",
          output_type: "json",
          output_contract: { properties: { status: { type: "string" } } }
        }),
        makeStep(2)
      ]
    });
    const groups = standalone
      ? variableGroups({
          flow: makeFlow({ steps: [makeStep(1)], metadata_json: null }),
          stepOrder: 1,
          wholeValue: true
        })
      : variableGroups({ flow, stepOrder: 2, wholeValue: true });
    const onChange = vi.fn();
    function Editor() {
      const [tool, setTool] = useState<ToolConfig | null>({
        mcp_server_id: "s-1",
        tool_id: "query",
        arguments: args
      });
      return (
        <ToolFields
          flowId={flow.id}
          tool={tool}
          groups={groups}
          onChange={(next) => {
            setTool(next);
            onChange(next);
          }}
        />
      );
    }
    const { container } = renderInApp(<Editor />);
    const stored = () => (onChange.mock.lastCall?.[0] as ToolConfig | undefined)?.arguments;
    return { stored, container };
  }

  function chooseSource(picker: HTMLElement, name: RegExp) {
    picker.focus();
    fireEvent.click(picker);
    const menu = document.getElementById(picker.getAttribute("aria-controls") ?? "")!;
    fireEvent.click(within(menu).getByRole("menuitem", { name }));
  }

  it("offers a run source only for an argument with a compatible type", async () => {
    const { stored } = renderArguments({}, true);
    const sql = await screen.findByRole("button", { name: "Läs värde till sql" });
    expect(screen.queryByRole("button", { name: "Läs värde till count" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Läs värde till active" })).toBeNull();
    chooseSource(sql, /Text vid start/);
    chooseSource(screen.getByRole("button", { name: "Läs värde till values" }), /JSON vid start/);
    expect(stored()).toEqual({ sql: "{{indata_text}}", values: "{{indata_json}}" });
  });

  it("shows where a picked value comes from and changes source without changing the saved format", async () => {
    const { stored, container } = renderArguments();
    const picker = await screen.findByRole("button", { name: "Läs värde till sql" });
    chooseSource(picker, /Diarienummer/);
    expect(stored()).toEqual({ sql: "{{flow_input.case_id}}" });
    const sql = screen.getByRole<HTMLTextAreaElement>("textbox", { name: /^sql/ });
    expect(sql.readOnly).toBe(true);
    expect(sql.value).toBe("Formulärfält › Diarienummer");
    const change = screen.getByRole("button", { name: "Byt källa för sql" });
    await waitFor(() => expect(document.activeElement).toBe(change));
    chooseSource(change, /Fältet status/);
    expect(stored()).toEqual({ sql: "{{step_1.output.structured.status}}" });
    expect(sql.value).toBe("Steg 1: Hämta ärende › Fältet status");
    await expectNoAxeViolations(container);
  });

  it("distinguishes duplicate labels and lets a reference be edited or cleared without losing focus", async () => {
    const { stored } = renderArguments({ sql: " {{ flow_input.reviewer }} " });
    const sql = await screen.findByRole<HTMLTextAreaElement>("textbox", { name: /^sql/ });
    expect(sql.value).toBe("Formulärfält › Ansvarig (reviewer)");
    fireEvent.click(screen.getByRole("button", { name: "Ändra värde för sql" }));
    expect(document.activeElement).toBe(sql);
    expect(sql.value).toBe(" {{ flow_input.reviewer }} ");
    expect(stored()).toBeUndefined();
    fireEvent.change(sql, { target: { value: "{{flow_input.owner}}" } });
    expect(sql.readOnly).toBe(false);
    expect(document.activeElement).toBe(sql);
    fireEvent.click(screen.getByRole("button", { name: "Visa källa för sql" }));
    expect(sql.value).toBe("Formulärfält › Ansvarig (owner)");
    fireEvent.click(screen.getByRole("button", { name: "Ändra värde för sql" }));
    fireEvent.change(sql, { target: { value: "" } });
    expect(stored()).toEqual({});
    expect(document.activeElement).toBe(sql);
  });

  it("returns to the single-line editor for a number without changing a reselected reference", async () => {
    const { stored } = renderArguments({
      count: " {{flow_input.antal}} ",
      sql: "{{flow_input.namn}}"
    });
    chooseSource(await screen.findByRole("button", { name: "Byt källa för count" }), /Antal/);
    expect(stored()).toBeUndefined();
    fireEvent.click(screen.getByRole("button", { name: "Ändra värde för count" }));
    const count = screen.getByRole<HTMLInputElement>("textbox", { name: /^count/ });
    expect(count).toBeInstanceOf(HTMLInputElement);
    expect(document.activeElement).toBe(count);
    expect(count.value).toBe(" {{flow_input.antal}} ");
    fireEvent.change(count, { target: { value: "42" } });
    expect(stored()).toEqual({ count: 42, sql: "{{flow_input.namn}}" });
  });

  it.each([SQL, "{{flow_input.old}}"])(
    "keeps an existing value until replacement is confirmed",
    async (value) => {
      const { stored } = renderArguments({ sql: value });
      const picker = await screen.findByRole("button", { name: "Läs värde till sql" });
      const sql = screen.getByRole<HTMLTextAreaElement>("textbox", { name: /^sql/ });
      expect(sql.readOnly).toBe(false);
      async function pick() {
        chooseSource(picker, /Diarienummer/);
        return screen.findByRole("alertdialog");
      }
      const dialog = await pick();
      expect(dialog.textContent).toContain("Formulärfält › Diarienummer");
      expect(dialog.textContent).not.toContain(value);
      fireEvent.click(within(dialog).getByRole("button", { name: messages.cancel }));
      await waitFor(() => expect(document.activeElement).toBe(picker));
      expect(sql.value).toBe(value);
      expect(stored()).toBeUndefined();
      fireEvent.click(within(await pick()).getByRole("button", { name: "Ersätt värdet" }));
      expect(stored()).toEqual({ sql: "{{flow_input.case_id}}" });
      await waitFor(() => expect(document.activeElement).toBe(picker));
    }
  );

  it("keeps the line breaks of a text it is given", async () => {
    const { stored } = renderArguments();
    const sql = await screen.findByRole("textbox", { name: /^sql/ });
    fireEvent.change(sql, { target: { value: SQL } });
    expect(stored()).toEqual({ sql: SQL });
    // An argument without a type takes text the same way.
    const note = screen.getByRole("textbox", { name: /^note/ });
    expect(note).toBeInstanceOf(HTMLTextAreaElement);
    fireEvent.change(note, { target: { value: SQL } });
    expect(stored()).toEqual({ sql: SQL, note: SQL });
  });

  it("shows a long text on many lines, one line while it is short", async () => {
    const long = Array.from({ length: 60 }, (_, line) => `${SQL} -- ${line}`)
      .join("\n")
      .slice(0, 3000);
    renderArguments({ sql: long });
    const sql = await screen.findByRole("textbox", { name: /^sql/ });
    expect(sql).toBeInstanceOf(HTMLTextAreaElement);
    expect((sql as HTMLTextAreaElement).value).toBe(long);
    // Where the browser cannot fit the field to its text, it still opens on
    // the lines it has, up to the same cap the field scrolls past.
    expect(sql.getAttribute("rows")).toBe("15");
    cleanup();

    renderArguments({ sql: "SELECT 1" });
    expect((await screen.findByRole("textbox", { name: /^sql/ })).getAttribute("rows")).toBe("1");
  });

  it("keeps the touch height of the one-line field while the text is short", async () => {
    // The theme sets the element size to 44 px on a touch screen; a one-line
    // text area is lower by itself. The box around it is the touch target.
    renderArguments();
    const sql = await screen.findByRole("textbox", { name: /^sql/ });
    expect(sql.parentElement?.className.split(" ")).toEqual(
      expect.arrayContaining(["min-h-(--size-element-md)", "content-center"])
    );
  });

  it("still reads a whole reference with spaces or line breaks around it, and says what is wrong as before", async () => {
    renderArguments({
      sql: "\n  {{flow_input.namn}}\n",
      values: " {{flow_input.deltagare}}\n",
      count: "{{flow_input.antal}} st",
      active: "kanske"
    });
    const sql = await screen.findByRole("textbox", { name: /^sql/ });
    expect(sql.getAttribute("aria-invalid")).not.toBe("true");
    expect(screen.getByRole("textbox", { name: /^values/ }).getAttribute("aria-invalid")).toBe(
      "true"
    );
    expect(
      screen.getAllByText(
        "Formulärfältet ”Deltagare” passar inte här: verktyget vill ha typen lista med tal. Välj ett annat värde."
      ).length
    ).toBeGreaterThan(0);
    expect(
      screen.getAllByText(messages.flow_step_editor_tool_argument_composed).length
    ).toBeGreaterThan(0);
    expect(
      screen.getAllByText(
        messages.flow_step_editor_tool_argument_not_json.replace("{type}", "boolean")
      ).length
    ).toBeGreaterThan(0);
    cleanup();

    // The growing field says what is wrong the same way.
    renderArguments({ sql: "SELECT *\nWHERE namn = {{flow_input.namn}}" });
    const mixed = await screen.findByRole("textbox", { name: /^sql/ });
    expect(mixed).toBeInstanceOf(HTMLTextAreaElement);
    expect(mixed.getAttribute("aria-invalid")).toBe("true");
    expect(
      screen.getAllByText(messages.flow_step_editor_tool_argument_composed).length
    ).toBeGreaterThan(0);
  });

  it("keeps a number and a true-or-false value on one line, stored as their type", async () => {
    const { stored } = renderArguments();
    const count = await screen.findByRole("textbox", { name: /^count/ });
    const active = screen.getByRole("textbox", { name: /^active/ });
    expect(count).toBeInstanceOf(HTMLInputElement);
    expect(active).toBeInstanceOf(HTMLInputElement);
    fireEvent.change(count, { target: { value: "42" } });
    expect(stored()).toEqual({ count: 42 });
    fireEvent.change(active, { target: { value: "true" } });
    expect(stored()).toEqual({ count: 42, active: true });
  });
});
