import { Banner } from "@astryxdesign/core/Banner";
import { Link } from "@astryxdesign/core/Link";
import { Text } from "@astryxdesign/core/Text";
import { useTranslations } from "use-intl";

/** Why a crawl can miss content, with a link to request an integration instead. */
export function CrawlLimitationsBanner({
  integrationRequestFormUrl
}: {
  integrationRequestFormUrl: string;
}) {
  const t = useTranslations();

  return (
    <Banner
      role="status"
      status="info"
      title={t("limitations")}
      description={
        <span className="flex flex-col items-start gap-1">
          {/* A banner's description is set a step smaller than a link: the text
              takes the link's size, and keeps the banner's own colour. */}
          <Text type="body" color="inherit">
            {t("crawl_limitations_description")}
          </Text>
          <Link href={integrationRequestFormUrl} isExternalLink hasUnderline>
            {t("request_integrations_feedback")}
          </Link>
        </span>
      }
    />
  );
}

/** Dismissable beta notice above the integrations list. */
export function IntegrationsBetaNotice({
  integrationRequestFormUrl
}: {
  integrationRequestFormUrl: string;
}) {
  const t = useTranslations();

  return (
    <Banner
      role="status"
      status="info"
      title={t("beta_version")}
      isDismissable
      dismissLabel={t("dismiss")}
      description={
        <span>
          <Text type="body" color="inherit">
            {t("integrations_beta_notice")}
          </Text>{" "}
          <Link href={integrationRequestFormUrl} isExternalLink hasUnderline>
            {t("request_integrations_feedback")}
          </Link>
        </span>
      }
    />
  );
}
