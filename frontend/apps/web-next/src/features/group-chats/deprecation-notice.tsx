import { Banner } from "@astryxdesign/core/Banner";
import { Link } from "@astryxdesign/core/Link";
import { useLocale, useTranslations } from "use-intl";
import { docsUrl } from "@/lib/docs";
import { cn } from "@/lib/utils";

/** The specialists guide on the docs site, in a new tab. */
function SpecialistsGuideLink() {
  const t = useTranslations();
  const locale = useLocale();
  return (
    <Link
      href={docsUrl("guides/assistant-specialists", locale)}
      isExternalLink
      hasUnderline
      newTabLabel={t("chat_opens_in_new_tab")}
    >
      {t("group_chat_deprecation_link")}
    </Link>
  );
}

/**
 * Group chats keep working, but assistants with specialists are where new
 * features go. A state that lasts, shown on every visit: no live region, so
 * it is read where it stands and never announced or focused.
 */
export function GroupChatDeprecationBanner() {
  const t = useTranslations();
  return (
    <Banner
      status="info"
      title={t("group_chat_deprecation_title")}
      description={
        <span>
          {t("group_chat_deprecation_body")} <SpecialistsGuideLink />
        </span>
      }
    />
  );
}

/** The same news in one line, for a group chat's conversation. */
export function GroupChatDeprecationLine({ className }: { className?: string }) {
  const t = useTranslations();
  return (
    <p className={cn("text-ax-text-secondary text-center text-sm", className)}>
      {t("group_chat_deprecation_line")} <SpecialistsGuideLink />
    </p>
  );
}
