import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useTranslations } from "use-intl";
import { useRef, useState } from "react";
import { BackLink } from "@/components/composites/back-link";
import { LoadingState } from "@/components/composites/loading-state";
import { PageHeader } from "@/components/composites/page-header";
import { useAnnounce } from "@astryxdesign/core/hooks";
import { Switch } from "@/components/ui/switch";
import { blockingError, ListError, RefreshError } from "@/components/composites/query-state";
import { useSettingSwitch } from "@/features/admin/use-setting-switch";
import { useSpace } from "@/features/spaces/use-space";
import { browserApi } from "@/lib/api/browser";
import { unwrap } from "@/lib/api/errors";
import type { Schema } from "@/lib/api/models";
import { PersonalChatVersionNotice } from "./personal-chat-skills";
import { SkillForm } from "./skill-form";
import { skillReferenceCatalog } from "./skill-reference-catalog";
import { SkillRevisionHistory } from "./skill-revision-history";
import { skillQueryKey } from "./skill-revisions";

type Skill = Schema<"SkillPublic">;

export function SpaceSkillDetailPage({ skillId }: { skillId: string }) {
  const t = useTranslations();
  const { space, routeId, can } = useSpace();
  const queryClient = useQueryClient();
  const [dirty, setDirty] = useState(false);
  const announce = useAnnounce();
  const [statusSaved, setStatusSaved] = useState(false);
  const [statusError, setStatusError] = useState<unknown>(null);
  const headingRef = useRef<HTMLHeadingElement>(null);
  const key = skillQueryKey({ type: "space", spaceId: space.id });
  const base = `/spaces/${routeId}/skills`;
  const skill = useQuery({
    queryKey: [...key, skillId],
    queryFn: (): Promise<Skill> =>
      unwrap(
        browserApi.GET("/api/v1/spaces/{space_id}/skills/{skill_id}/", {
          params: { path: { space_id: space.id, skill_id: skillId } }
        })
      ),
    retry: false
  });

  // Availability saves on toggle and keeps focus while it saves; a failure
  // shows next to the switch (see useSettingSwitch).
  const [active, saveActive, statusBusy] = useSettingSwitch(
    `space-skill:${skillId}:active`,
    skill.data?.is_active ?? false,
    async (value) => {
      const next = await unwrap(
        browserApi.PATCH("/api/v1/spaces/{space_id}/skills/{skill_id}/active/", {
          params: { path: { space_id: space.id, skill_id: skillId } },
          body: { is_active: value }
        })
      );
      queryClient.setQueryData([...key, skillId], next);
      await queryClient.invalidateQueries({ queryKey: key });
    },
    {
      onSaved: () => {
        setStatusSaved(true);
        announce(t("skills_availability_saved"));
      },
      onError: (cause) => setStatusError(cause)
    }
  );

  function setActive(value: boolean) {
    setStatusError(null);
    setStatusSaved(false);
    saveActive(value);
  }

  if (blockingError(skill))
    return (
      <ListError
        error={skill.error}
        isRetrying={skill.isFetching}
        onRetry={() => void skill.refetch()}
      />
    );
  if (!skill.data) return <LoadingState rows={4} />;
  const value = skill.data;
  const editable = can("edit", "skill");

  return (
    <div className="flex w-full flex-col gap-7 pb-16">
      <PageHeader title={value.display_name} headingRef={headingRef} />
      <RefreshError queries={[skill]} />
      <BackLink href={base} hideOnPhone>
        {t("skills")}
      </BackLink>
      {space.personal && <PersonalChatVersionNotice skillId={skillId} rescueTarget={headingRef} />}
      <section className="grid gap-7 lg:grid-cols-[minmax(0,1fr)_18rem]">
        <div className="space-y-5">
          <div>
            <h2 className="text-lg font-semibold">{t("skills_library_content_heading")}</h2>
            <p className="text-muted-foreground text-sm">
              {t(
                editable
                  ? "skills_library_content_description"
                  : "skills_library_content_read_only_description"
              )}
            </p>
          </div>
          {editable ? (
            <SkillForm
              key={value.id}
              referenceCatalog={skillReferenceCatalog(
                { type: "space", spaceId: space.id },
                skillId
              )}
              mode="revision"
              initialValue={value.current_revision}
              onDirtyChange={setDirty}
              onSubmit={async (content) => {
                const revision = await unwrap(
                  browserApi.POST("/api/v1/spaces/{space_id}/skills/{skill_id}/revisions/", {
                    params: { path: { space_id: space.id, skill_id: skillId } },
                    body: content
                  })
                );
                await queryClient.invalidateQueries({ queryKey: key });
                return revision;
              }}
            />
          ) : (
            <div className="space-y-3">
              <p className="text-sm">{value.current_revision.description}</p>
              <pre className="bg-muted/40 max-h-[60dvh] overflow-y-auto rounded-lg border p-4 font-mono text-sm whitespace-pre-wrap">
                {value.current_revision.instructions}
              </pre>
            </div>
          )}
        </div>
        <aside className="space-y-4 rounded-xl border p-5 lg:self-start">
          <div>
            <h2 className="font-semibold">{t("skills_library_status_heading")}</h2>
            <p className="text-muted-foreground mt-1 text-sm">
              {t(
                active ? "skills_library_active_explanation" : "skills_library_inactive_explanation"
              )}
            </p>
          </div>
          <div className="flex items-center justify-between gap-3">
            <div>
              <p className="text-sm font-medium">{t("skills_library_availability_switch_label")}</p>
              <p id="skill-availability-hint" className="text-muted-foreground text-xs">
                {t("skills_availability_immediate")}
              </p>
            </div>
            <Switch
              checked={active}
              disabled={!editable}
              aria-describedby="skill-availability-hint"
              aria-busy={statusBusy || undefined}
              aria-label={t("skills_library_availability_switch_label")}
              onCheckedChange={setActive}
            />
          </div>
          {statusSaved && !statusBusy && statusError == null && (
            <p className="text-muted-foreground text-sm">{t("skills_availability_saved")}</p>
          )}
          {statusError != null && (
            <ListError error={statusError} title={t("skills_library_status_error")} />
          )}
        </aside>
      </section>
      <SkillRevisionHistory
        key={value.id}
        skill={value}
        unsaved={dirty}
        scope={{ type: "space", spaceId: space.id }}
        allowRestore={editable}
      />
    </div>
  );
}
