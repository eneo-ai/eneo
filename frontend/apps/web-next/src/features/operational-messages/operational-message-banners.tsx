import { Banner } from "@astryxdesign/core/Banner";
import { useTranslations } from "use-intl";
import { cn } from "@/lib/utils";
import type { OperationalMessageBanner } from "./operational-messages";

// Kept apart from the signed-in banners: the public widget renders these
// from its own configuration and must not load the app's API client.

/**
 * Operational messages as a stack of banners, in the order given (warnings
 * first, then the newest). A warning is urgent, so it is an alert; an info
 * message is a status. Neither moves focus or can be dismissed. Each says its
 * severity in words, so colour and icon are not the only signal. The text is
 * the administrator's, rendered as plain text. Without messages nothing shows.
 */
export function OperationalMessageBanners({
  messages,
  className
}: {
  messages: OperationalMessageBanner[] | undefined;
  className?: string;
}) {
  const t = useTranslations();
  if (!messages || messages.length === 0) return null;
  return (
    <div data-operational-messages="" className={cn("m-3 flex flex-col gap-2 lg:m-4", className)}>
      {messages.map((message) => (
        <Banner
          key={message.id}
          role={message.severity === "warning" ? "alert" : "status"}
          status={message.severity === "warning" ? "warning" : "info"}
          title={
            message.severity === "warning"
              ? t("operational_messages_severity_warning")
              : t("operational_messages_severity_info")
          }
          description={<span className="break-words whitespace-pre-line">{message.message}</span>}
          collapsible={false}
        />
      ))}
    </div>
  );
}
