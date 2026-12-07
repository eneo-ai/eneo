import { describe, expect, it } from "vitest";
import type { Schema } from "@/lib/api/models";
import type { ChatPartner } from "@/lib/chat/types";
import {
  activeMcpServerCount,
  chatPartnerMcpServers,
  defaultDisabledMcpServerIds,
  mcpConversationOptions,
  mcpServerUnavailableReason,
  pruneDisabledMcpServerIds
} from "./mcp-controls";

const server = (id: string, name = id): Schema<"MCPServerPublicDict"> => ({
  id,
  name,
  description: null,
  http_url: null,
  http_auth_type: null,
  purpose: "general",
  is_enabled: true,
  readiness_reason: null,
  tags: null,
  icon_url: null,
  security_classification: null,
  tools: []
});

const basePartner: ChatPartner = {
  type: "assistant",
  id: "assistant-1",
  name: "Assistant"
};
const baseConfig: Schema<"EffectiveConfigPublic"> = {
  models_enforced: false,
  available_models: [],
  locked_model: null,
  default_model: null,
  mcp_enforced: false,
  available_mcp_servers: [],
  default_disabled_mcp_server_ids: [],
  prompt_locked: false,
  default_reasoning_effort: null,
  reasoning_effort_user_configurable: false
};

describe("MCP chat controls", () => {
  it("uses governance MCP servers when the policy enforces MCP", () => {
    const policyServer = server("policy");
    const partner: ChatPartner = {
      ...basePartner,
      mcpServers: [server("assistant")],
      effectiveConfig: {
        ...baseConfig,
        mcp_enforced: true,
        available_mcp_servers: [policyServer],
        default_disabled_mcp_server_ids: ["policy"],
        models_enforced: false,
        available_models: [],
        locked_model: null,
        default_model: null,
        prompt_locked: false
      }
    };

    expect(chatPartnerMcpServers(partner)).toEqual([policyServer]);
    expect(defaultDisabledMcpServerIds(partner)).toEqual(["policy"]);
  });

  it("falls back to the partner MCP servers when MCP is not enforced", () => {
    const assistantServer = server("assistant");
    const partner: ChatPartner = {
      ...basePartner,
      mcpServers: [assistantServer],
      effectiveConfig: {
        ...baseConfig,
        mcp_enforced: false,
        available_mcp_servers: [server("policy")],
        default_disabled_mcp_server_ids: [],
        models_enforced: false,
        available_models: [],
        locked_model: null,
        default_model: null,
        prompt_locked: false
      }
    };

    expect(chatPartnerMcpServers(partner)).toEqual([assistantServer]);
  });

  it("keeps capability providers out of the generic MCP server picker", () => {
    const capability = { ...server("image-provider"), purpose: "image_generation" };
    expect(
      chatPartnerMcpServers({ ...basePartner, mcpServers: [server("general"), capability] })
    ).toEqual([server("general")]);
  });

  it("prunes disabled ids to available servers and counts active servers", () => {
    const servers = [server("a"), server("b")];
    const disabled = pruneDisabledMcpServerIds(new Set(["a", "missing"]), servers);

    expect([...disabled]).toEqual(["a"]);
    expect(activeMcpServerCount(servers, disabled)).toBe(1);
  });

  it("counts no server as active when the model cannot call tools", () => {
    const servers = [server("a"), { ...server("b"), is_enabled: false }];
    expect(mcpServerUnavailableReason(servers[0]!, true)).toBeNull();
    expect(mcpServerUnavailableReason(servers[0]!, false)).toBe("model_no_tool_calling");
    // An administrator's deactivation is the more specific reason.
    expect(mcpServerUnavailableReason(servers[1]!, false)).toBe("server_disabled");
    expect(activeMcpServerCount(servers, new Set())).toBe(1);
    expect(activeMcpServerCount(servers, new Set(), false)).toBe(0);
  });

  it("builds conversation MCP request options from auto-accept and disabled servers", () => {
    const servers = [server("a"), server("b")];

    expect(
      mcpConversationOptions({
        servers,
        capabilities: [],
        disabledServerIds: new Set(["a", "missing"]),
        autoAcceptTools: false,
        supportsToolApproval: true
      })
    ).toEqual({
      require_tool_approval: true,
      disabled_mcp_server_ids: ["a"]
    });

    expect(
      mcpConversationOptions({
        servers,
        capabilities: [],
        disabledServerIds: new Set(),
        autoAcceptTools: true,
        supportsToolApproval: true
      })
    ).toEqual({
      require_tool_approval: undefined,
      disabled_mcp_server_ids: undefined
    });
  });

  it("applies approval preferences when only a specialist can use tools", () => {
    const options = {
      servers: [],
      capabilities: [],
      disabledServerIds: new Set<string>(),
      autoAcceptTools: false,
      supportsToolApproval: true
    };
    expect(mcpConversationOptions(options).require_tool_approval).toBeUndefined();
    expect(mcpConversationOptions({ ...options, hasSpecialists: true }).require_tool_approval).toBe(
      true
    );
    expect(
      mcpConversationOptions({ ...options, hasSpecialists: true, autoAcceptTools: true })
        .require_tool_approval
    ).toBeUndefined();
  });

  it("does not request tool approval for partners that do not support it", () => {
    expect(
      mcpConversationOptions({
        servers: [server("a")],
        capabilities: [],
        disabledServerIds: new Set(),
        autoAcceptTools: false,
        supportsToolApproval: false
      }).require_tool_approval
    ).toBeUndefined();
  });

  it("asks before a capability runs, as before a server, when tools do not run automatically", () => {
    // Web search and image generation are external tools: the backend asks for them too.
    const options = (autoAcceptTools: boolean) =>
      mcpConversationOptions({
        servers: [],
        capabilities: [{ purpose: "web_search", available: true, reason: null }],
        disabledServerIds: new Set(),
        autoAcceptTools,
        supportsToolApproval: true
      }).require_tool_approval;
    expect(options(false)).toBe(true);
    expect(options(true)).toBeUndefined();
  });
});
