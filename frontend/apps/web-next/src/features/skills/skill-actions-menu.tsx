import { MoreMenu } from "@astryxdesign/core/MoreMenu";
import { Trash2 } from "lucide-react";
import { useTranslations } from "use-intl";

export function SkillActionsMenu({
  name,
  onRemove,
  disabled = false
}: {
  name: string;
  onRemove: () => void;
  disabled?: boolean;
}) {
  const t = useTranslations();
  return (
    <MoreMenu
      label={t("ui_more_actions_for", { name })}
      alignment="end"
      items={[
        {
          label: t("organization_skills_remove_action"),
          variant: "destructive",
          icon: <Trash2 aria-hidden="true" />,
          isDisabled: disabled,
          onClick: onRemove
        }
      ]}
    />
  );
}
