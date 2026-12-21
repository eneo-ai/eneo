import { History } from "lucide-react";
import { useTranslations } from "use-intl";
import { useState } from "react";
import { SettingsGroup, SettingsRow } from "@/components/composites/settings-rows";
import { useEditorField } from "@/features/spaces/resource-editor";
import { Button } from "@/components/ui/button";
import { Textarea } from "@/components/ui/textarea";
import { formatDateTime } from "@/lib/format";
import { PromptVersionDialog } from "@/features/prompts/prompt-version-dialog";
import { promptDraftsMatch, type PromptDraft } from "@/features/prompts/prompt-draft";
import type { App } from "../apps";

export function InstructionsSection({ app }: { app: App }) {
  const t = useTranslations();
  const [showHistory, setShowHistory] = useState(false);

  const savedText = app.prompt?.text ?? "";
  const savedDescription = app.prompt?.description ?? "";
  const prompt = useEditorField<PromptDraft>({
    key: "app-prompt",
    value: { kind: "server", text: savedText, description: savedDescription },
    equals: promptDraftsMatch,
    patch: (value) => ({
      prompt: {
        text: value.text,
        ...(value.kind === "manual" ? {} : { description: value.description })
      }
    })
  });

  return (
    <SettingsGroup
      title={t("instructions")}
      headerEnd={
        <Button type="button" variant="ghost" size="sm" onClick={() => setShowHistory(true)}>
          <History className="size-4" /> {t("show_prompt_history")}
        </Button>
      }
    >
      <SettingsRow
        title={t("prompt")}
        description={t("app_prompt_description")}
        htmlFor="app-prompt"
      >
        <Textarea
          id="app-prompt"
          value={prompt.value.text}
          rows={6}
          onChange={(event) => {
            const text = event.target.value;
            prompt.setValue({ kind: "manual", text });
          }}
        />
      </SettingsRow>
      <PromptVersionDialog
        resource={{ type: "app", id: app.id }}
        open={showHistory}
        onOpenChange={setShowHistory}
        onUseVersion={(version) => {
          const value: PromptDraft = {
            kind: "annotated",
            text: version.text,
            description: t("prompt_restored_from_date", {
              date: version.created_at ? formatDateTime(version.created_at) : t("unknown")
            })
          };
          prompt.setValue(value);
        }}
      />
    </SettingsGroup>
  );
}
