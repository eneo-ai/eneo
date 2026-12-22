import { Button } from "@astryxdesign/core/Button";
import { Popover } from "@astryxdesign/core/Popover";
import { Text } from "@astryxdesign/core/Text";
import { Info } from "lucide-react";
import { useTranslations } from "use-intl";

// Older conversations and restored drafts can contain an explicit, read-only
// sketch request in either language. New proposals use the internal tool.
export const hasSketchRequest = (text: string) => text.includes("[flow-sketch]");

export function SketchInstructions({ request, sent = false }: { request: string; sent?: boolean }) {
  const t = useTranslations();
  return (
    <Popover
      placement="above"
      alignment="center"
      width={320}
      label={t("flows_chat_sketch_label")}
      closeButtonLabel={t("close")}
      content={
        <div className="max-h-[50dvh] overflow-auto text-sm break-words">
          {request && (
            <Text weight="semibold" display="block">
              {t("flows_chat_sketch_instructions")}
            </Text>
          )}
          {request}
          {!sent && (
            <Text display="block" className="mt-2" size="sm">
              {t("flows_chat_sketch_remove")}
            </Text>
          )}
        </div>
      }
    >
      <Button
        label={t(sent ? "flows_chat_sketch_label" : "flows_chat_sketch_info")}
        size="sm"
        variant={sent ? "secondary" : "ghost"}
        className="h-8 pointer-coarse:h-11"
        icon={sent ? <Info aria-hidden /> : undefined}
      />
    </Popover>
  );
}
