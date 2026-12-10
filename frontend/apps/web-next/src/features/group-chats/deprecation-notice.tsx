import { Banner } from "@astryxdesign/core/Banner";
import { Link } from "@astryxdesign/core/Link";
import { Text } from "@astryxdesign/core/Text";
import { useLocale, useTranslations } from "use-intl";
import { docsUrl } from "@/lib/docs";
import { cn } from "@/lib/utils";

/**
 * The specialists guide on the docs site, in a new tab. A 44 px target on
 * touch, so it sits on a row of its own or beside the text, never inside a
 * wrapped line it would stretch.
 */
function SpecialistsGuideLink() {
  const t = useTranslations();
  const locale = useLocale();
  return (
    <Link
      href={docsUrl("guides/assistant-specialists", locale)}
      isExternalLink
      hasUnderline
      newTabLabel={t("chat_opens_in_new_tab")}
      className="inline-flex min-h-6 items-center pointer-coarse:min-h-11"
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
        <span className="flex flex-col items-start gap-1">
          {/* A banner's description is set a step smaller than a link: the text
              takes the link's size, and keeps the banner's own colour. */}
          <Text type="body" color="inherit">
            {t("group_chat_deprecation_body")}
          </Text>
          <SpecialistsGuideLink />
        </span>
      }
    />
  );
}

/**
 * The same news in one line, for a group chat's conversation. The link
 * follows the sentence and moves under it, still centred, when both do not fit.
 */
export function GroupChatDeprecationLine({ className }: { className?: string }) {
  const t = useTranslations();
  return (
    <p
      className={cn(
        "text-ax-text-secondary flex flex-wrap items-center justify-center gap-x-1 text-center text-sm",
        className
      )}
    >
      <span>{t("group_chat_deprecation_line")}</span> <SpecialistsGuideLink />
    </p>
  );
}
