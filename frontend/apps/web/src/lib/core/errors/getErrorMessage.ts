import { EneoError, type EneoErrorCode } from "@eneo/eneo-js";
import { m } from "$lib/paraglide/messages";

/**
 * Maps backend error codes to localized i18n messages.
 *
 * IMPORTANT: When adding a new error code in the backend, you MUST also:
 *
 * 1. Add the i18n key in BOTH language files:
 *    - messages/en.json → "eneo_error_{code}": "English message"
 *    - messages/sv.json → "eneo_error_{code}": "Swedish message"
 *
 * 2. Add the mapping below:
 *    {code}: () => m.eneo_error_{code}()
 *
 * If step 1 or 2 is skipped, the error will fall back to the backend's
 * English message — functional, but not localized.
 *
 * Error codes are defined in: backend/src/eneo/main/exceptions.py → ErrorCodes enum
 * The @unique decorator on ErrorCodes guarantees no duplicate codes exist.
 */
/**
 * The reviewed execution block was released or replaced before this unblock was
 * applied. Exported because the recovery — re-read the block and show the live
 * state — is a decision, not just a message.
 */
export const SKILL_EXECUTION_BLOCK_CONFLICT: EneoErrorCode = 9052;
export const SKILL_STILL_ATTACHED: EneoErrorCode = 9051;

// Keyed on the generated code union, so a code the backend does not define
// fails to compile instead of mapping a message nothing can ever reach.
const ERROR_CODE_MESSAGES: Partial<Record<EneoErrorCode, () => string>> = {
  // --- Authorization & authentication ---
  9001: () => m.eneo_error_9001(), // UNAUTHORIZED
  9005: () => m.eneo_error_9005(), // AUTHENTICATION_ERROR
  9019: () => m.eneo_error_9019(), // USER_INACTIVE
  9025: () => m.eneo_error_9025(), // TENANT_SUSPENDED
  9061: () => m.eneo_error_9061(), // CURRENT_PASSWORD_INCORRECT
  9058: () => m.eneo_error_9058(), // PASSWORD_REUSE
  9059: () => m.eneo_error_9059(), // PASSWORD_POLICY_VIOLATION
  9060: () => m.eneo_error_9060(), // LOCAL_PASSWORD_CHANGE_UNAVAILABLE
  9070: () => m.eneo_error_9070(), // PASSWORD_CHANGE_REQUIRED

  // --- Model & provider issues ---
  9002: () => m.eneo_error_9002(), // UNSUPPORTED_MODEL
  9020: () => m.eneo_error_9020(), // NO_MODEL_SELECTED
  9026: () => m.eneo_error_9026(), // API_KEY_NOT_CONFIGURED
  9031: () => m.eneo_error_9031(), // PROVIDER_INACTIVE
  9033: () => m.eneo_error_9033(), // MODEL_NOT_AVAILABLE
  9034: () => m.eneo_error_9034(), // KNOWLEDGE_MODEL_UNAVAILABLE
  9035: () => m.eneo_error_9035(), // SECURITY_CLASSIFICATION_MISMATCH
  9036: () => m.eneo_error_9036(), // MCP_UPSTREAM_ERROR
  9037: () => m.eneo_error_9037(), // MCP_UPSTREAM_AUTH_ERROR
  9017: () => m.eneo_error_9017(), // NAME_COLLISION (a taken name, for any resource)
  9042: () => m.eneo_error_9042(), // ENCRYPTION_NOT_CONFIGURED

  // --- AI service errors ---
  9008: () => m.eneo_error_9008(), // QUOTA_EXCEEDED
  9010: () => m.eneo_error_9010(), // OPENAI_ERROR
  9011: () => m.eneo_error_9011(), // CLAUDE_ERROR

  // --- Internal errors ---
  9024: () => m.eneo_error_9024(), // INTERNAL_SERVER_ERROR
  9038: () => m.eneo_error_9038(), // RESOURCE_NOT_READY

  // --- File uploads ---
  9056: () => m.eneo_error_9056(), // INVALID_FILENAME
  9057: () => m.eneo_error_9057(), // INFO_BLOB_ORIGINAL_UNAVAILABLE

  // --- Website crawl lifecycle ---
  9063: () => m.eneo_error_9063(), // WEBSITE_CRAWL_ACTIVE
  9064: () => m.eneo_error_9064(), // WEBSITE_CRAWL_CLEANUP_PENDING

  // --- Model lifecycle ---
  9039: () => m.eneo_error_9039(), // MODEL_IN_USE

  // --- Icons ---
  9075: () => m.eneo_error_9075(), // ICON_IN_USE
  9076: () => m.eneo_error_9076(), // ICON_NOT_ATTACHABLE
  // --- OIDC sign-in ---
  9077: () => m.eneo_error_9077(), // OIDC_LOGIN_UNAVAILABLE
  9078: () => m.eneo_error_9078(), // OIDC_TRANSACTION_INVALID
  9079: () => m.eneo_error_9079(), // OIDC_RESPONSE_NOT_VERIFIED
  9082: () => m.eneo_error_9082(), // IDENTITY_CONFLICT

  // --- Governance ---
  9069: () => m.eneo_error_9069(), // PROMPT_IN_USE_BY_GOVERNANCE

  // --- Concurrent changes ---
  9043: () => m.eneo_error_9043(), // SKILL_REVISION_CONFLICT
  9052: () => m.eneo_error_9052(), // SKILL_EXECUTION_BLOCK_CONFLICT
  9055: () => m.eneo_error_9055(), // SKILL_RUNTIME_POLICY_CHANGED

  // --- Removed content ---
  9085: () => m.eneo_error_9085(), // DERIVED_SOURCE_REMOVED

  // --- Retention periods ---
  9086: () => m.eneo_error_9086(), // RETENTION_EXCEEDS_SPACE

  // --- Skill lifecycle ---
  9081: () => m.eneo_error_9081(), // SKILL_REFERENCED_BY_REVISION
  9048: () => m.eneo_error_9048(), // SKILL_SLUG_TAKEN
  9049: () => m.eneo_error_9049(), // SKILL_PUBLISHED_NOT_DELETABLE
  9050: () => m.eneo_error_9050(), // SKILL_IN_USE_BY_APP_RUN
  9051: () => m.eneo_error_9051(), // SKILL_STILL_ATTACHED
  9053: () => m.eneo_error_9053(), // SKILL_NOT_PUBLISHED_FOR_BINDING
  9054: () => m.eneo_error_9054(), // SKILL_BLOCKED_FOR_BINDING
  9062: () => m.eneo_error_9062(), // SKILL_REMOVAL_BUSY

  // --- Widgets ---
  9071: () => m.eneo_error_9071() // ASSISTANT_PUBLISHED_AS_WIDGET
};

/**
 * A storage quota refusal names which limit was hit in the payload's `code`.
 * The organisation variant tells the user nothing they delete will help; the
 * generic 9008 copy stays as the fallback for rate limits and older payloads.
 */
const QUOTA_REASON_MESSAGES: Record<string, () => string> = {
  tenant_quota_exceeded: () => m.job_failure_tenant_quota_exceeded(),
  user_quota_exceeded: () => m.job_failure_user_quota_exceeded()
};

function getQuotaReasonMessage(error: EneoError): string | undefined {
  const reason = error.response?.code;
  return typeof reason === "string" ? QUOTA_REASON_MESSAGES[reason]?.() : undefined;
}

/**
 * A failed answer names what went wrong in the payload's `code`, both in an
 * HTTP error (9010/9041) and in the stream's `error` event. Each message says
 * on whose side the problem is, so users can tell a provider outage from a
 * fault in Eneo and know whether trying again can help.
 */
const ANSWER_FAILURE_MESSAGES: Record<string, () => string> = {
  provider_authentication_failed: () => m.provider_authentication_failed(),
  provider_model_list_not_found: () => m.provider_model_list_not_found(),
  provider_model_list_failed: () => m.provider_model_list_failed(),
  provider_unavailable: () => m.provider_failure_unavailable(),
  provider_timeout: () => m.provider_failure_timeout(),
  provider_unreachable: () => m.provider_failure_unreachable(),
  provider_connection_lost: () => m.provider_failure_connection_lost(),
  provider_rate_limited: () => m.provider_failure_rate_limited(),
  provider_model_not_found: () => m.provider_failure_model_not_found(),
  provider_permission_denied: () => m.provider_failure_permission_denied(),
  unsupported_bedrock_region: () => m.unsupported_bedrock_region(),
  provider_rejected_request: () => m.provider_failure_rejected_request(),
  provider_error: () => m.eneo_error_9010(),
  stream_error: () => m.chat_answer_failed_internal(),
  // Refused before anything is saved: every specialist is a draft for this user
  // or otherwise unusable, so the user needs whoever manages the assistant.
  no_available_specialists: () => m.chat_answer_failed_no_available_specialists()
};

/**
 * Localized message for a failed answer, or undefined when the error does not
 * say why the answer failed.
 */
export function getAnswerFailureMessage(error: unknown): string | undefined {
  if (!(error instanceof EneoError)) return undefined;
  const reason = error.response?.code;
  if (typeof reason !== "string") return undefined;
  // An orchestrated turn names the exhausted limit after the prefix
  // (`execution_limit_duration`, `execution_limit_model_requests`, ...); the
  // user needs the same instruction whichever limit it was.
  if (reason.startsWith("execution_limit_")) return m.chat_answer_failed_execution_limit();
  if (reason === "assistant_access_changed") return m.chat_answer_failed_access_changed();
  return getProviderFailureMessage(reason);
}

/** Model probes return the same public failure codes without an HTTP error. */
export function getProviderFailureMessage(reason: unknown): string | undefined {
  return typeof reason === "string" && Object.hasOwn(ANSWER_FAILURE_MESSAGES, reason)
    ? ANSWER_FAILURE_MESSAGES[reason]?.()
    : undefined;
}

/**
 * An integration refusal names its cause in the payload's `code`. A Microsoft
 * error code (AADSTS…) in the backend's message is kept: an administrator looks
 * it up.
 */
const INTEGRATION_FAILURE_MESSAGES: Record<string, () => string> = {
  sharepoint_credentials_invalid: () => m.integration_error_credentials_invalid(),
  oauth_code_rejected: () => m.integration_error_oauth_code_rejected(),
  oauth_client_rejected: () => m.integration_error_oauth_client_rejected(),
  integration_knowledge_syncing: () => m.integration_error_syncing()
};
const AADSTS_CODE = /\bAADSTS\d+\b/;

function getIntegrationFailureMessage(error: EneoError): string | undefined {
  const reason = error.response?.code;
  if (typeof reason !== "string") return undefined;
  const message = INTEGRATION_FAILURE_MESSAGES[reason]?.();
  if (!message) return undefined;
  const microsoft = AADSTS_CODE.exec(error.getReadableMessage() ?? "")?.[0];
  return microsoft ? `${message} (${microsoft})` : message;
}

/**
 * Get a localized, user-facing error message from any error.
 *
 * Resolution order:
 * 1. Eneo backend error with a mapped error code → localized i18n message
 * 2. Eneo backend error without mapping → backend's readable message (English fallback)
 * 3. Other errors → `fallback`, or the generic "Something went wrong"
 *
 * Pass `fallback` when the call site knows what failed — "The Skill could not be
 * deleted" beats "Something went wrong" for a network error or a thrown string.
 * Writing `getErrorMessage(error) || specific()` does not work: this never
 * returns an empty string, so that branch is dead.
 *
 * Use toastError() to show the message directly as a toast notification.
 */
export function getErrorMessage(error: unknown, fallback?: string): string {
  if (error instanceof EneoError) {
    const mapped =
      getQuotaReasonMessage(error) ??
      getAnswerFailureMessage(error) ??
      getIntegrationFailureMessage(error) ??
      getErrorCodeMessage(error.code);
    if (mapped) {
      return mapped;
    }
    const readable = error.getReadableMessage();
    if (readable) {
      return readable;
    }
  }
  return fallback ?? m.request_failed();
}

/**
 * Localized message for a backend error code alone.
 *
 * Use it where the EneoError itself is gone — SvelteKit serializes errors to
 * `App.Error` before the error page sees them, so the page has the code and the
 * backend's English message but not the error object.
 *
 * @returns The localized message, or undefined when the code has no mapping.
 */
export function getErrorCodeMessage(code: EneoErrorCode): string | undefined {
  return ERROR_CODE_MESSAGES[code]?.();
}
