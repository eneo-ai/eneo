import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useLocale, useTranslations } from "use-intl";
import { useEffect, useRef, useState } from "react";
import {
  AlertDialog,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle
} from "@/components/ui/alert-dialog";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { blockingError, ListError } from "@/components/composites/query-state";
import { browserApi } from "@/lib/api/browser";
import { unwrap } from "@/lib/api/errors";
import type { Schema } from "@/lib/api/models";
import { useFocusRescue } from "@/lib/focus-rescue";
import { toast } from "@/lib/toast";
import {
  ORGANIZATION_SKILLS_KEY,
  organizationSkillAdoptionSummaryQuery
} from "./organization-skills";
import { SkillRolloutReceipt } from "./skill-rollout-receipt";
import {
  advancePublishedBindings,
  bindingsToAdvance,
  initialRollout,
  type RolloutProgress,
  type RolloutScope
} from "./skill-rollout";

type Skill = Schema<"OrganizationSkillPublic">;
type Adoption = Schema<"SkillAdoptionProjectionPagePublic">;

const publishOnly: RolloutScope = { assistants: false, apps: false, personalChat: false };
type PublicationAction =
  | { kind: "publish"; revisionId: string; version: number; reviewed?: Adoption | null }
  | { kind: "unpublish" };

/**
 * Stop and Restart replace each other under the focus. Enter that is held down on the
 * one must not go on to press the other.
 */
function ignoreHeldEnter(event: React.KeyboardEvent) {
  if (event.key === "Enter" && event.repeat) event.preventDefault();
}

export function OrganizationSkillPublication({
  skill,
  unsaved,
  onRolloutRunningChange
}: {
  skill: Skill;
  unsaved: boolean;
  onRolloutRunningChange?: (running: boolean) => void;
}) {
  const t = useTranslations();
  const locale = useLocale();
  const queryClient = useQueryClient();
  const stop = useRef(false);
  /** The page is gone, and with it the only place where an update can be followed and stopped. */
  const hasLeft = useRef(false);
  const [action, setAction] = useState<PublicationAction | null>(null);
  const [selected, setSelected] = useState(publishOnly);
  // What is running: the publication change, or a rollout started from the
  // restart or the recovery button. Busy, a button stays enabled so it keeps
  // focus; a second press is ignored.
  const [running, setRunning] = useState<"publication" | "restart" | "recover" | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [rollout, setRollout] = useState<RolloutProgress | null>(null);
  // Restart and recovery own the update from the first count. Opening a modal
  // while it is pending would put Stop behind the dialog when the batches start.
  const updatingBindings =
    running === "restart" || running === "recover" || rollout?.status === "running";
  const publishing = running === "publication";
  const publicationUnavailable = unsaved || updatingBindings;
  const heading = useRef<HTMLHeadingElement>(null);
  const rolloutHeading = useRef<HTMLHeadingElement>(null);
  const rescueFocus = useFocusRescue();
  const published = useQuery({
    queryKey: [...ORGANIZATION_SKILLS_KEY, skill.id, "published"],
    enabled: skill.published_revision_number !== null,
    queryFn: () =>
      unwrap(
        browserApi.GET("/api/v1/skills/catalogue/{skill_id}/", {
          params: { path: { skill_id: skill.id } }
        })
      ),
    retry: false
  });
  const adoption = useQuery(organizationSkillAdoptionSummaryQuery(skill.id));

  useEffect(() => {
    hasLeft.current = false;
    return () => {
      hasLeft.current = true;
    };
  }, []);

  useEffect(() => {
    onRolloutRunningChange?.(updatingBindings);
  }, [updatingBindings, onRolloutRunningChange]);

  /** For what takes the button that was pressed off the page. */
  function rescueToHeading() {
    rescueFocus(() => rolloutHeading.current ?? heading.current);
  }

  /**
   * What was counted before a change does not say what is left after it. The old
   * count is dropped, so that it cannot be taken for the new one.
   */
  function countAgain() {
    void queryClient.resetQueries({
      queryKey: organizationSkillAdoptionSummaryQuery(skill.id).queryKey
    });
  }

  async function refresh() {
    await queryClient.invalidateQueries({ queryKey: ORGANIZATION_SKILLS_KEY });
  }

  async function beginRollout(
    revisionId: string,
    scope: RolloutScope,
    reviewed: Adoption | null,
    previous?: RolloutProgress | null
  ) {
    if (hasLeft.current) return;
    stop.current = false;
    const next = initialRollout(scope, reviewed, revisionId, previous);
    setRollout(next);
    rescueToHeading();
    await advancePublishedBindings({
      skillId: skill.id,
      revisionId,
      adoption: reviewed,
      scope,
      resume: next,
      stopped: () => stop.current || hasLeft.current,
      onProgress: (update) => {
        // With the same render that says how it ended.
        if (update.status) countAgain();
        setRollout(
          (current) =>
            current && {
              ...current,
              ...update
            }
        );
      }
    });
    rescueToHeading();
  }

  const reviewed = action?.kind === "publish" ? action.reviewed : null;
  const targets =
    action?.kind === "publish" && reviewed?.summary
      ? bindingsToAdvance(reviewed.summary, action.revisionId)
      : null;
  const choices: { key: keyof RolloutScope; typeLabel: string; label: string }[] = [];
  if (targets?.assistants)
    choices.push({
      key: "assistants",
      typeLabel: t("skills_publish_assistant_type"),
      label: t(
        targets.assistants === 1
          ? "organization_skills_usage_assistants"
          : "organization_skills_usage_assistants_plural",
        { count: String(targets.assistants) }
      )
    });
  if (targets?.apps)
    choices.push({
      key: "apps",
      typeLabel: t("skills_publish_app_type"),
      label: t(
        targets.apps === 1
          ? "organization_skills_usage_apps"
          : "organization_skills_usage_apps_plural",
        { count: String(targets.apps) }
      )
    });
  if (targets?.personalChat)
    choices.push({
      key: "personalChat",
      typeLabel: t("organization_skills_adoption_personal_chat_heading"),
      label: t("organization_skills_adoption_personal_chat_heading")
    });
  const updates = choices.filter(({ key }) => selected[key]);

  function openPublication() {
    const review: PublicationAction = {
      kind: "publish",
      revisionId: skill.current_revision_id,
      version: skill.current_revision_number
    };
    setError(null);
    setSelected(publishOnly);
    setAction(review);
    // Keep this dialog's reviewed counts and Personal Chat pin stable. A late
    // response must not populate a different dialog after cancel and reopen.
    void adoption.refetch().then((result) => {
      setAction((current) =>
        current === review
          ? { ...review, reviewed: result.isSuccess ? result.data : null }
          : current
      );
    });
  }

  async function changePublication() {
    if (!action || publishing || publicationUnavailable) return;
    setRunning("publication");
    setError(null);
    const scope: RolloutScope = { assistants: false, apps: false, personalChat: false };
    for (const { key } of updates) scope[key] = true;
    try {
      const next =
        action.kind === "publish"
          ? await unwrap(
              browserApi.POST("/api/v1/skills/organization/{skill_id}/publish/", {
                params: { path: { skill_id: skill.id } },
                body: { expected_revision_id: action.revisionId }
              })
            )
          : await unwrap(
              browserApi.POST("/api/v1/skills/organization/{skill_id}/unpublish/", {
                params: { path: { skill_id: skill.id } }
              })
            );
      queryClient.setQueryData([...ORGANIZATION_SKILLS_KEY, skill.id], next);
      setAction(null);
      setRunning(null);
      if (action.kind === "publish" && updates.length > 0)
        await beginRollout(action.revisionId, scope, reviewed ?? null);
      else {
        setRollout(null);
        countAgain();
      }
      await refresh();
    } catch (cause) {
      setError(cause);
      setRunning(null);
    }
  }

  // The catalogue can still be refreshing after another version was published.
  const publishedRevisionId =
    skill.published_revision_number === null
      ? null
      : skill.published_revision_number === skill.current_revision_number
        ? skill.current_revision_id
        : published.data?.revision_number === skill.published_revision_number
          ? published.data.revision_id
          : undefined;
  const publicationChanged =
    rollout && publishedRevisionId !== undefined && publishedRevisionId !== rollout.revisionId;

  const interrupted = rollout?.status === "failed" || rollout?.status === "stopped";
  const canRestart =
    interrupted && publishedRevisionId === rollout.revisionId && !skill.execution_blocked;

  async function retryRollout(control: "restart" | "recover") {
    if (control === "restart" && !canRestart) return;
    const revisionId = control === "restart" ? rollout?.revisionId : publishedRevisionId;
    if (!revisionId || action || updatingBindings) return;
    setRunning(control);
    try {
      const usage = await adoption.refetch();
      if (hasLeft.current) return;
      const reviewed = usage.isSuccess ? usage.data : null;
      if (control === "restart" && rollout) {
        const scope = {
          assistants: rollout.assistants !== null,
          apps: rollout.apps !== null,
          personalChat: rollout.personalChat !== "not_applicable"
        };
        await beginRollout(revisionId, scope, reviewed, rollout);
      } else if (!reviewed?.summary) {
        // Without counts nobody knows what is left: the last receipt stays, and
        // the failure shows above the button.
        if (!usage.error) toast.error(t("organization_skills_adoption_error_title"));
        return;
      } else {
        const left = bindingsToAdvance(reviewed.summary, revisionId);
        const scope = {
          assistants: left.assistants > 0,
          apps: left.apps > 0,
          personalChat: left.personalChat
        };
        // Counted by the server, against the version that is approved now.
        const isBehind = reviewed.summary.behind_published_count > 0;
        if (isBehind && (scope.assistants || scope.apps || scope.personalChat)) {
          await beginRollout(revisionId, scope, reviewed);
        } else {
          // Updated since the counts on the page were read, or behind a version that
          // was approved since: the last receipt still holds.
          toast.info(
            t(
              isBehind
                ? "skills_rollout_publication_changed"
                : "organization_skills_rollout_none_left"
            )
          );
          rescueToHeading();
        }
      }
    } finally {
      setRunning(null);
    }
    // Not while busy: an interrupted rollout already offers its restart button,
    // and a press during a slow reload would be ignored.
    await refresh();
  }

  const behind = adoption.data?.summary?.behind_published_count ?? 0;
  const showsWhatIsLeft =
    skill.published_revision_number !== null &&
    !skill.execution_blocked &&
    rollout?.status !== "running" &&
    (!canRestart || rollout?.personalChat === "changed");
  const status = skill.publication_state;
  const canPublish = status !== "published";
  const canUnpublish = status === "published" || status === "update_pending";

  return (
    <section className="space-y-4" aria-labelledby="organization-skill-publication-heading">
      <h2
        ref={heading}
        id="organization-skill-publication-heading"
        tabIndex={-1}
        className="font-semibold"
      >
        {t("organization_skills_publication_heading")}
      </h2>
      <Badge variant={status === "published" ? "secondary" : "outline"}>
        {t(`organization_skills_status_${status}`)}
      </Badge>
      <dl className="grid grid-cols-2 gap-3 text-sm">
        <div>
          <dt className="text-muted-foreground">
            {t("organization_skills_current_revision_label")}
          </dt>
          <dd>
            {t("organization_skills_version", { version: String(skill.current_revision_number) })}
          </dd>
        </div>
        <div>
          <dt className="text-muted-foreground">
            {t("organization_skills_approved_revision_label")}
          </dt>
          <dd>
            {skill.published_revision_number === null
              ? t("organization_skills_not_published")
              : t("organization_skills_version", {
                  version: String(skill.published_revision_number)
                })}
          </dd>
        </div>
      </dl>
      <div className="flex flex-wrap gap-2">
        {canPublish && (
          <Button disabled={publicationUnavailable} onClick={openPublication}>
            {t(
              status === "update_pending"
                ? "organization_skills_publish_update_action"
                : "organization_skills_publish_action"
            )}
          </Button>
        )}
        {canUnpublish && (
          <Button
            variant="outline"
            disabled={publicationUnavailable}
            onClick={() => {
              setError(null);
              setAction({ kind: "unpublish" });
            }}
          >
            {t("organization_skills_unpublish_action")}
          </Button>
        )}
      </div>
      {unsaved && (
        <p className="text-muted-foreground text-sm">
          {t("skills_unsaved_content")}{" "}
          <a className="text-primary underline" href="#content">
            {t("skills_go_to_content")}
          </a>
        </p>
      )}
      {skill.published_revision_number !== null &&
        skill.published_revision_number !== skill.current_revision_number &&
        published.data && (
          <details className="space-y-2 rounded-lg border p-4">
            <summary className="cursor-pointer text-sm font-medium">
              {t("organization_skills_approved_snapshot_heading")}
            </summary>
            <p className="text-sm font-medium">{published.data.revision.display_name}</p>
            <pre className="bg-muted/40 rounded-md p-3 font-mono text-xs wrap-anywhere whitespace-pre-wrap">
              {published.data.revision.instructions}
            </pre>
          </details>
        )}
      {rollout && (
        <div className="space-y-3 rounded-lg border p-4">
          <h3 ref={rolloutHeading} tabIndex={-1} className="font-medium">
            {t("organization_skills_rollout_title")}
          </h3>
          <Badge variant={rollout.status === "failed" ? "destructive" : "outline"}>
            {t(`organization_skills_rollout_status_${rollout.status}`)}
          </Badge>
          <SkillRolloutReceipt rollout={rollout} />
          {rollout.status === "running" ? (
            <Button
              variant="outline"
              // Not `disabled`, which would drop the focus: it stays for the button that follows.
              aria-disabled={rollout.stopRequested || undefined}
              className="aria-disabled:pointer-events-none aria-disabled:opacity-50"
              onKeyDown={ignoreHeldEnter}
              onClick={() => {
                stop.current = true;
                setRollout((current) => current && { ...current, stopRequested: true });
              }}
            >
              {t("organization_skills_rollout_stop")}
            </Button>
          ) : canRestart ? (
            <Button
              variant="outline"
              aria-busy={running === "restart" || undefined}
              onKeyDown={ignoreHeldEnter}
              onClick={() => void retryRollout("restart")}
            >
              {t("organization_skills_rollout_restart")}
            </Button>
          ) : interrupted && publicationChanged ? (
            <p className="text-muted-foreground text-sm">
              {t("skills_rollout_publication_changed")}
            </p>
          ) : null}
        </div>
      )}
      {showsWhatIsLeft && (adoption.isError || blockingError(adoption)) && (
        <ListError
          error={adoption.error}
          title={t("organization_skills_rollout_count_error_title")}
          isRetrying={adoption.isFetching}
          onRetry={() => {
            rescueToHeading();
            void adoption.refetch();
          }}
        />
      )}
      {showsWhatIsLeft && behind > 0 && (
        <Alert role="note">
          <AlertTitle>{t("organization_skills_rollout_recovery_title")}</AlertTitle>
          <AlertDescription>
            <p>{t("organization_skills_rollout_recovery_description")}</p>
            <Button
              className="mt-3"
              variant="outline"
              disabled={!publishedRevisionId}
              aria-busy={running === "recover" || undefined}
              onClick={() => void retryRollout("recover")}
            >
              {t("organization_skills_rollout_recovery_action")}
            </Button>
          </AlertDescription>
        </Alert>
      )}
      <AlertDialog
        open={action !== null}
        onOpenChange={(open) => {
          if (!open && !publishing) setAction(null);
        }}
      >
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>
              {t(
                action?.kind === "unpublish"
                  ? "organization_skills_unpublish_title"
                  : "organization_skills_publish_title"
              )}
            </AlertDialogTitle>
            <AlertDialogDescription>
              {action?.kind === "unpublish"
                ? t("organization_skills_unpublish_description")
                : t("organization_skills_publish_description", {
                    revision: String(
                      action?.kind === "publish" ? action.version : skill.current_revision_number
                    )
                  })}
            </AlertDialogDescription>
          </AlertDialogHeader>
          {action?.kind === "publish" && choices.length > 0 && (
            <fieldset className="min-w-0">
              <legend className="mb-1 text-sm font-medium">
                {t("skills_publish_update_also")}
              </legend>
              {choices.map(({ key, label }) => (
                <label
                  key={key}
                  className="flex min-h-8 items-center gap-2 text-sm pointer-coarse:min-h-11"
                >
                  <input
                    type="checkbox"
                    className="accent-primary size-4"
                    checked={selected[key]}
                    disabled={publishing}
                    onChange={(event) => setSelected({ ...selected, [key]: event.target.checked })}
                  />
                  {label}
                </label>
              ))}
            </fieldset>
          )}
          {action?.kind === "publish" && !targets && (
            <p className="text-muted-foreground text-sm">
              {t(action.reviewed === undefined ? "loading" : "skills_publish_usage_unavailable")}
            </p>
          )}
          {error != null && (
            <ListError error={error} title={t("organization_skills_publication_error_title")} />
          )}
          <AlertDialogFooter>
            <AlertDialogCancel disabled={publishing}>{t("cancel")}</AlertDialogCancel>
            <Button
              variant={action?.kind === "unpublish" ? "destructive" : "default"}
              className="h-auto min-h-9 whitespace-normal"
              aria-busy={publishing || undefined}
              onClick={() => void changePublication()}
            >
              {publishing
                ? t("saving")
                : action?.kind === "unpublish"
                  ? t("organization_skills_unpublish_action")
                  : updates.length
                    ? t("skills_publish_with_updates", {
                        resources: new Intl.ListFormat(locale).format(
                          updates.map(({ typeLabel }) => typeLabel)
                        )
                      })
                    : t("organization_skills_publish_action")}
            </Button>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </section>
  );
}
