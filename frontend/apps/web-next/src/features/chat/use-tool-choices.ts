import { useCallback, useEffect, useMemo, useState, useSyncExternalStore } from "react";
import { useAppContext } from "@/components/providers/app-context";
import { modelSupportsToolCalling } from "@/features/capabilities/capabilities";
import type { ChatPartner } from "@/lib/chat/types";
import {
  chatCapabilities,
  defaultDisabledCapabilities,
  withoutToolCalling
} from "./chat-capabilities";
import {
  chatPartnerMcpServers,
  defaultDisabledMcpServerIds,
  type DisabledTools,
  pruneDisabledMcpServerIds
} from "./mcp-controls";
import {
  initialDisabledMcpServerIds,
  parseMcpPreferences,
  readMcpPreferencesRaw,
  saveMcpServerPreferences,
  subscribeMcpPreferences,
  updateMcpPreferences,
  type McpServerPreferences
} from "./mcp-preferences";

const AUTO_ACCEPT_TOOLS_STORAGE_KEY = "autoAcceptToolsEnabled";

/**
 * Whether tools run without asking first, as the user last chose in the
 * composer's tool menu. Eneo's own interactive views follow it for the calls
 * they make; external views ask for each call regardless.
 */
export function autoAcceptToolsPreference(): boolean {
  try {
    return window.localStorage.getItem(AUTO_ACCEPT_TOOLS_STORAGE_KEY) !== "false";
  } catch {
    return true;
  }
}

/**
 * The composer's tool choices for a partner: which capabilities (web search,
 * image generation) and MCP servers are on, and whether tools run without
 * approval. Governance defaults apply first; the personal assistant remembers
 * the user's choices per tenant, user and assistant (mcp-preferences.ts).
 */
export function useToolChoices(partner: ChatPartner, testDraftSpecialists = false) {
  const { tenant, user, can } = useAppContext();
  // A model without tool calling never receives any tool: the backend drops
  // MCP servers, capabilities and loopback tools alike. Every tool row then
  // reads as unavailable for that reason, unless a more specific one applies.
  // A partner without a model cannot answer at all, so it is not gated here.
  const modelSupportsTools =
    partner.completionModel == null || modelSupportsToolCalling(partner.completionModel);
  const allCapabilities = useMemo(() => chatCapabilities(partner, can), [partner, can]);
  const capabilities = allCapabilities.map((capability) =>
    modelSupportsTools ? capability : withoutToolCalling(capability)
  );
  const mcpServers = useMemo(() => chatPartnerMcpServers(partner), [partner]);
  const offeredIds = useMemo(
    () => [
      ...mcpServers.map((server) => server.id),
      ...allCapabilities.map((capability) => `capability:${capability.purpose}`)
    ],
    [mcpServers, allCapabilities]
  );
  const preferenceContext = useMemo(
    () =>
      partner.type === "default-assistant"
        ? { tenantId: tenant.id, userId: user.id, assistantId: partner.id }
        : null,
    [partner.type, partner.id, tenant.id, user.id]
  );
  const readPreferenceSnapshot = useCallback(
    () => (preferenceContext ? readMcpPreferencesRaw(preferenceContext) : null),
    [preferenceContext]
  );
  const rawPreferences = useSyncExternalStore(subscribeMcpPreferences, readPreferenceSnapshot);
  const savedPreferences = useMemo(() => parseMcpPreferences(rawPreferences), [rawPreferences]);
  const defaultDisabledPreferenceIds = useMemo(
    () => [
      ...defaultDisabledMcpServerIds(partner),
      ...defaultDisabledCapabilities(partner).map((purpose) => `capability:${purpose}`)
    ],
    [partner]
  );
  const [autoAcceptTools, setAutoAcceptTools] = useState(autoAcceptToolsPreference);
  const [selection, setSelection] = useState<McpServerPreferences | null>(null);
  const disabledIds = useMemo(
    () =>
      new Set(
        initialDisabledMcpServerIds({
          availableServerIds: offeredIds,
          defaultDisabledServerIds: defaultDisabledPreferenceIds,
          preferences: selection ?? savedPreferences
        })
      ),
    [selection, offeredIds, defaultDisabledPreferenceIds, savedPreferences]
  );
  const activeDisabledMcpServerIds = useMemo(
    () => pruneDisabledMcpServerIds(disabledIds, mcpServers),
    [disabledIds, mcpServers]
  );
  const disabledCapabilities = useMemo(
    () =>
      new Set(
        allCapabilities
          .filter(({ purpose }) => disabledIds.has(`capability:${purpose}`))
          .map(({ purpose }) => purpose)
      ),
    [allCapabilities, disabledIds]
  );

  function setDisabledTools(next: DisabledTools) {
    const disabled = new Set([
      ...next.serverIds,
      ...[...next.capabilities].map((purpose) => `capability:${purpose}`)
    ]);
    // A snapshot from this conversation must not override unrelated choices
    // made in another tab or turn a default into a permanent preference.
    const changed = offeredIds.filter((id) => disabled.has(id) !== disabledIds.has(id));
    if (!changed.length) return;
    // Once edited, keep this conversation's choices stable across other tabs.
    setSelection((current) => updateMcpPreferences(current ?? savedPreferences, changed, disabled));
    if (preferenceContext) saveMcpServerPreferences(preferenceContext, changed, disabled);
  }

  useEffect(() => {
    try {
      window.localStorage.setItem(
        AUTO_ACCEPT_TOOLS_STORAGE_KEY,
        autoAcceptTools ? "true" : "false"
      );
    } catch {
      // Ignore preference persistence failures.
    }
  }, [autoAcceptTools]);

  return {
    /** False when the partner's model cannot call tools: every tool is unavailable. */
    modelSupportsTools,
    hasSpecialists:
      modelSupportsTools &&
      (testDraftSpecialists ? !!partner.hasConfiguredSpecialists : !!partner.specialists?.length),
    /** Capabilities offered in the composer. */
    capabilities,
    disabledCapabilities,
    setDisabledTools,
    mcpServers,
    /** Disabled MCP servers among those the partner offers. */
    disabledMcpServerIds: activeDisabledMcpServerIds,
    autoAcceptTools,
    setAutoAcceptTools
  };
}
