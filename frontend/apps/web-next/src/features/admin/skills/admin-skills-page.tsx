import { useAnnounce } from "@astryxdesign/core/hooks";
import { useQuery } from "@tanstack/react-query";
import { CircleAlert, RotateCcw } from "lucide-react";
import Link from "@/lib/link";
import { useLocale, useTranslations } from "use-intl";
import { useEffect, useState } from "react";
import { ConfirmDialogControlled } from "@/components/composites/confirm-dialog";
import {
  FieldProblem,
  fieldProblemProps,
  revealProblems
} from "@/components/composites/field-problem";
import { LoadingState } from "@/components/composites/loading-state";
import { PageHeader } from "@/components/composites/page-header";
import { ListError, QueryStateBoundary } from "@/components/composites/query-state";
import { CARD_HEADING_FILL, SettingsGroup } from "@/components/composites/settings-rows";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Switch } from "@/components/ui/switch";
import { browserApi } from "@/lib/api/browser";
import { unwrap } from "@/lib/api/errors";
import {
  draftValid,
  draftsEqual,
  fieldValid,
  policyDraft,
  type SkillRuntimeModelProjections,
  type SkillRuntimePolicy,
  type SkillRuntimePolicyDraft
} from "./skill-runtime-policy";

// The limits in the order they are shown: Save moves focus to the first one
// out of bounds.
const LIMIT_FIELDS = [
  {
    key: "max_attached_skills",
    id: "max-attached-skills",
    label: "skills_runtime_policy_max_attached",
    description: "skills_runtime_policy_max_attached_description"
  },
  {
    key: "context_share_percent",
    id: "context-share-percent",
    label: "skills_runtime_policy_context_share",
    description: "skills_runtime_policy_context_share_description"
  },
  {
    key: "max_activations_per_turn",
    id: "max-activations",
    label: "skills_runtime_policy_max_activations",
    description: "skills_runtime_policy_max_activations_description"
  }
] as const;

export function AdminSkillsPage() {
  const t = useTranslations();
  const policy = useQuery({
    queryKey: ["skill-runtime-policy"],
    queryFn: () => unwrap(browserApi.GET("/api/v1/settings/skills/runtime-policy")),
    retry: false,
    refetchOnWindowFocus: false
  });
  const projections = useQuery({
    queryKey: ["skill-runtime-model-projections"],
    queryFn: () =>
      unwrap(browserApi.GET("/api/v1/settings/skills/runtime-policy/model-projections")),
    retry: false,
    refetchOnWindowFocus: false
  });

  return (
    <div className="flex w-full flex-col gap-6 pb-16">
      <PageHeader
        title={t("admin_skills_title")}
        description={t("admin_skills_subtitle")}
        tour="admin-skills"
      />
      {/* The model projection is optional: the editor says so when it is missing. */}
      <QueryStateBoundary query={policy} rows={4}>
        {(initialPolicy) =>
          projections.isPending ? (
            <LoadingState rows={4} />
          ) : (
            <PolicyEditor
              initialPolicy={initialPolicy}
              initialProjections={projections.data ?? null}
            />
          )
        }
      </QueryStateBoundary>
      {/* With the editor, not before it: shown first, it sat in view and was pushed off the
          screen when the editor (which waits for the policy and the model projections)
          arrived above it (layout shift). A failed policy still leaves the catalogue. */}
      {!policy.isPending && (policy.isError || !projections.isPending) && (
        <SettingsGroup
          id="skill-catalogue"
          title={t("admin_skills_catalogue_title")}
          description={t("admin_skills_catalogue_description")}
          headerEnd={<Badge variant="outline">{t("admin_skills_catalogue_summary")}</Badge>}
        >
          <p className="text-muted-foreground text-sm">
            {t("admin_skills_catalogue_bindings_note")}
          </p>
          <div className="flex flex-wrap gap-2">
            <Button asChild variant="outline">
              <Link href="/spaces/organization/skills">{t("governance_manage_skills_action")}</Link>
            </Button>
            <Button asChild variant="outline">
              <Link href="/admin/personal-assistant">
                {t("admin_skills_open_personal_assistant")}
              </Link>
            </Button>
          </div>
        </SettingsGroup>
      )}
    </div>
  );
}

function PolicyEditor({
  initialPolicy,
  initialProjections
}: {
  initialPolicy: SkillRuntimePolicy;
  initialProjections: SkillRuntimeModelProjections | null;
}) {
  const t = useTranslations();
  const locale = useLocale();
  const [policy, setPolicy] = useState(initialPolicy);
  const [draft, setDraft] = useState<SkillRuntimePolicyDraft>(() => policyDraft(initialPolicy));
  const [modelProjections, setModelProjections] = useState(initialProjections);
  const [busy, setBusy] = useState<"save" | "reset" | null>(null);
  const [resetOpen, setResetOpen] = useState(false);
  const [error, setError] = useState<{ kind: "save" | "reset"; cause: unknown } | null>(null);
  const [status, setStatus] = useState<"saved" | "reset" | "unchanged" | null>(null);
  const statusText =
    status === "saved"
      ? t("skills_runtime_policy_saved")
      : status === "reset"
        ? t("skills_runtime_policy_reset_done")
        : status === "unchanged"
          ? t("form_nothing_to_save")
          : "";
  const announce = useAnnounce();
  useEffect(() => {
    if (statusText) announce(statusText);
  }, [statusText, announce]);
  const [submitted, setSubmitted] = useState(false);

  const limitProblem = (field: (typeof LIMIT_FIELDS)[number]) =>
    submitted && !fieldValid(draft[field.key], policy.editable_bounds[field.key])
      ? t("skills_runtime_policy_invalid")
      : null;

  // Save is never disabled: a limit out of bounds shows at its field, which
  // takes focus; with nothing changed it says so.
  function save() {
    if (busy) return;
    const invalid = LIMIT_FIELDS.find(
      ({ key }) => !fieldValid(draft[key], policy.editable_bounds[key])
    );
    if (invalid) {
      revealProblems(() => {
        setSubmitted(true);
        setStatus(null);
      }, invalid.id);
      return;
    }
    if (draftsEqual(draft, policyDraft(policy))) {
      setStatus("unchanged");
      return;
    }
    void update("save");
  }

  async function update(kind: "save" | "reset") {
    if (busy) return;
    setBusy(kind);
    setError(null);
    setStatus(null);
    try {
      let next: SkillRuntimePolicy;
      if (kind === "save") {
        if (!draftValid(draft, policy.editable_bounds)) return;
        next = await unwrap(
          browserApi.PUT("/api/v1/settings/skills/runtime-policy", { body: draft })
        );
      } else {
        next = await unwrap(browserApi.POST("/api/v1/settings/skills/runtime-policy/reset"));
      }
      setPolicy(next);
      setDraft(policyDraft(next));
      setSubmitted(false);
      const projection = await unwrap(
        browserApi.GET("/api/v1/settings/skills/runtime-policy/model-projections")
      ).catch(() => null);
      setModelProjections(projection);
      setStatus(kind === "save" ? "saved" : "reset");
    } catch (cause) {
      setError({ kind, cause });
    } finally {
      setBusy(null);
      setResetOpen(false);
    }
  }

  return (
    <SettingsGroup
      id="skill-runtime"
      title={t("skills_runtime_policy_title")}
      description={t("skills_runtime_policy_description")}
      headerEnd={
        <Badge
          variant={policy.selective_activation_enabled ? "secondary" : "outline"}
          className={policy.selective_activation_enabled ? CARD_HEADING_FILL : undefined}
        >
          {t(
            policy.selective_activation_enabled
              ? "admin_skills_runtime_summary_on"
              : "admin_skills_runtime_summary_off"
          )}
        </Badge>
      }
    >
      <div className="flex items-center justify-between gap-4">
        <div>
          <p className="text-sm font-medium">{t("skills_runtime_policy_selective_title")}</p>
          <p className="text-muted-foreground text-sm">
            {t("skills_runtime_policy_selective_description")}
          </p>
        </div>
        <Switch
          checked={draft.selective_activation_enabled}
          // eslint-disable-next-line eneo/no-busy-disabled-button -- part of the draft Save sends, like the number fields; it waits while Save runs, which holds the focus.
          disabled={busy !== null}
          aria-label={t("skills_runtime_policy_selective_title")}
          onCheckedChange={(checked) =>
            setDraft((current) => ({ ...current, selective_activation_enabled: checked }))
          }
        />
      </div>
      <div className="grid gap-5 border-t pt-5 md:grid-cols-3">
        {LIMIT_FIELDS.map((field) => (
          <PolicyNumberField
            key={field.key}
            id={field.id}
            label={t(field.label)}
            description={t(field.description)}
            value={draft[field.key]}
            bounds={policy.editable_bounds[field.key]}
            problem={limitProblem(field)}
            disabled={busy !== null}
            onChange={(value) => setDraft((current) => ({ ...current, [field.key]: value }))}
          />
        ))}
      </div>
      {error && (
        <ListError
          error={error.cause}
          title={t(
            error.kind === "reset"
              ? "skills_runtime_policy_reset_error"
              : "skills_runtime_policy_save_error"
          )}
        />
      )}
      <div className="flex flex-wrap items-center justify-between gap-3 border-t pt-4">
        <p className="text-muted-foreground text-sm">{statusText}</p>
        <div className="flex flex-wrap gap-2">
          <Button
            variant="outline"
            // eslint-disable-next-line eneo/no-busy-disabled-button -- Reset only opens its confirmation, whose own button holds focus while resetting; it waits while Save runs.
            disabled={busy !== null}
            onClick={() => setResetOpen(true)}
          >
            <RotateCcw className="size-4" />
            {t("skills_runtime_policy_reset")}
          </Button>
          {/* Never disabled: busy, it keeps focus and a second press is ignored. */}
          <Button aria-busy={busy === "save" || undefined} onClick={save}>
            {busy === "save" ? t("skills_runtime_policy_saving") : t("skills_runtime_policy_save")}
          </Button>
        </div>
      </div>
      <section className="space-y-3 border-t pt-5" aria-labelledby="skill-models-heading">
        <h3 id="skill-models-heading" className="font-medium">
          {t("skills_runtime_models_title")}
        </h3>
        {modelProjections === null ? (
          <Alert>
            <CircleAlert className="size-4" />
            <AlertTitle>{t("skills_runtime_models_unavailable_title")}</AlertTitle>
            <AlertDescription>
              {t("skills_runtime_models_unavailable_description")}
            </AlertDescription>
          </Alert>
        ) : modelProjections.models.length === 0 ? (
          <p className="text-muted-foreground text-sm">{t("skills_runtime_models_empty")}</p>
        ) : (
          <>
            <p className="text-muted-foreground text-sm">
              {t("skills_runtime_models_description", {
                percent: String(policy.context_share_percent)
              })}
            </p>
            <div
              className="max-h-72 overflow-auto rounded-lg border"
              role="region"
              tabIndex={0}
              aria-label={t("skills_runtime_models_region", {
                count: String(modelProjections.models.length)
              })}
            >
              <table
                className="w-full min-w-[44rem] text-sm"
                aria-labelledby="skill-models-heading"
              >
                <thead className="bg-card sticky top-0">
                  <tr className="border-b text-left">
                    <th className="bg-card sticky start-0 z-10 p-3">
                      {t("skills_runtime_models_model")}
                    </th>
                    <th className="p-3 text-right">{t("skills_runtime_models_input_window")}</th>
                    <th className="p-3 text-right">{t("skills_runtime_models_skill_budget")}</th>
                    <th className="p-3">{t("skills_runtime_models_tool_calling")}</th>
                  </tr>
                </thead>
                <tbody>
                  {modelProjections.models.map((model) => (
                    <tr key={model.completion_model_id} className="border-b last:border-0">
                      <td className="bg-card sticky start-0 p-3 font-medium">
                        {model.nickname ?? model.name}
                        {model.nickname && (
                          <span className="text-muted-foreground block text-xs">{model.name}</span>
                        )}
                      </td>
                      <td className="p-3 text-right tabular-nums">
                        {model.max_input_tokens == null
                          ? t("context_window_unknown")
                          : t("skills_runtime_tokens", {
                              count: model.max_input_tokens.toLocaleString(locale)
                            })}
                      </td>
                      <td className="p-3 text-right tabular-nums">
                        {model.skill_context_token_allowance == null
                          ? t("context_window_unknown")
                          : t("skills_runtime_tokens", {
                              count: model.skill_context_token_allowance.toLocaleString(locale)
                            })}
                      </td>
                      <td className="p-3">
                        <Badge variant={model.supports_tool_calling ? "secondary" : "outline"}>
                          {t(
                            model.supports_tool_calling
                              ? "skills_runtime_models_supported"
                              : "skills_runtime_models_not_supported"
                          )}
                        </Badge>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </>
        )}
      </section>
      <ConfirmDialogControlled
        open={resetOpen}
        onOpenChange={(open) => {
          if (!busy) setResetOpen(open);
        }}
        title={t("skills_runtime_policy_reset_title")}
        description={t("skills_runtime_policy_reset_description")}
        confirmLabel={t("skills_runtime_policy_reset")}
        variant="default"
        pending={busy !== null}
        onConfirm={() => void update("reset")}
      />
    </SettingsGroup>
  );
}

function PolicyNumberField({
  id,
  label,
  description,
  value,
  bounds,
  problem,
  disabled,
  onChange
}: {
  id: string;
  label: string;
  description: string;
  value: number | null;
  bounds: { minimum: number; maximum: number };
  problem: string | null;
  disabled: boolean;
  onChange: (value: number | null) => void;
}) {
  const t = useTranslations();
  return (
    <div className="space-y-1.5">
      <Label htmlFor={id}>{label}</Label>
      <Input
        id={id}
        type="number"
        step="1"
        min={bounds.minimum}
        max={bounds.maximum}
        value={value ?? ""}
        disabled={disabled}
        onChange={(event) =>
          onChange(event.target.value === "" ? null : Number(event.target.value))
        }
        {...fieldProblemProps(id, problem, `${id}-description ${id}-range`)}
      />
      <FieldProblem id={id} problem={problem} />
      <p id={`${id}-description`} className="text-muted-foreground text-xs">
        {description}
      </p>
      <p id={`${id}-range`} className="text-muted-foreground text-xs tabular-nums">
        {t("skills_runtime_policy_allowed_range", {
          minimum: String(bounds.minimum),
          maximum: String(bounds.maximum)
        })}
      </p>
    </div>
  );
}
