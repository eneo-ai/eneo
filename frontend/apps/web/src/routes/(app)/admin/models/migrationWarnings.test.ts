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

  it("asks the target model when its classification is called none", () => {
    const code = "security_classification_insufficient:2:none";
    expect(translateMigrationWarning(code, { security_classification: { name: "none" } })).toBe(
      m.migration_blocked_security({ count: "2", classification: "none" })
    );
    expect(translateMigrationWarning(code, { security_classification: null })).toBe(
      m.migration_blocked_security_missing({ count: "2" })
    );
  });

  it("believes the answer when the target's classification has changed since the list", () => {
    expect(
      translateMigrationWarning("security_classification_insufficient:2:Public", {
        security_classification: null
      })
    ).toBe(m.migration_blocked_security({ count: "2", classification: "Public" }));
    expect(
      translateMigrationWarning("security_classification_insufficient:2:none", {
        security_classification: { name: "Public" }
      })
    ).toBe(m.migration_blocked_security_missing({ count: "2" }));
  });
});
