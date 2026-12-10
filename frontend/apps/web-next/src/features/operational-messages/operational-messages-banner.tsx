import { useQuery } from "@tanstack/react-query";
import { browserApi } from "@/lib/api/browser";
import { OperationalMessageBanners } from "./operational-message-banners";
import {
  activeOperationalMessagesQueryOptions,
  assistantOperationalMessagesQueryOptions
} from "./operational-messages";

/**
 * The organisation's operational messages that show now, above the page.
 * When they cannot be read, nothing shows and the shell is unaffected.
 */
export function OperationalMessagesBanner({ className }: { className?: string }) {
  const { data: messages } = useQuery(activeOperationalMessagesQueryOptions(browserApi));
  return <OperationalMessageBanners messages={messages} className={className} />;
}

/**
 * The messages for the assistant being chatted with (its own, its space's or
 * its model's) that show now, above the conversation. When they cannot be
 * read, nothing shows.
 */
export function AssistantOperationalMessagesBanner({
  assistantId,
  className
}: {
  assistantId: string;
  className?: string;
}) {
  const { data: messages } = useQuery(
    assistantOperationalMessagesQueryOptions(browserApi, assistantId)
  );
  return <OperationalMessageBanners messages={messages} className={className} />;
}
