import { Button } from "@astryxdesign/core/Button";
import { IconButton } from "@astryxdesign/core/IconButton";
import { Switch } from "@astryxdesign/core/Switch";
import { Plug, ShieldCheck, Workflow, X } from "lucide-react";
import { useTranslations } from "use-intl";
import { useState } from "react";
import { CAPABILITIES, readinessKey, type Capability } from "@/features/capabilities/capabilities";
import type { Schema } from "@/lib/api/models";
import type { ChatPartner, ConversationBody } from "@/lib/chat/types";
import { cn } from "@/lib/utils";
import type { ChatCapability } from "./chat-capabilities";
import { ComposerPanel } from "./composer-panel";

export type McpServerSummary = Pick<
  Schema<"MCPServerPublicDict">,
  "id" | "name" | "description" | "icon_url"
> & { is_enabled?: boolean };

/**
 * Why a server cannot be used in this conversation, or null. An administrator
 * deactivating it is the more specific reason; otherwise a model without tool
 * calling makes every server unavailable, since the backend attaches none.
 */
export function mcpServerUnavailableReason(
  server: McpServerSummary,
  modelSupportsTools: boolean
): "server_disabled" | "model_no_tool_calling" | null {
  if (server.is_enabled === false) return "server_disabled";
  return modelSupportsTools ? null : "model_no_tool_calling";
}

export function chatPartnerMcpServers(partner: ChatPartner): McpServerSummary[] {
  if (partner.effectiveConfig?.mcp_enforced) {
    return (partner.effectiveConfig.available_mcp_servers ?? []).filter(
      (server) => server.purpose === "general"
    );
  }
  return (partner.mcpServers ?? []).filter((server) => server.purpose === "general");
}

export function defaultDisabledMcpServerIds(partner: ChatPartner): string[] {
  return partner.effectiveConfig?.default_disabled_mcp_server_ids ?? [];
}

export function pruneDisabledMcpServerIds(
  disabledServerIds: Set<string>,
  servers: McpServerSummary[]
): Set<string> {
  const validIds = new Set(servers.map((server) => server.id));
  return new Set([...disabledServerIds].filter((id) => validIds.has(id)));
}

/** Capabilities that will be offered: switched on and available. */
export function activeCapabilityCount(
  capabilities: ChatCapability[],
  disabledCapabilities: Set<Capability>
): number {
  return capabilities.filter(
    (capability) => capability.available && !disabledCapabilities.has(capability.purpose)
  ).length;
}

/** Servers that will be called: switched on and available (an unavailable server is off regardless). */
export function activeMcpServerCount(
  servers: McpServerSummary[],
  disabledServerIds: Set<string>,
  modelSupportsTools = true
): number {
  return servers.filter(
    (server) =>
      !disabledServerIds.has(server.id) &&
      mcpServerUnavailableReason(server, modelSupportsTools) === null
  ).length;
}

function hasToolsRequiringApproval(
  servers: McpServerSummary[],
  capabilities: ChatCapability[],
  hasSpecialists = false
) {
  return servers.length > 0 || capabilities.length > 0 || hasSpecialists;
}

export function mcpConversationOptions({
  servers,
  capabilities,
  disabledServerIds,
  hasSpecialists = false,
  autoAcceptTools,
  supportsToolApproval
}: {
  hasSpecialists?: boolean;
  servers: McpServerSummary[];
  /** Web search, image generation, …: external tools the backend asks approval for too. */
  capabilities: ChatCapability[];
  disabledServerIds: Set<string>;
  autoAcceptTools: boolean;
  /** False for a group chat: the backend refuses an approval request there. */
  supportsToolApproval: boolean;
}): Pick<ConversationBody, "require_tool_approval" | "disabled_mcp_server_ids"> {
  const disabledIds = [...disabledServerIds].filter((id) =>
    servers.some((server) => server.id === id)
  );
  return {
    require_tool_approval:
      supportsToolApproval &&
      hasToolsRequiringApproval(servers, capabilities, hasSpecialists) &&
      !autoAcceptTools
        ? true
        : undefined,
    disabled_mcp_server_ids: disabledIds.length > 0 ? disabledIds : undefined
  };
}

/**
 * A tool's row: its switch, centred in the 44 px a touch screen gives it (the
 * theme's minimum height, which Astryx fills from the top), and a description
 * under the label's text, past the icon (28 px, 4 px margin, the label's 4 px gap).
 */
const ROW_CLASS =
  "py-1.5 pe-1 [&>.astryx-switch-field]:flex [&>.astryx-switch-field]:flex-col [&>.astryx-switch-field]:justify-center [&_label+span]:ps-9";
/**
 * A row's icon, set in the switch's label (Astryx's `labelIcon`) so it sits on
 * the label's line: beside the label, a description under it pulled them apart.
 */
const ROW_ICON_CLASS =
  "bg-ax-muted text-ax-text-secondary rounded-ax-inner me-1 flex size-7 shrink-0 items-center justify-center overflow-hidden text-xs font-semibold";

function ToolGroup({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <div className="flex flex-col gap-0.5 py-1">
      <p className="text-ax-text-secondary text-xs font-semibold">{title}</p>
      <ul aria-label={title} className="flex flex-col">
        {children}
      </ul>
    </div>
  );
}

export type DisabledTools = {
  capabilities: Set<Capability>;
  serverIds: Set<string>;
};

export type ChatToolsProps = {
  flowSketch?: { enabled: boolean; onChange: (enabled: boolean) => void };
  hasSpecialists?: boolean;
  capabilities?: ChatCapability[];
  disabledCapabilities?: Set<Capability>;
  servers?: McpServerSummary[];
  disabledServerIds?: Set<string>;
  autoAcceptTools: boolean;
  /** Whether the partner's model can call tools at all; false renders every row unavailable. */
  modelSupportsTools?: boolean;
  onDisabledToolsChange?: (next: DisabledTools) => void;
  onAutoAcceptToolsChange: (next: boolean) => void;
};

/** How many capabilities and servers the chat offers, and how many of them are on. */
export function toolCounts({
  flowSketch,
  capabilities = [],
  disabledCapabilities = new Set(),
  servers = [],
  disabledServerIds = new Set(),
  modelSupportsTools = true
}: ChatToolsProps): { total: number; active: number } {
  return {
    total: capabilities.length + servers.length + Number(!!flowSketch),
    active:
      Number(modelSupportsTools && !!flowSketch?.enabled) +
      activeCapabilityCount(capabilities, disabledCapabilities) +
      activeMcpServerCount(servers, disabledServerIds, modelSupportsTools)
  };
}

/**
 * What the Verktyg panel shows: a switch per capability (web search, image
 * generation, …) and per MCP server, all on / all off, plus whether tools
 * run without asking for approval. When the partner's model cannot call
 * tools, the backend attaches nothing: every row is then rendered
 * unavailable and the run-automatically choice is hidden, since there is no
 * tool call for it to govern.
 */
export function ToolsPanel({
  flowSketch,
  capabilities = [],
  disabledCapabilities = new Set(),
  servers = [],
  disabledServerIds = new Set(),
  autoAcceptTools,
  modelSupportsTools = true,
  hasSpecialists,
  onDisabledToolsChange,
  onAutoAcceptToolsChange,
  stacked,
  tabbed = false,
  onClose
}: ChatToolsProps & {
  /** In a phone's sheet: the sheet scrolls, so the list has no height of its own. */
  stacked: boolean;
  /** Under a tab that already names the panel: no title, padding or close button here. */
  tabbed?: boolean;
  onClose?: () => void;
}) {
  const t = useTranslations();
  const { total, active } = toolCounts({
    flowSketch,
    capabilities,
    disabledCapabilities,
    servers,
    disabledServerIds,
    autoAcceptTools,
    modelSupportsTools,
    onAutoAcceptToolsChange
  });

  function setCapability(purpose: Capability, enabled: boolean) {
    const next = new Set(disabledCapabilities);
    if (enabled) next.delete(purpose);
    else next.add(purpose);
    onDisabledToolsChange?.({ capabilities: next, serverIds: disabledServerIds });
  }

  function setServer(id: string, enabled: boolean) {
    const next = new Set(disabledServerIds);
    if (enabled) next.delete(id);
    else next.add(id);
    onDisabledToolsChange?.({ capabilities: disabledCapabilities, serverIds: next });
  }

  // All-on / all-off only sweeps the rows that can be used.
  function setAll(enabled: boolean) {
    if (!modelSupportsTools) return;
    flowSketch?.onChange(enabled);
    const next = {
      capabilities: new Set(disabledCapabilities),
      serverIds: new Set(disabledServerIds)
    };
    for (const { available, purpose } of capabilities) {
      if (!available) continue;
      if (enabled) next.capabilities.delete(purpose);
      else next.capabilities.add(purpose);
    }
    for (const server of servers) {
      if (mcpServerUnavailableReason(server, modelSupportsTools) !== null) continue;
      if (enabled) next.serverIds.delete(server.id);
      else next.serverIds.add(server.id);
    }
    onDisabledToolsChange?.(next);
  }

  return (
    <div className={cn("flex min-h-0 flex-col", tabbed ? "flex-auto" : stacked && "p-4")}>
      <div className="border-ax-border flex shrink-0 flex-col gap-1 border-b pb-2">
        {!tabbed && (
          <div className="flex items-center justify-between gap-3">
            <p className="text-sm font-semibold">{t("chat_tools")}</p>
            {onClose && (
              <IconButton
                label={t("close")}
                icon={<X aria-hidden="true" />}
                variant="ghost"
                onClick={onClose}
              />
            )}
          </div>
        )}
        <div className="text-ax-text-secondary flex items-center justify-between gap-2 text-xs">
          <span role={total > 1 ? "status" : undefined}>
            {total > 0 && t("chat_tools_active_count", { active, total })}
          </span>
          {total > 1 && modelSupportsTools && (
            // Never disabled: a button that disables itself when pressed
            // would drop keyboard focus. Pressing it again changes nothing.
            <span className="flex items-center gap-1">
              <Button
                label={t("mcp_all_on")}
                variant="ghost"
                size="sm"
                onClick={() => setAll(true)}
              />
              <Button
                label={t("mcp_all_off")}
                variant="ghost"
                size="sm"
                onClick={() => setAll(false)}
              />
            </span>
          )}
        </div>
        {!modelSupportsTools && (
          <p className="text-ax-warning text-xs">{t(readinessKey("model_no_tool_calling"))}</p>
        )}
      </div>

      <div
        className={cn(
          "flex flex-col",
          // Under a tab, the room above the pill is the only limit.
          !stacked && "scroll-fade min-h-0 flex-auto overflow-y-auto",
          !stacked && !tabbed && "max-h-72"
        )}
      >
        {(flowSketch || capabilities.length > 0) && (
          <ToolGroup title={t("capabilities")}>
            {flowSketch && (
              <li className={ROW_CLASS}>
                <Switch
                  label={t("flows_chat_sketch_function")}
                  labelIcon={
                    <span aria-hidden="true" className={ROW_ICON_CLASS}>
                      <Workflow className="size-4" />
                    </span>
                  }
                  description={t(
                    modelSupportsTools
                      ? "flows_chat_sketch_description"
                      : readinessKey("model_no_tool_calling")
                  )}
                  labelPosition="start"
                  labelSpacing="spread"
                  size="sm"
                  value={modelSupportsTools && flowSketch.enabled}
                  isDisabled={!modelSupportsTools}
                  onChange={flowSketch.onChange}
                />
              </li>
            )}
            {capabilities.map((capability) => {
              const Icon = CAPABILITIES.find((item) => item.purpose === capability.purpose)?.icon;
              return (
                <li key={capability.purpose} className={ROW_CLASS}>
                  {/* An unavailable capability is off whatever the switch
                      says; its reason replaces the description. */}
                  <Switch
                    label={t(capability.purpose)}
                    labelIcon={
                      <span aria-hidden="true" className={ROW_ICON_CLASS}>
                        {Icon ? <Icon className="size-4" /> : null}
                      </span>
                    }
                    description={
                      !capability.available
                        ? t(readinessKey(capability.reason))
                        : flowSketch && capability.purpose === "charts"
                          ? t("flows_chat_charts_description")
                          : undefined
                    }
                    labelPosition="start"
                    labelSpacing="spread"
                    size="sm"
                    value={capability.available && !disabledCapabilities.has(capability.purpose)}
                    isDisabled={!capability.available}
                    onChange={(value) => setCapability(capability.purpose, value)}
                  />
                </li>
              );
            })}
          </ToolGroup>
        )}

        {servers.length > 0 && (
          <ToolGroup title={t("mcp_servers")}>
            {servers.map((server) => {
              const reason = mcpServerUnavailableReason(server, modelSupportsTools);
              return (
                <li key={server.id} className={ROW_CLASS}>
                  {/* An unavailable server is off whatever the switch says: the
                      backend never calls it. The reason replaces the description. */}
                  <Switch
                    label={server.name}
                    labelIcon={
                      <span aria-hidden="true" className={ROW_ICON_CLASS}>
                        {server.icon_url ? (
                          <img src={server.icon_url} alt="" className="size-full object-cover" />
                        ) : (
                          server.name.charAt(0).toUpperCase()
                        )}
                      </span>
                    }
                    description={
                      reason ? t(readinessKey(reason)) : (server.description ?? undefined)
                    }
                    labelPosition="start"
                    labelSpacing="spread"
                    size="sm"
                    value={reason === null && !disabledServerIds.has(server.id)}
                    isDisabled={reason !== null}
                    onChange={(value) => setServer(server.id, value)}
                  />
                </li>
              );
            })}
          </ToolGroup>
        )}
      </div>

      {hasSpecialists && (
        <p className="text-ax-text-secondary text-sm">{t("assistant_delegated_tools")}</p>
      )}
      {modelSupportsTools && hasToolsRequiringApproval(servers, capabilities, hasSpecialists) && (
        <div className="border-ax-border flex shrink-0 items-start gap-2.5 border-t pt-2">
          <ShieldCheck
            aria-hidden="true"
            className="text-ax-text-secondary mt-0.5 size-5 shrink-0"
          />
          <div className="min-w-0 flex-1">
            <Switch
              label={t(flowSketch ? "flows_chat_auto_tools" : "mcp_run_tools_automatically")}
              description={
                flowSketch
                  ? t("flows_chat_auto_tools_scope")
                  : t(autoAcceptTools ? "auto_accept_tools_on" : "auto_accept_tools_off")
              }
              labelPosition="start"
              labelSpacing="spread"
              size="sm"
              value={autoAcceptTools}
              onChange={onAutoAcceptToolsChange}
            />
          </div>
        </div>
      )}
    </div>
  );
}

/**
 * The composer's Verktyg pill, for a chat without Skills: the count of what
 * is on, and the tools panel in a popover (a bottom sheet on phones). One
 * control however many functions the tenant offers. The personal chat shows
 * the same panel as a tab beside its Skills (ChatSkills).
 */
export function ChatTools(props: ChatToolsProps) {
  const t = useTranslations();
  const [open, setOpen] = useState(false);
  const { total, active } = toolCounts(props);
  if (total === 0 && !props.hasSpecialists) return null;

  return (
    <ComposerPanel
      icon={Plug}
      text={t("chat_tools")}
      name={t("chat_tools_named", {
        status: total
          ? t("chat_tools_active_count", { active, total })
          : t("assistant_delegated_tools")
      })}
      count={active}
      label={t("chat_tools")}
      open={open}
      onOpenChange={setOpen}
      width={320}
      sheetHeight="hug"
    >
      {({ stacked, onClose }) => <ToolsPanel {...props} stacked={stacked} onClose={onClose} />}
    </ComposerPanel>
  );
}
