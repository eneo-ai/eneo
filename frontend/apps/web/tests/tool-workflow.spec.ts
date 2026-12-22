import { expect, test } from "@playwright/test";
import { readFile } from "node:fs/promises";
import { askChatQuestion, backendFetch, expectOk, uniqueName } from "./helpers";

type WorkflowMessage = { generated_files?: { id: string; mimetype: string }[] };
type WorkflowConversation = {
  messages?: WorkflowMessage[];
  questions?: WorkflowMessage[];
};

test("workbook tools produce a report, preserve revisions, and recheck export support", async ({
  page,
  request
}) => {
  test.setTimeout(180_000);
  await page.goto("/");
  const api = async (path: string, data?: unknown, method = "POST") => {
    const res = await backendFetch(
      page,
      request,
      "/api/v1" + path,
      data === undefined ? { method: "GET" } : { method, data }
    );
    await expectOk(res, path);
    return res.json();
  };
  const providers = [];
  const catalog: { items: { tool: string; mcp_server_id?: string | null }[] } =
    await api("/mcp-servers/bundled/");
  for (const name of ["file-analysis", "file-creation", "charts"]) {
    const existing = catalog.items.find((item) => item.tool === name)?.mcp_server_id;
    if (existing) {
      await api(`/mcp-servers/${existing}/activate/`, {});
      providers.push({ id: existing });
    } else {
      providers.push((await api(`/mcp-servers/bundled/${name}/`, { activate: true })).server);
    }
  }
  const space = await api("/spaces/type/personal/");
  const assistant = await api(`/spaces/${space.id}/applications/assistants/`, {
    name: uniqueName("Workflow")
  });
  const skill = await api(`/spaces/${space.id}/skills/`, {
    slug: `workflow-${Date.now()}`,
    display_name: "Workflow analysis",
    description: "Use for the E2E_WORKFLOW report and revision.",
    instructions:
      "Inspect the workbook, query saved values, disclose missing formula results, and write a report."
  });
  await api(`/assistants/${assistant.id}/`, {
    enabled_capabilities: ["file_analysis", "file_creation", "charts"],
    inline_file_text: false,
    skill_bindings: [
      {
        skill_id: skill.id,
        skill_revision_id: skill.current_revision.id,
        activation_mode: "on_demand"
      }
    ]
  });
  await page.goto(`/spaces/personal/chat/?type=assistant&id=${assistant.id}&tab=chat`);
  await page.locator("input[type=file]").setInputFiles({
    name: "workflow.xlsx",
    mimeType: "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    buffer: await readFile(new URL("../../../../e2e/fixtures/workflow.xlsx", import.meta.url))
  });
  await expect(page.getByText("workflow.xlsx", { exact: true }).first()).toBeVisible();
  await askChatQuestion(page, "E2E_WORKFLOW_REPORT: analyse the workbook and create a report.");
  const conversation = page.locator("#session-message-container");
  await expect(
    conversation.getByText(
      "E2E workflow complete. Saved-value total: 180300; 1 formula result missing.",
      { exact: true }
    )
  ).toBeVisible({ timeout: 90_000 });
  // The reply text can land before the turn's last step settles, and a step
  // run only folds (and keeps its expanded state) once nothing is running.
  // The composer offers to send again when the turn is over.
  await expect(page.locator('button[name="ask"][type="submit"]')).toBeVisible();
  // Tool views can still resize and move the transcript after streaming.
  // Keyboard activation keeps the interaction on the selected disclosure.
  const steps = conversation.getByRole("button", { name: /Skills.*6/ });
  await steps.press("Enter");
  await expect(steps).toHaveAttribute("aria-expanded", "true");
  await expect(conversation.getByRole("button", { name: /Workflow analysis/ })).toBeVisible();

  // The formula notice is rendered by the table itself, independently of model prose.
  await expect
    .poll(async () => {
      for (const frame of page.frames()) {
        if (
          await frame
            .getByText(/formula cells have no saved result|formelceller saknar sparade resultat/)
            .count()
        )
          return true;
      }
      return false;
    })
    .toBe(true);

  const tableFrames = [];
  for (const frame of page.frames()) {
    if (await frame.getByRole("button", { name: /Show more rows|Visa fler rader/ }).count())
      tableFrames.push(frame);
  }
  expect(tableFrames).toHaveLength(1);
  // The chart below can finish loading and scroll the button away during a click.
  await tableFrames[0]
    .getByRole("button", { name: /Show more rows|Visa fler rader/ })
    .press("Enter");
  // The next page is a tool call through the backend, not a redraw.
  await expect(tableFrames[0].getByText(/601 rows|601 rader/, { exact: true })).toBeVisible({
    timeout: 20_000
  });

  const sessions = await api(`/assistants/${assistant.id}/sessions/`);
  const sessionId = sessions.items[0].id;
  const session: WorkflowConversation = await api(`/conversations/${sessionId}/`);
  const messages = session.messages ?? session.questions ?? [];
  const document = messages
    .flatMap((q) => q.generated_files ?? [])
    .find((f) => f.mimetype === "text/markdown");
  if (!document) throw new Error("Expected the workflow to generate a Markdown document");
  const exportPath = `/conversations/${sessionId}/documents/${document.id}/export/`;
  expect((await api(exportPath)).docx.available).toBe(true);
  for (const format of ["docx", "pdf"]) {
    const output = await backendFetch(page, request, "/api/v1" + exportPath, {
      method: "POST",
      data: { format }
    });
    await expectOk(output, "exporting " + format);
    const bytes = await output.body();
    expect(bytes.subarray(0, format === "pdf" ? 4 : 2).toString()).toBe(
      format === "pdf" ? "%PDF" : "PK"
    );
  }

  await askChatQuestion(page, "E2E_WORKFLOW_EDIT: replace Draft wording with Revised wording.");
  await expect(
    conversation.getByText("E2E workflow revision complete.", { exact: true })
  ).toBeVisible({ timeout: 60_000 });
  // The document's text, as the editor shows it. The newest version marks
  // what it changed against the one before, so its paragraph also carries
  // the replaced words; the question above repeats the phrase too.
  const documentText = page.locator(".ProseMirror");
  await expect(documentText.getByText(/Revised wording\./)).toBeVisible();
  await page.getByRole("button", { name: /^Version 2 (of|av) 2$/ }).click();
  await page.getByRole("menuitem", { name: /^Version 1\b/ }).click();
  await expect(documentText.getByText("Draft wording.", { exact: true })).toBeVisible();
  await page.getByRole("button", { name: /^(Show latest|Visa senaste)$/ }).click();
  await expect(documentText.getByText(/Revised wording\./)).toBeVisible();
  const revised: WorkflowConversation = await api(`/conversations/${sessionId}/`);
  const revisedMessages = revised.messages ?? revised.questions ?? [];
  const documents = revisedMessages
    .flatMap((q) => q.generated_files ?? [])
    .filter((f) => f.mimetype === "text/markdown");
  expect(documents.length).toBe(2);
  await page.goto(
    `/spaces/personal/chat/?type=assistant&id=${assistant.id}&tab=chat&session_id=${sessionId}`
  );
  await page.reload();
  await expect(
    conversation.getByText("E2E workflow revision complete.", { exact: true })
  ).toBeVisible();

  // Losing a provider cannot make existing saved documents disappear.
  await api(`/mcp-servers/${providers[1].id}/deactivate/`, {});
  expect((await api(exportPath)).docx.available).toBe(false);
  const refused = await backendFetch(page, request, "/api/v1" + exportPath, {
    method: "POST",
    data: { format: "docx" }
  });
  expect(refused.status()).toBe(409);
  await api(`/mcp-servers/${providers[1].id}/activate/`, {});
  expect((await api(exportPath)).docx.available).toBe(true);

  // A Skill cannot restore a Function removed from this Assistant.
  await api(`/assistants/${assistant.id}/`, { enabled_capabilities: ["file_creation"] });
  await page.reload();
  // Reload finishes before the saved conversation has loaded. Wait for its
  // history so the capability check continues with the original workbook.
  await expect(
    conversation.getByText("E2E workflow revision complete.", { exact: true })
  ).toBeVisible();
  const nextQuestion = page.waitForRequest(
    (request) =>
      request.method() === "POST" && new URL(request.url()).pathname === "/api/v1/conversations/"
  );
  await askChatQuestion(page, "E2E_WORKFLOW_REPORT: analyse the workbook again.");
  expect((await nextQuestion).postDataJSON().session_id).toBe(sessionId);
  await expect(
    conversation.getByText("E2E workflow unavailable: inspect_table", { exact: true })
  ).toBeVisible({ timeout: 30_000 });
});
