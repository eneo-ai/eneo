/*
 * Copyright (c) 2026 Sundsvalls Kommun
 *
 * Translation of backend migration warning codes to user-facing messages.
 * Used by both `MigrateModelDialog` (when picking a target) and
 * `MigrationHistoryPanel` (when reviewing past migrations).
 *
 * The codes are produced by `models.validateMigration` on the backend; some
 * are simple constants while others embed parameters (`lower_token_limit:`,
 * `different_family:from:to`, `security_classification_insufficient:n:name`,
 * where `name` is the target's classification and `n` the spaces above it).
 * Adding a new code here keeps both surfaces in sync.
 */
import { m } from "$lib/paraglide/messages";

export function translateMigrationWarning(
  code: string,
  target?: { security_classification?: { name?: string } | null }
): string {
  if (code === "target_deprecated") return m.migration_warn_target_deprecated();
  if (code.startsWith("lower_token_limit:")) {
    return m.migration_warn_lower_token_limit({ limit: code.split(":")[1] });
  }
  if (code.startsWith("different_family:")) {
    const [, from, to] = code.split(":");
    return m.migration_warn_different_family({ from, to });
  }
  if (code === "lacks_vision") return m.migration_warn_lacks_vision();
  if (code === "lacks_reasoning") return m.migration_warn_lacks_reasoning();
  if (code === "lacks_tool_calling") return m.migration_warn_lacks_tool_calling();
  if (code === "kwargs_reset") return m.migration_warn_kwargs_reset();
  if (code.startsWith("security_classification_insufficient:")) {
    // The name is the target model's own and may contain colons, or it is
    // "none" without one. Only when the list, which can be older than the
    // answer, has a classification called that is it taken for a name.
    const [, count, ...name] = code.split(":");
    const classification = name.join(":");
    const unclassified =
      classification === "none" && target?.security_classification?.name !== "none";
    return unclassified
      ? m.migration_blocked_security_missing({ count })
      : m.migration_blocked_security({ count, classification });
  }
  return code;
}

export function isSecurityBlockerCode(code: string): boolean {
  return code.startsWith("security_classification_insufficient");
}

/** Codes that are purely informational, not a compatibility issue. */
export function isInfoCode(code: string): boolean {
  return code === "kwargs_reset";
}

export type MigrationSeverity = "blocker" | "warning" | "info";

/**
 * Sort a warning code into its severity tier so the dialog can render
 * blockers (errors), warnings and info notices in separate sections
 * instead of lumping everything into one (red) box.
 */
export function classifyMigrationCode(code: string): MigrationSeverity {
  if (isSecurityBlockerCode(code)) return "blocker";
  if (isInfoCode(code)) return "info";
  return "warning";
}
