// @vitest-environment jsdom
import { cleanup } from "@testing-library/react";
import { afterEach, expect, it } from "vitest";
import { flushAnnouncements, recordAnnouncements, renderInApp } from "@/test/render";
import { initialRollout } from "./skill-rollout";
import { SkillRolloutReceipt } from "./skill-rollout-receipt";

afterEach(cleanup);

it.each([
  ["stopped", "Uppdateringen stoppades"],
  ["failed", "Uppdateringen kunde inte slutföras"]
] as const)("says how an update that was asked to stop has ended: %s", async (status, ending) => {
  const running = {
    ...initialRollout({ assistants: true, apps: false, personalChat: false }, null, "rev-2"),
    stopRequested: true
  };
  const said = recordAnnouncements();
  const { rerender } = renderInApp(<SkillRolloutReceipt rollout={running} />);
  await flushAnnouncements();
  expect(said).toEqual(["Stoppa efter pågående omgång"]);

  rerender(<SkillRolloutReceipt rollout={{ ...running, status }} />);
  await flushAnnouncements();
  expect(said).toHaveLength(2);
  expect(said[1]).toContain(ending);
});
