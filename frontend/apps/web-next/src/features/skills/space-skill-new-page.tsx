import { useQueryClient } from "@tanstack/react-query";
import Link from "@/lib/link";
import { markCreatedChatSkill } from "@/features/spaces/just-created";
import { readUrlState, replaceUrl, useRouter, useSearchParams } from "@/lib/navigation";
import { useTranslations } from "use-intl";
import { useEffect, useRef, useState } from "react";
import { BackLink } from "@/components/composites/back-link";
import { PageHeader } from "@/components/composites/page-header";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { skillCreationChatHref } from "@/features/spaces/frame/space-sections";
import { useSpace } from "@/features/spaces/use-space";
import { browserApi } from "@/lib/api/browser";
import { unwrap } from "@/lib/api/errors";
import { SkillForm } from "./skill-form";
import { skillReferenceCatalog } from "./skill-reference-catalog";
import { skillQueryKey } from "./skill-revisions";

export function SpaceSkillNewPage() {
  const t = useTranslations();
  const { push, back } = useRouter();
  const queryClient = useQueryClient();
  const { space, routeId } = useSpace();
  const search = useSearchParams();
  const chatHref = skillCreationChatHref(space, routeId, search);
  const [created, setCreated] = useState<{
    href: string;
    chatHref: string | null;
    sessionId: string | null;
    name: string;
  } | null>(null);
  const departureAccepted = useRef(false);
  // Navigate after the saved state has unmounted the form and its leave guard.
  // An accepted departure owns navigation even while its destination is loading.
  useEffect(() => {
    if (!created || departureAccepted.current) return;
    if (created.chatHref) {
      markCreatedChatSkill({ spaceId: space.id, sessionId: created.sessionId, name: created.name });
      if (readUrlState().skillCreationFromChat) back();
      else replaceUrl(created.chatHref);
    } else {
      push(created.href);
    }
  }, [created, push, back, space.id]);
  const base = `/spaces/${routeId}/skills`;

  return (
    <div className="flex w-full max-w-5xl flex-col gap-6 pb-16">
      <PageHeader title={t("skills_library_new_heading")} />
      <BackLink href={chatHref ?? base} hideOnPhone>
        {t(chatHref ? "skills_back_to_chat" : "skills")}
      </BackLink>
      <p className="text-muted-foreground max-w-2xl text-sm">{t("skills_library_new_intro")}</p>
      {created ? (
        <Alert>
          <AlertTitle>{t("organization_skills_created_title")}</AlertTitle>
          <AlertDescription>
            <Button asChild className="mt-3 block w-fit">
              <Link href={created.href}>{t("organization_skills_open_created_action")}</Link>
            </Button>
          </AlertDescription>
        </Alert>
      ) : (
        <SkillForm
          onLeave={() => {
            departureAccepted.current = true;
          }}
          referenceCatalog={skillReferenceCatalog({ type: "space", spaceId: space.id })}
          mode="create"
          createLabel={chatHref ? t("skills_create_and_return") : undefined}
          onSubmit={async (value) => {
            const skill = await unwrap(
              browserApi.POST("/api/v1/spaces/{space_id}/skills/", {
                params: { path: { space_id: space.id } },
                body: value
              })
            );
            const href = `${base}/${skill.id}`;
            setCreated({
              href,
              chatHref,
              sessionId: search.get("session_id") || null,
              name: skill.display_name
            });
            await queryClient.invalidateQueries({
              queryKey: skillQueryKey({ type: "space", spaceId: space.id })
            });
          }}
        />
      )}
    </div>
  );
}
