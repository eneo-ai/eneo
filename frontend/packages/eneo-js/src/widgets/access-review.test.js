import test from "node:test";
import assert from "node:assert/strict";
import { reviewRows } from "./access-review.js";

test("reviews count attachments separately by state and never render their titles", () => {
  const file = { kind: "attachment", name: "private.pdf", state: "allowed" };
  const rows = reviewRows([file, { ...file, state: "pending" }, file]);
  assert.deepEqual(
    rows.map(({ kind, state, count }) => [kind, state, count]),
    [
      ["attachment", "allowed", 2],
      ["attachment", "pending", 1]
    ]
  );
  assert.equal(JSON.stringify(rows).includes(file.name), false);
});
