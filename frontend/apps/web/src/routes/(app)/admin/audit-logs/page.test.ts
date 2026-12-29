import { afterEach, describe, expect, test, vi } from "vitest";
import { load } from "./+page";

async function filtersFrom(address: string) {
  const list = vi.fn(async () => ({}));
  const audit = { list, getRetentionPolicy: async () => ({}) };
  const { filters } = await load({
    parent: async () => ({ eneo: { audit } }),
    url: new URL(`https://eneo.example/admin/audit-logs${address}`)
  } as unknown as Parameters<typeof load>[0]);
  expect(list).toHaveBeenCalledWith({ page: 1, page_size: 100, ...filters });
  return filters;
}

afterEach(() => vi.restoreAllMocks());

describe("the actions in the address", () => {
  // The list allows spaces and empty names, the export does not.
  test.each([
    ["?actions=user_created,%20user_deleted,", ["user_created", "user_deleted"]],
    ["?actions=user_created,%20user_created", ["user_created"]],
    ["?actions=,", undefined],
    ["?action=user_created", ["user_created"]],
    ["?action=all", undefined],
    ["?actions=%20&action=user_created", ["user_created"]]
  ])("%s", async (address, actions) => {
    expect((await filtersFrom(address)).actions).toEqual(actions);
  });
});

// Only the list tells whether the access session has ended.
test("a retention period that cannot be read changes nothing about the list", async () => {
  vi.spyOn(console, "error").mockImplementation(() => {});
  const refused = (status: number) => Object.assign(new Error("refused"), { status });
  const open = (list: () => Promise<unknown>) =>
    load({
      parent: async () => ({
        eneo: { audit: { list, getRetentionPolicy: () => Promise.reject(refused(500)) } }
      }),
      url: new URL("https://eneo.example/admin/audit-logs")
    } as unknown as Parameters<typeof load>[0]);

  const ended = await open(async () => {
    await new Promise((resolve) => setTimeout(resolve));
    throw refused(401);
  });
  expect(ended).toMatchObject({ hasSession: false, error: null, retentionPolicy: null });
  const shown = await open(async () => ({ logs: [{ id: "log-1" }], total_count: 1 }));
  expect(shown).toMatchObject({ hasSession: true, error: null, total_count: 1 });
});

describe("a list that cannot be loaded", () => {
  // Only a missing access session is answered by giving a reason. A filter the
  // server refuses has to be changed, so the page keeps its toolbar.
  test.each([
    [401, { hasSession: false, error: null }],
    [422, { hasSession: true, error: expect.any(String) }]
  ])("%s", async (status, state) => {
    vi.spyOn(console, "error").mockImplementation(() => {});
    const list = async () => Promise.reject(Object.assign(new Error("refused"), { status }));
    const audit = { list, getRetentionPolicy: async () => ({}) };
    const data = await load({
      parent: async () => ({ eneo: { audit } }),
      url: new URL("https://eneo.example/admin/audit-logs?search=ab")
    } as unknown as Parameters<typeof load>[0]);
    expect(data).toMatchObject({ ...state, logs: [], filters: { search: "ab" } });
  });
});
