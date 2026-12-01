import { useMediaQuery } from "@astryxdesign/core/hooks";
import { SideNavItem } from "@astryxdesign/core/SideNav";
import { Token } from "@astryxdesign/core/Token";
import { Tooltip } from "@astryxdesign/core/Tooltip";
import { useRef } from "react";
import { useTranslations } from "use-intl";
import type { RecentConversation } from "@/lib/api/conversations";
import { displayPartnerName } from "@/lib/chat/partner-name";
import { conversationContext } from "./conversation-context";
import { conversationHref } from "./routes";

/**
 * A recent conversation as a navigation row: its title, plus a tooltip saying
 * who it is with (the assistant or group chat and its space) unless it is the
 * personal chat. The tooltip is also the link's accessible description, so
 * screen readers hear it without the nav growing a second line per row.
 *
 * With `hasPartnerLabel` the row also ends in a label naming the assistant
 * or group chat, the personal assistant included, so a list of chats with
 * several assistants reads at a glance.
 */
export function RecentConversationItem({
  conversation,
  isSelected,
  hasPartnerLabel = false
}: {
  conversation: RecentConversation;
  isSelected: boolean;
  hasPartnerLabel?: boolean;
}) {
  const t = useTranslations();
  const linkRef = useRef<HTMLElement>(null);
  const context = conversationContext(conversation, t);
  // A touch screen has no tooltip: the context joins the title, so two chats with the
  // same title can be told apart in the phone's menu.
  const coarse = useMediaQuery("(pointer: coarse)");
  const title = conversation.name.trim() || t("shell_untitled_conversation");
  const partnerName = displayPartnerName(
    {
      ...conversation.partner,
      personalSpace: conversation.space.personal,
      spaceName: conversation.space.name
    },
    t
  );

  return (
    <>
      <SideNavItem
        ref={linkRef}
        label={coarse && context ? `${title} · ${context}` : title}
        href={conversationHref(conversation)}
        isSelected={isSelected}
        endContent={
          hasPartnerLabel ? (
            // The title keeps most of the row; a long assistant name is cut short
            // here and given in full by the tooltip.
            <span className="flex max-w-28 min-w-0 shrink-0">
              <Token size="sm" label={partnerName} />
            </span>
          ) : undefined
        }
      />
      {context ? <Tooltip anchorRef={linkRef} content={context} placement="end" /> : null}
    </>
  );
}
