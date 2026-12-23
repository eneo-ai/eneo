import { describe, expect, it } from "vitest";
import { m } from "$lib/paraglide/messages";
import { translateMigrationWarning } from "./migrationWarnings";

describe("the security classification blocker", () => {
  it("names the target model's own classification, colons included", () => {
    const text = translateMigrationWarning(
      "security_classification_insufficient:3:Internal: restricted"
    );
    expect(text).toBe(
      m.migration_blocked_security({ count: "3", classification: "Internal: restricted" })
    );
    expect(text).toContain("Internal: restricted");
  });

  it("says when the target model has no classification", () => {
    expect(translateMigrationWarning("security_classification_insufficient:2:none")).toBe(
      m.migration_blocked_security_missing({ count: "2" })
    );
  });
});
