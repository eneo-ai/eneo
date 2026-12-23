"use client";

import { useQueryClient } from "@tanstack/react-query";
import { browserApi } from "@/lib/api/browser";
import { useFormatter, useTranslations } from "use-intl";
import { useEffect, useState } from "react";
import { Switch } from "@astryxdesign/core/Switch";
import { NumberInput } from "@/components/astryx/number-input";
import { ConfirmDialogControlled } from "@/components/composites/confirm-dialog";
import { SettingsGroup } from "@/components/composites/settings-rows";
import { Autosave } from "../autosave";
import { toastWidgetError } from "../errors";
import { MAX_DAILY_TOKEN_BUDGET } from "@eneo/eneo-js/widgets/limits";
import { widgetPolicyQueryOptions, type WidgetPolicy } from "../queries";
import { useAutosave } from "../use-widget-autosave";
import { WidgetFieldGrid } from "../widget-field-grid";
import {
  WIDGET_OVERVIEW_KEY,
  widgetOverviewQueryOptions,
  widgetPolicyApi,
  type WidgetPolicyUpdate
} from "./queries";

const MAX_RETENTION_DAYS = 3650;

type Status = { type: "error"; message: string } | undefined;

/**
 * The organisation's limits for every widget, saved as they are edited.
 * The number fields commit when left; one that rejects its text keeps it,
 * unsaved. The retention window is saved as a pair, because the API refuses
 * a minimum above the maximum, so a bound that crosses the other stays in
 * its field with an error until the pair is valid, and fixing either bound
 * settles both.
 */
export function WidgetPolicyForm({
  policy: initial,
  active
}: {
  policy: WidgetPolicy;
  active: boolean;
}) {
  const t = useTranslations();
  const queryClient = useQueryClient();
  const { autosave, state } = useAutosave(
    () =>
      new Autosave<WidgetPolicy, WidgetPolicyUpdate>(initial, async (update) => {
        try {
          const saved = await widgetPolicyApi.update(update);
          queryClient.setQueryData(widgetPolicyQueryOptions(browserApi).queryKey, saved);
          // The overview and every space's widget list fold policy violations
          // into each widget's blockers; an editor reopened within its stale
          // time would otherwise still refuse to resume a now-valid widget.
          void queryClient.invalidateQueries({ queryKey: WIDGET_OVERVIEW_KEY });
          void queryClient.invalidateQueries({
            queryKey: ["spaces"],
            predicate: ({ queryKey }) => queryKey[2] === "widgets"
          });
          return saved;
        } catch (error) {
          toastWidgetError(error, t);
          throw error;
        }
      }),
    "widget-policy"
  );
  const policy = state.widget;
  // Each number field reports whether it holds text it rejects.
  const holds = (key: string, held: boolean) => autosave.markDraft(`policy-${key}`, held);

  // Both retention bounds are kept as typed until the pair is valid, then
  // saved together; null means "as saved".
  const [typed, setTyped] = useState<{ min: number | null; max: number | null }>({
    min: null,
    max: null
  });
  const bound = (side: "min" | "max") =>
    typed[side] ?? (side === "min" ? policy.min_retention_days : policy.max_retention_days);
  const retentionErrors: { min?: string; max?: string } = {};
  if (bound("min") > bound("max")) {
    if (typed.min !== null && typed.max === null) {
      retentionErrors.min = t("widget_admin_retention_window_min", { max: String(bound("max")) });
    } else {
      retentionErrors.max = t("widget_admin_retention_window_max", { min: String(bound("min")) });
    }
  }
  const retentionHeld = !!retentionErrors.min || !!retentionErrors.max;

  /** `null` puts a bound back to its saved value, for a field that rejects its text. */
  function commitRetention(side: "min" | "max", value: number | null) {
    const nextTyped = { ...typed, [side]: value };
    setTyped(nextTyped);
    const min = nextTyped.min ?? policy.min_retention_days;
    const max = nextTyped.max ?? policy.max_retention_days;
    if (min > max) return;
    const update: WidgetPolicyUpdate = {};
    if (min !== policy.min_retention_days) update.min_retention_days = min;
    if (max !== policy.max_retention_days) update.max_retention_days = max;
    setTyped({ min: null, max: null });
    if (Object.keys(update).length > 0) autosave.patch(update);
  }

  // A number that waited in a field is gone once the field rejects what
  // replaced it: it must not be sent with the other bound.
  function rejectRetention(side: "min" | "max", rejected: boolean) {
    holds(`retention-${side}`, rejected);
    if (rejected) commitRetention(side, null);
  }

  // A crossed retention window stays in its fields; leaving the page asks first.
  useEffect(() => {
    autosave.markDraft("policy-retention", retentionHeld);
  }, [autosave, retentionHeld]);

  const status = (message: string | undefined): Status =>
    message ? { type: "error", message } : undefined;

  return (
    <SettingsGroup
      title={t("widget_admin_policy")}
      description={t("widget_admin_policy_description")}
    >
      <WidgetFieldGrid layout="policy">
        <NumberInput
          label={t("widget_admin_policy_max_budget")}
          description={t("widget_admin_policy_max_budget_description")}
          value={policy.max_daily_token_budget}
          min={1000}
          max={MAX_DAILY_TOKEN_BUDGET}
          step={1000}
          isIntegerOnly
          status={status(state.refusals["max_daily_token_budget"])}
          onEntryErrorChange={(error) => holds("budget", error !== null)}
          onChange={(next) => autosave.patch({ max_daily_token_budget: next })}
        />
        <NumberInput
          label={t("widget_admin_policy_retention_min")}
          description={t("widget_admin_policy_retention_description")}
          value={bound("min")}
          min={0}
          max={MAX_RETENTION_DAYS}
          isIntegerOnly
          status={status(retentionErrors.min ?? state.refusals["min_retention_days"])}
          onEntryErrorChange={(error) => rejectRetention("min", error !== null)}
          onChange={(next) => commitRetention("min", next)}
        />
        <NumberInput
          label={t("widget_admin_policy_retention_max")}
          description={t("widget_admin_policy_retention_description")}
          value={bound("max")}
          min={0}
          max={MAX_RETENTION_DAYS}
          isIntegerOnly
          status={status(retentionErrors.max ?? state.refusals["max_retention_days"])}
          onEntryErrorChange={(error) => rejectRetention("max", error !== null)}
          onChange={(next) => commitRetention("max", next)}
        />
      </WidgetFieldGrid>
      <Switch
        label={t("widget_admin_policy_allow_none")}
        description={t("widget_admin_policy_allow_none_description")}
        value={policy.allow_bot_protection_none}
        labelPosition="start"
        labelSpacing="spread"
        width="100%"
        onChange={(checked) => autosave.patch({ allow_bot_protection_none: checked })}
      />
      <Switch
        label={t("widget_admin_policy_allow_external_tools")}
        description={t("widget_admin_policy_allow_external_tools_description")}
        value={policy.allow_external_tools}
        labelPosition="start"
        labelSpacing="spread"
        width="100%"
        onChange={(checked) => autosave.patch({ allow_external_tools: checked })}
      />
      <Switch
        label={t("widget_admin_policy_allow_web_search")}
        description={t("widget_admin_policy_allow_web_search_description")}
        value={policy.allow_web_search}
        labelPosition="start"
        labelSpacing="spread"
        width="100%"
        onChange={(checked) => autosave.patch({ allow_web_search: checked })}
      />
      <Switch
        label={t("widget_admin_policy_require_admin_approval")}
        description={t("widget_admin_policy_require_admin_approval_description")}
        value={policy.require_admin_approval}
        labelPosition="start"
        labelSpacing="spread"
        width="100%"
        onChange={(checked) => autosave.patch({ require_admin_approval: checked })}
      />
      {/* Leave drafts mounted, but discard a pending review when leaving Policy. */}
      {active && (
        <AccessApprovalSwitch
          required={policy.require_access_approval}
          onChange={(required) => autosave.patch({ require_access_approval: required })}
        />
      )}
    </SettingsGroup>
  );
}

function AccessApprovalSwitch({
  required,
  onChange
}: {
  required: boolean;
  onChange: (required: boolean) => void;
}) {
  const t = useTranslations();
  const format = useFormatter();
  const queryClient = useQueryClient();
  const [review, setReview] = useState<
    { status: "closed" | "loading" } | { status: "ready"; active: number | null }
  >({ status: "closed" });

  async function reviewAccessApproval() {
    if (review.status !== "closed") return;
    setReview({ status: "loading" });
    // Refresh even a cached zero. A publication in another session can change it.
    try {
      const overview = await queryClient.query({
        ...widgetOverviewQueryOptions(browserApi),
        staleTime: 0,
        retry: false
      });
      setReview({ status: "ready", active: overview.totals.active });
    } catch {
      setReview({ status: "ready", active: null });
    }
  }

  return (
    <>
      <Switch
        label={t("widget_admin_policy_require_access_approval")}
        description={t("widget_admin_policy_require_access_approval_description")}
        value={required}
        labelPosition="start"
        labelSpacing="spread"
        width="100%"
        isLoading={review.status === "loading"}
        onChange={(checked) => {
          if (checked) void reviewAccessApproval();
          else onChange(false);
        }}
      />
      <ConfirmDialogControlled
        open={review.status === "ready"}
        onOpenChange={(open) => {
          if (!open) setReview({ status: "closed" });
        }}
        title={t("widget_admin_policy_require_access_approval_confirm_title")}
        description={t("widget_admin_policy_require_access_approval_confirm_description")}
        confirmLabel={t("widget_admin_policy_require_access_approval_confirm_action")}
        onConfirm={() => {
          setReview({ status: "closed" });
          onChange(true);
        }}
      >
        <ul className="list-disc space-y-2 pl-5 text-sm">
          <li>{t("widget_admin_policy_require_access_approval_confirm_retained")}</li>
          <li>{t("widget_admin_policy_require_access_approval_confirm_how")}</li>
        </ul>
        {review.status === "ready" &&
          (review.active === null ? (
            <p className="text-ax-text-secondary text-sm">
              {t("widget_admin_policy_require_access_approval_confirm_unavailable")}
            </p>
          ) : (
            <dl className="border-ax-border flex items-baseline justify-between gap-3 border-t pt-3 text-sm">
              <dt>{t("widget_admin_policy_require_access_approval_confirm_active")}</dt>
              <dd className="font-semibold tabular-nums">{format.number(review.active)}</dd>
            </dl>
          ))}
      </ConfirmDialogControlled>
    </>
  );
}
