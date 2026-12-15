import { useTranslations } from "use-intl";
import { useId, useState, type ReactNode } from "react";
import { EntityAvatar } from "@/components/composites/entity-avatar";
import { iconUrl } from "@/components/composites/icon-field";
import { useAppContext } from "@/components/providers/app-context";
import { WhatsNewBanner } from "@/features/whats-new/release-banner";
import { displayPartnerName } from "@/lib/chat/partner-name";
import Link from "@/lib/link";
import type { ChatPartner } from "@/lib/chat/types";
import { cn } from "@/lib/utils";
import { firstNameOf, greetingFor } from "./format";
import { useNow } from "./use-now";

/** As many specialists as the start screen names before it asks to show the rest. */
const SPECIALISTS_SHOWN = 6;

/**
 * The specialists an assistant consults, each a link to that specialist's own
 * chat: its icon, small, then its name. A long list starts with the first few
 * and, ahead of it, a button that shows them all. Shown only while the
 * assistant's model can call tools, since without that it answers alone.
 */
function ConsultedSpecialists({ partner }: { partner: ChatPartner }) {
  const t = useTranslations();
  const headingId = useId();
  const listId = useId();
  const [showAll, setShowAll] = useState(false);
  const specialists = partner.specialists ?? [];
  if (specialists.length === 0 || partner.completionModel?.supports_tool_calling !== true) {
    return null;
  }
  const long = specialists.length > SPECIALISTS_SHOWN;
  // One fewer than fit, so the button takes a place and never shows a single more.
  const shown = long && !showAll ? specialists.slice(0, SPECIALISTS_SHOWN - 1) : specialists;
  return (
    <div className="short:hidden flex max-w-xl flex-col items-center gap-2 pt-1.5">
      <div className="flex flex-wrap items-center justify-center gap-x-1">
        <p id={headingId} className="text-ax-text-secondary text-sm">
          {t("chat_start_consults")}
        </p>
        {/* Before the list it controls, so Tab goes from it into the links it reveals (2.4.3). */}
        {long ? (
          <button
            type="button"
            aria-expanded={showAll}
            aria-controls={listId}
            onClick={() => setShowAll((all) => !all)}
            className="text-ax-text-accent hover:bg-ax-muted focus-visible:outline-ring rounded-ax-element inline-flex min-h-8 items-center px-2.5 text-sm font-medium transition-colors focus-visible:outline-2 focus-visible:outline-offset-2 pointer-coarse:min-h-11"
          >
            {showAll
              ? t("chat_start_show_fewer_specialists")
              : t("chat_start_show_all_specialists", { count: specialists.length })}
          </button>
        ) : null}
      </div>
      <ul id={listId} aria-labelledby={headingId} className="flex flex-wrap justify-center gap-1.5">
        {shown.map((specialist) => (
          <li key={specialist.id} className="max-w-full min-w-0">
            <Link
              href={specialist.href}
              className="border-ax-border text-ax-text hover:bg-ax-muted focus-visible:outline-ring rounded-ax-element inline-flex min-h-8 max-w-full items-center gap-2 border py-1 ps-1 pe-2.5 text-sm font-medium transition-colors focus-visible:outline-2 focus-visible:outline-offset-2 pointer-coarse:min-h-11"
            >
              <EntityAvatar
                id={specialist.id}
                name={specialist.name}
                src={iconUrl(specialist.iconId)}
                size="sm"
              />
              <span className="truncate">{specialist.name}</span>
            </Link>
          </li>
        ))}
      </ul>
    </div>
  );
}

/**
 * The empty conversation: a greeting (a space's own assistant, or the personal
 * chat) or the partner's name and description, and the composer, centred under
 * it (on phones and touch screens the view docks it at the bottom, where it
 * stays: decision 5). An assistant that consults specialists names them, as
 * links to their own chats, in either variant. Nothing else: recent
 * conversations and other assistants are in the navigation.
 */
export type StartHeadingLevel = 1 | 2 | 3;

const START_HEADINGS = { 1: "h1", 2: "h2", 3: "h3" } as const;

export function StartState({
  partner,
  composer,
  showDescription = true,
  headingLevel = 1
}: {
  partner: ChatPartner;
  /** The centred composer; absent where the view docks it. */
  composer?: ReactNode;
  showDescription?: boolean;
  /** 1 on a chat page; lower inside a page that has its own h1. */
  headingLevel?: StartHeadingLevel;
}) {
  const StartHeading = START_HEADINGS[headingLevel];
  const t = useTranslations();
  const { user } = useAppContext();
  const now = useNow();
  const personal = partner.type === "default-assistant";
  const name = firstNameOf(user);
  const greeting =
    now === null ? null : t(`chat_greeting_${greetingFor(new Date(now).getHours())}`, { name });

  return (
    // Auto margins centre the content vertically but, unlike justify-center,
    // never push it above the scroll edge when it is taller (zoom, short phones).
    <div className="short:py-3 flex w-full flex-1 flex-col items-center px-4 pt-6 pb-4 sm:py-10">
      <div className="short:gap-4 @container my-auto flex w-full max-w-[720px] flex-col items-center gap-7 sm:gap-8">
        <div className="flex flex-col items-center gap-2.5 text-center">
          {/* The greeting stands alone; a named assistant shows its icon. */}
          {!personal && (
            <EntityAvatar
              id={partner.id}
              name={displayPartnerName(partner, t)}
              src={iconUrl(partner.iconId)}
              size="xl"
            />
          )}
          <StartHeading
            className={cn(
              "text-[1.625rem] leading-tight font-semibold tracking-[-0.015em] text-balance sm:text-[1.9375rem]",
              !personal && "sm:mt-1"
            )}
          >
            {personal
              ? (greeting ?? (
                  <span className="invisible">{t("hi_firstname", { firstName: name })}</span>
                ))
              : displayPartnerName(partner, t)}
          </StartHeading>
          {showDescription && (
            <p className="text-ax-text-secondary max-w-xl text-base">
              {personal
                ? t("chat_start_subtitle")
                : partner.description?.trim() ||
                  t("chat_start_ask", { name: displayPartnerName(partner, t) })}
            </p>
          )}
          <ConsultedSpecialists partner={partner} />
        </div>

        {/* The one-time release notice sits above the composer, never over it. */}
        {personal && <WhatsNewBanner />}
        {composer}
      </div>
    </div>
  );
}
