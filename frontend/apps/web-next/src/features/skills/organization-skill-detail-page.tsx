import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useLocale, useTranslations } from "use-intl";
import { useRef, useState } from "react";
import { useFocusRescue } from "@/lib/focus-rescue";
import { FileText, History, Link2, Send, Shield } from "lucide-react";
import {
  SectionedSettings,
  type SettingsSection
} from "@/components/composites/sectioned-settings";
import { SkillActionsMenu } from "./skill-actions-menu";
import { LoadingState } from "@/components/composites/loading-state";
import { Button } from "@/components/ui/button";
import { PageHeader } from "@/components/composites/page-header";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { useAnnounce } from "@astryxdesign/core/hooks";
import { blockingError, ListError, RefreshError } from "@/components/composites/query-state";
import { browserApi } from "@/lib/api/browser";
import { unwrap } from "@/lib/api/errors";
import { ORGANIZATION_SKILLS_KEY, type SkillRemovalResult } from "./organization-skills";
import { SkillRemovalDialog, skillRemovalMessage } from "./organization-skills-page";
import { SkillForm } from "./skill-form";
import { skillReferenceCatalog } from "./skill-reference-catalog";
import { SkillRevisionHistory } from "./skill-revision-history";
import { OrganizationSkillExecution } from "./organization-skill-execution";
import { OrganizationSkillPublication } from "./organization-skill-publication";
import { OrganizationSkillAdoption } from "./organization-skill-adoption";

const LIST_PATH = "/spaces/organization/skills";

export function OrganizationSkillDetailPage({ skillId }: { skillId: string }) {
  const t = useTranslations();
  const announce = useAnnounce();
  const rescue = useFocusRescue();
  const receipt = useRef<HTMLParagraphElement>(null);
  const locale = useLocale();
  const queryClient = useQueryClient();
  const [dirty, setDirty] = useState(false);
  const [rolloutRunning, setRolloutRunning] = useState(false);
  const [removalOpen, setRemovalOpen] = useState(false);
  const [announcement, setAnnouncement] = useState("");
  const skill = useQuery({
    queryKey: [...ORGANIZATION_SKILLS_KEY, skillId],
    queryFn: () =>
      unwrap(
        browserApi.GET("/api/v1/skills/organization/{skill_id}/", {
          params: { path: { skill_id: skillId } }
        })
      ),
    retry: false
  });

  async function removed(result: SkillRemovalResult) {
    rescue(() => receipt.current);
    setRemovalOpen(false);
    const message = skillRemovalMessage(result, t);
    setAnnouncement(message);
    announce(message);
    await queryClient.invalidateQueries({ queryKey: ORGANIZATION_SKILLS_KEY });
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

  const actions = !value.removed_at && (
    <SkillActionsMenu
      name={value.display_name}
      disabled={dirty || rolloutRunning}
      onRemove={() => setRemovalOpen(true)}
    />
  );
  const sections: SettingsSection[] = [
    {
      id: "content",
      label: t("content"),
      summary: dirty ? t("skills_form_unsaved_status") : undefined,
      icon: FileText,
      node: (
        <section className="space-y-4" aria-labelledby="skill-content-heading">
          <h2 className="text-lg font-semibold" id="skill-content-heading">
            {t("content")}
          </h2>
          <p className="text-muted-foreground text-sm break-words">
            {value.slug} ·{" "}
            {t("organization_skills_version", { version: value.current_revision_number })}
          </p>
          {value.removed_at ? (
            <>
              <Alert role="note">
                <AlertTitle>
                  {t("organization_skills_removed_at", {
                    time: new Date(value.removed_at).toLocaleString(locale)
                  })}
                </AlertTitle>
                <AlertDescription>{t("organization_skills_removed_description")}</AlertDescription>
              </Alert>
              <p>{value.current_revision.description}</p>
              <pre className="wrap-anywhere whitespace-pre-wrap">
                {value.current_revision.instructions}
              </pre>
            </>
          ) : (
            <>
              <p className="text-muted-foreground text-sm">{t("skills_org_version_hint")}</p>
              <SkillForm
                key={value.id}
                referenceCatalog={skillReferenceCatalog({ type: "organization" }, skillId)}
                mode="revision"
                initialValue={value.current_revision}
                afterSave={
                  <Button asChild size="sm" variant="link">
                    <a href="#publication">{t("skills_go_to_publication")}</a>
                  </Button>
                }
                onDirtyChange={setDirty}
                onSubmit={async (content) => {
                  const revision = await unwrap(
                    browserApi.POST("/api/v1/skills/organization/{skill_id}/revisions/", {
                      params: { path: { skill_id: skillId } },
                      body: content
                    })
                  );
                  await queryClient.invalidateQueries({ queryKey: ORGANIZATION_SKILLS_KEY });
                  return revision;
                }}
              />
            </>
          )}
        </section>
      )
    }
  ];
  if (!value.removed_at) {
    sections.push({
      id: "publication",
      label: t("organization_skills_publication_heading"),
      icon: Send,
      node: (
        <OrganizationSkillPublication
          skill={value}
          unsaved={dirty}
          onRolloutRunningChange={setRolloutRunning}
        />
      )
    });
    sections.push({
      id: "bindings",
      label: t("skills_section_bindings"),
      icon: Link2,
      node: <OrganizationSkillAdoption skill={value} rolloutRunning={rolloutRunning} />
    });
  }
  if (value.first_published_at)
    sections.push({
      id: "execution",
      label: t("organization_skills_execution_heading"),
      icon: Shield,
      summary: t(
        value.execution_blocked
          ? "organization_skills_execution_blocked_status"
          : "organization_skills_execution_available_status"
      ),
      node: <OrganizationSkillExecution skillId={skillId} />
    });
  sections.push({
    id: "history",
    label: t("skills_library_history_heading"),
    icon: History,
    node: <SkillRevisionHistory skill={value} unsaved={dirty} scope={{ type: "organization" }} />
  });

  return (
    <>
      <SectionedSettings
        header={
          <PageHeader
            title={value.display_name}
            breadcrumbs={[
              { label: t("skills"), href: LIST_PATH },
              { label: value.display_name, current: true }
            ]}
            actions={actions}
            className="py-3"
          />
        }
        phone={{
          title: value.display_name,
          parent: { label: t("skills"), href: LIST_PATH },
          actions,
          showSaveStatus: false
        }}
        navigationLabel={t("skills_sections")}
        sections={sections}
        notice={
          (skill.isError || Boolean(announcement)) && (
            <>
              <RefreshError queries={[skill]} />
              {announcement && (
                <p ref={receipt} tabIndex={-1} className="text-sm">
                  {announcement}
                </p>
              )}
            </>
          )
        }
      />
      {removalOpen && (
        <SkillRemovalDialog
          skills={[value]}
          onClose={() => setRemovalOpen(false)}
          onRemoved={removed}
          onExclude={() => setRemovalOpen(false)}
        />
      )}
    </>
  );
}
