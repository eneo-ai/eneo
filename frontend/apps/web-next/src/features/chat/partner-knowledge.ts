import { groupIntegrationSources } from "@/features/knowledge/integrations/sources";
import type { IntegrationKnowledge } from "@/features/knowledge/knowledge";
import type { Schema } from "@/lib/api/models";
import type { KnowledgeOrigin } from "@/lib/chat/types";

type WithKnowledge = {
  groups?: Pick<Schema<"CollectionPublic">, "id" | "name">[] | null;
  websites?: Pick<Schema<"WebsitePublic">, "id" | "name" | "url">[] | null;
  integration_knowledge_list?: IntegrationKnowledge[] | null;
};

/**
 * What an assistant searches, for the composer, named sources and activity
 * steps. What was imported from SharePoint together is one source here too,
 * under the name it has on the knowledge page.
 */
export function partnerKnowledge(assistant: WithKnowledge): KnowledgeOrigin[] {
  return [
    ...(assistant.groups ?? []).map((group) => ({
      id: group.id,
      name: group.name,
      kind: "collection" as const
    })),
    ...(assistant.websites ?? []).map((website) => ({
      id: website.id,
      name: website.name?.trim() || website.url,
      kind: "website" as const
    })),
    ...groupIntegrationSources(assistant.integration_knowledge_list ?? []).map((source) => ({
      id: source.id,
      name: source.name,
      kind: source.integrationType,
      itemIds: source.items.map((item) => item.id)
    }))
  ];
}
