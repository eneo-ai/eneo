import { describe, expect, test, vi } from "vitest";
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

describe("the actions in the address", () => {
  // The list allows spaces and empty names, the export does not.
  test.each([
    ["?actions=user_created,%20user_deleted,", ["user_created", "user_deleted"]],
    ["?actions=,", undefined],
    ["?action=user_created", ["user_created"]],
    ["?action=all", undefined]
  ])("%s", async (address, actions) => {
    expect((await filtersFrom(address)).actions).toEqual(actions);
  });
});
