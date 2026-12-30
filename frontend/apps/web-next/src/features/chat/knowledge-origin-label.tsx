import { Folder, Globe } from "lucide-react";
import { useTranslations } from "use-intl";
import { VENDOR, VendorIcon } from "@/features/knowledge/integrations/vendor";
import type { KnowledgeOrigin } from "@/lib/chat/types";
import { cn } from "@/lib/utils";

const KIND_LABEL: Record<KnowledgeOrigin["kind"], string> = {
  collection: "space_knowledge_type_collection",
  website: "space_knowledge_type_website",
  sharepoint: VENDOR.sharepoint.name,
  confluence: VENDOR.confluence.name
};

function KindIcon({ kind, size }: { kind: KnowledgeOrigin["kind"]; size: number }) {
  if (kind === "collection") return <Folder aria-hidden="true" size={size} />;
  if (kind === "website") return <Globe aria-hidden="true" size={size} />;
  return <VendorIcon type={kind} size={size} />;
}

/**
 * A knowledge source's icon and name, for a flex row. The icon shows the kind
 * (folder, globe, SharePoint's logo), so a screen reader hears it in words.
 */
export function KnowledgeOriginLabel({
  origin,
  iconSize,
  iconClassName,
  nameClassName
}: {
  origin: KnowledgeOrigin;
  iconSize: number;
  iconClassName?: string;
  nameClassName?: string;
}) {
  const t = useTranslations();
  return (
    <>
      {/* As tall as a line, so the icon stays by the first line of a name that wraps. */}
      <span className={cn("flex h-[1lh] shrink-0 items-center", iconClassName)}>
        <KindIcon kind={origin.kind} size={iconSize} />
      </span>
      {/* `relative`: placed against the page, the hidden word would make the page scroll too. */}
      <span className={cn("relative", nameClassName)}>
        <span className="sr-only">{t(KIND_LABEL[origin.kind])}: </span>
        {origin.name}
      </span>
    </>
  );
}
