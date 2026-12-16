// The questions and dates can be marked and copied, although each question is a button.
import { page, userEvent } from "vitest/browser";
import { render } from "vitest-browser-svelte";
import { expect, it, vi } from "vitest";
import "../../../../app.css";
import InsightsConversationTable from "./InsightsConversationTable.svelte";

vi.mock("../InsightsService.svelte", () => ({
  getInsightsService: () => ({
    conversations: [
      { id: "1", name: "Hur ansöker jag om bygglov?", created_at: "2026-12-01T09:00:00Z" },
      { id: "2", name: "När töms soporna?", created_at: "2026-12-02T10:30:00Z" }
    ],
    totalConversationCount: 2,
    hasMoreConversations: false,
    conversationListError: null,
    previewedConversation: null,
    loadConversationPreview: vi.fn(),
    loadMoreConversations: { isLoading: false },
    searchConversations: Object.assign(vi.fn(), { isLoading: false })
  })
}));

it("includes the questions when rows are marked", async () => {
  await page.viewport(900, 600);
  render(InsightsConversationTable);

  // From the edge of the first question to the date of the last
  await userEvent.dragAndDrop(
    page.getByRole("button", { name: "Hur ansöker jag om bygglov?" }),
    page.getByRole("cell").last(),
    { sourcePosition: { x: 4, y: 14 } }
  );

  const marked = getSelection()?.toString();
  expect(marked).toContain("Hur ansöker jag om bygglov?");
  expect(marked).toContain("När töms soporna?");
});
