"use client";

import { Banner } from "@astryxdesign/core/Banner";
import { Button } from "@astryxdesign/core/Button";
import { NumberInput } from "@astryxdesign/core/NumberInput";
import { Selector } from "@astryxdesign/core/Selector";
import { TextArea } from "@astryxdesign/core/TextArea";
import { useLocale, useTranslations } from "use-intl";
import { useEffect, useRef, useState, type Ref } from "react";
import { Switch } from "@astryxdesign/core/Switch";
import { SettingsGroup } from "@/components/composites/settings-rows";
import { useFocusRescue } from "@/lib/focus-rescue";
import type { AutosaveSnapshot, Widget, WidgetAutosave } from "./autosave";
import { blockerLabel } from "./blockers";
import { MAX_DAILY_TOKEN_BUDGET } from "@eneo/eneo-js/widgets/limits";
import { MAX_ALLOWED_ORIGINS, parseOrigins } from "@eneo/eneo-js/widgets/origins";
import type { WidgetPolicy } from "./queries";
import { useTextDraft } from "./use-text-draft";
import { WidgetFieldGrid } from "./widget-field-grid";

type Status = { type: "error"; message: string } | undefined;

/** A whole number committed when the field is left; out of range stays in the field with an error. */
function RuleNumber({
  ref,
  label,
  description,
  value,
  min,
  max,
  step,
  problem,
  disabledMessage,
  onCommit,
  onRange,
  onTyping
}: {
  ref?: Ref<HTMLInputElement>;
  label: string;
  description: string;
  value: number;
  min: number;
  max: number;
  step?: number;
  /** The server's or the policy's objection to the saved value. */
  problem?: string;
  /** Why the field cannot be changed now; set, the field is disabled. */
  disabledMessage?: string;
  onCommit: (value: number) => void;
  /** Told whether the field holds a value it cannot send. */
  onRange: (held: boolean) => void;
  /** Told the text as it is typed, and null when the field is left. */
  onTyping?: (text: string | null) => void;
}) {
  const t = useTranslations();
  const locale = useLocale();
  const [rangeError, setRangeError] = useState<string | null>(null);
  // Text that is no whole number stays in the field, which says so itself.
  const [isRejected, setIsRejected] = useState(false);
  const held = rangeError !== null || isRejected;
  // The parent's callback is read through a ref: reporting a held state
  // re-renders the parent, which hands down a new callback, and an effect
  // keyed on it would report again without end.
  const report = useRef(onRange);
  useEffect(() => {
    report.current = onRange;
  });
  useEffect(() => {
    report.current(held);
    return () => report.current(false);
  }, [held]);
  const message = rangeError ?? problem;
  const status: Status = message ? { type: "error", message } : undefined;
  return (
    <NumberInput
      ref={ref}
      label={label}
      description={description}
      value={value}
      min={min}
      max={max}
      step={step ?? 1}
      isIntegerOnly
      status={status}
      isDisabled={disabledMessage !== undefined}
      disabledMessage={disabledMessage}
      onEntryErrorChange={(error) => setIsRejected(error !== null)}
      onInput={(event) => onTyping?.((event.target as HTMLInputElement).value)}
      onBlur={() => onTyping?.(null)}
      onChange={(next) => {
        if (next === null || !Number.isInteger(next) || next < min || next > max) {
          setRangeError(
            t("widget_admin_value_out_of_range", {
              min: min.toLocaleString(locale === "sv" ? "sv-SE" : "en-US"),
              max: max.toLocaleString(locale === "sv" ? "sv-SE" : "en-US")
            })
          );
          return;
        }
        setRangeError(null);
        onCommit(next);
      }}
    />
  );
}

/** Where the widget may run and what it may cost: origins, limits, privacy, protection. */
export function WidgetRulesFields({
  autosave,
  state,
  policy,
  canPublish
}: {
  autosave: WidgetAutosave;
  state: AutosaveSnapshot<Widget>;
  policy: WidgetPolicy | null;
  canPublish: boolean;
}) {
  const t = useTranslations();
  const widget = state.widget;
  const locale = useLocale();
  const review = widget.access_review;
  const singleTurn =
    widget.privacy.retention_days === 0 ||
    policy?.max_retention_days === 0 ||
    review?.retention_days === 0;
  const blockers = widget.activation_blockers;
  const governedLocked = widget.status === "active" && !canPublish;
  const governedMessage = governedLocked ? t("widget_admin_governed_while_active") : undefined;
  const limits = (change: Partial<Widget["limits"]>) =>
    autosave.patch({ limits: { ...widget.limits, ...change } });
  const privacy = (change: Partial<Widget["privacy"]>) =>
    autosave.patch({ privacy: { ...widget.privacy, ...change } });

  // The next cleanup deletes what a shorter period no longer keeps, so the field
  // holds the value until that is confirmed. A draft has had no visitors.
  const [shorterRetention, setShorterRetention] = useState<number | null>(null);
  const [retentionHeld, setRetentionHeld] = useState(false);
  const [typedRetention, setTypedRetention] = useState<string | null>(null);
  const retentionField = useRef<HTMLInputElement>(null);
  const rescueFocus = useFocusRescue();
  const savedRetention = widget.privacy.retention_days ?? 0;
  function commitRetention(days: number) {
    const kept = Math.min(savedRetention, review?.retention_days ?? Infinity);
    const shorter = widget.status !== "draft" && days < kept;
    setShorterRetention(shorter ? days : null);
    setTypedRetention(null);
    if (!shorter && days !== savedRetention) privacy({ retention_days: days });
  }
  function settleRetention(save: boolean) {
    if (save && shorterRetention !== null) privacy({ retention_days: shorterRetention });
    setShorterRetention(null);
  }
  const holdsRetention = shorterRetention !== null;
  // Going to its buttons leaves the field, which commits another period typed there.
  const asksRetention =
    holdsRetention &&
    !retentionHeld &&
    (typedRetention === null || typedRetention === String(shorterRetention));
  // The question can go while focus is on one of its buttons, or on the way there.
  useEffect(() => {
    const field = retentionField.current;
    if (asksRetention) return () => rescueFocus(field);
  }, [asksRetention, rescueFocus]);
  useEffect(() => {
    autosave.markDraft("rule-retention-shorter", holdsRetention);
    return () => autosave.markDraft("rule-retention-shorter", false);
  }, [autosave, holdsRetention]);

  // What is wrong with a field: the value the server refused, or the saved
  // value breaking the organisation's policy.
  const problem = (path: string, ...codes: string[]): string | undefined => {
    if (state.refusals[path]) return state.refusals[path];
    const code = codes.find((candidate) => blockers.includes(candidate));
    return code ? blockerLabel(code, t) : undefined;
  };
  const budgetMax = Math.min(
    policy?.max_daily_token_budget ?? MAX_DAILY_TOKEN_BUDGET,
    MAX_DAILY_TOKEN_BUDGET
  );
  // Each number field reports whether it holds a value it cannot send.
  const range = (key: string) => (held: boolean) => autosave.markDraft(`rule-${key}`, held);

  // The list is committed when the field is left, and only when every line
  // is an origin the API accepts; the text stays as typed until then.
  const savedOrigins = widget.allowed_origins.join("\n");
  const origins = useTextDraft(savedOrigins, (text) => {
    const parsed = parseOrigins(text);
    return parsed.invalid.length === 0 && !parsed.tooMany ? parsed.origins.join("\n") : null;
  });
  const parsedOrigins = parseOrigins(origins.text);
  // A live widget must keep serving: the API refuses an empty list for it.
  const emptiedWhileActive =
    widget.status === "active" &&
    parsedOrigins.origins.length === 0 &&
    parsedOrigins.invalid.length === 0;
  const [originsTouched, setOriginsTouched] = useState(false);
  // Left, or typed back, as saved, the field is explained as the saved list.
  const originsEdited = origins.text !== savedOrigins;
  const originsChecked = originsTouched && originsEdited;
  const originsProblem =
    originsChecked && parsedOrigins.invalid.length > 0
      ? t("widget_admin_origins_invalid", { origins: parsedOrigins.invalid.join(", ") })
      : originsChecked && parsedOrigins.tooMany
        ? t("widget_admin_origins_too_many", { max: MAX_ALLOWED_ORIGINS })
        : originsChecked && emptiedWhileActive
          ? blockerLabel("allowed_origins_empty", t)
          : (state.refusals["allowed_origins"] ??
            (widget.allowed_origins.length === 0
              ? blockerLabel("allowed_origins_empty", t)
              : undefined));
  // Lines that cannot be sent yet hold back the valid ones with them, and a
  // valid list typed but not yet committed (blur) is an edit too.
  const originsHeld =
    originsEdited &&
    (parsedOrigins.invalid.length > 0 ||
      parsedOrigins.tooMany ||
      parsedOrigins.origins.join("\n") !== savedOrigins);
  useEffect(() => {
    autosave.markDraft("allowed_origins", originsHeld);
    return () => autosave.markDraft("allowed_origins", false);
  }, [autosave, originsHeld]);

  // An empty list held back only because the widget was live is sent once it
  // no longer is, not left in the field until it is edited again.
  const [emptiedHeld, setEmptiedHeld] = useState(false);
  const [wasActive, setWasActive] = useState(widget.status === "active");
  if ((widget.status === "active") !== wasActive) {
    setWasActive(widget.status === "active");
    if (emptiedHeld && widget.status !== "active" && widget.status !== "archived") {
      setEmptiedHeld(false);
      if (parsedOrigins.invalid.length === 0 && !parsedOrigins.tooMany) {
        autosave.patch({ allowed_origins: parsedOrigins.origins });
      }
    }
  }

  function commitOrigins() {
    origins.onBlur();
    setOriginsTouched(true);
    setEmptiedHeld(emptiedWhileActive);
    if (parsedOrigins.invalid.length > 0 || parsedOrigins.tooMany || emptiedWhileActive) return;
    if (parsedOrigins.origins.join("\n") !== savedOrigins) {
      autosave.patch({ allowed_origins: parsedOrigins.origins });
    }
  }

  const noneAllowed = policy ? policy.allow_bot_protection_none : true;
  const protectionProblem = problem("bot_protection", "bot_protection_none_not_allowed");

  return (
    <div className="grid gap-6">
      {!state.unsaved &&
        review &&
        (review.retention_days !== widget.privacy.retention_days ||
          review.daily_token_budget !== widget.limits.daily_token_budget ||
          review.bot_protection !== widget.bot_protection) && (
          <p className="bg-ax-muted text-ax-text rounded-lg px-3 py-2 text-sm">
            {t("widget_admin_effective_values", {
              days: String(review.retention_days),
              budget: review.daily_token_budget.toLocaleString(locale),
              protection:
                review.bot_protection === "altcha"
                  ? "ALTCHA"
                  : t("widget_admin_bot_protection_none")
            })}
          </p>
        )}
      {governedLocked && (
        <p role="note" className="bg-ax-muted text-ax-text rounded-lg px-3 py-2 text-sm">
          {governedMessage}
        </p>
      )}
      <SettingsGroup
        title={t("widget_admin_placement")}
        description={t("widget_admin_allowed_origins_description")}
      >
        <TextArea
          label={t("widget_admin_allowed_origins")}
          description={t("widget_admin_allowed_origins_help")}
          rows={3}
          placeholder={t("widget_admin_allowed_origins_placeholder")}
          value={origins.text}
          onChange={origins.setText}
          onFocus={origins.onFocus}
          onBlur={commitOrigins}
          status={originsProblem ? { type: "error", message: originsProblem } : undefined}
          isDisabled={governedLocked}
          disabledMessage={governedMessage}
          hasSpellCheck={false}
          width="100%"
        />
      </SettingsGroup>

      <SettingsGroup
        title={t("widget_admin_limits")}
        description={t("widget_admin_limits_description")}
      >
        <WidgetFieldGrid>
          <RuleNumber
            label={t("widget_admin_daily_budget")}
            description={
              policy
                ? t("widget_admin_daily_budget_description_policy", {
                    max: policy.max_daily_token_budget.toLocaleString(locale)
                  })
                : t("widget_admin_daily_budget_description")
            }
            value={widget.limits.daily_token_budget ?? 0}
            min={1000}
            max={budgetMax}
            step={1000}
            problem={problem("limits.daily_token_budget", "daily_token_budget_exceeds_policy")}
            onCommit={(value) => limits({ daily_token_budget: value })}
            onRange={range("budget")}
          />
          <RuleNumber
            label={t("widget_admin_messages_per_visitor")}
            description={t("widget_admin_messages_per_visitor_description")}
            value={widget.limits.messages_per_visitor_10min ?? 10}
            min={1}
            max={100}
            onCommit={(value) => limits({ messages_per_visitor_10min: value })}
            onRange={range("visitor-rate")}
          />
          <RuleNumber
            label={t("widget_admin_messages_per_ip")}
            description={t("widget_admin_messages_per_ip_description")}
            value={widget.limits.messages_per_ip_hour ?? 0}
            min={1}
            max={1000}
            onCommit={(value) => limits({ messages_per_ip_hour: value })}
            onRange={range("ip-rate")}
          />
          <RuleNumber
            label={t("widget_admin_max_question_chars")}
            description={t("widget_admin_max_question_chars_description")}
            value={widget.limits.max_question_chars ?? 0}
            min={100}
            max={8000}
            step={100}
            onCommit={(value) => limits({ max_question_chars: value })}
            onRange={range("question-chars")}
          />
          <RuleNumber
            label={t("widget_admin_max_turns")}
            key={singleTurn ? "single" : "multiple"}
            disabledMessage={singleTurn ? t("widget_admin_single_turn_help") : undefined}
            description={t("widget_admin_max_turns_description")}
            value={widget.limits.max_session_turns ?? 0}
            min={1}
            max={100}
            onCommit={(value) => limits({ max_session_turns: value })}
            onRange={range("turns")}
          />
        </WidgetFieldGrid>
      </SettingsGroup>

      <SettingsGroup
        title={t("widget_admin_privacy")}
        description={t("widget_admin_privacy_description")}
      >
        <RuleNumber
          ref={retentionField}
          label={t("widget_admin_retention")}
          description={
            policy
              ? t("widget_admin_retention_description_policy", {
                  min: policy.min_retention_days,
                  max: policy.max_retention_days
                })
              : t("widget_admin_retention_description")
          }
          value={shorterRetention ?? savedRetention}
          min={policy?.min_retention_days ?? 0}
          max={policy?.max_retention_days ?? 3650}
          problem={problem(
            "privacy.retention_days",
            "retention_below_policy_minimum",
            "retention_above_policy_maximum"
          )}
          disabledMessage={governedMessage}
          onCommit={commitRetention}
          onRange={(held) => {
            range("retention")(held);
            setRetentionHeld(held);
          }}
          onTyping={setTypedRetention}
        />
        {asksRetention && (
          <Banner
            role="alert"
            status="warning"
            title={t("widget_admin_retention_shorter_warning")}
            endContent={
              <>
                <Button
                  size="sm"
                  variant="destructive"
                  label={t("widget_admin_retention_shorter_save")}
                  onClick={() => settleRetention(true)}
                />
                <Button size="sm" label={t("cancel")} onClick={() => settleRetention(false)} />
              </>
            }
          />
        )}
        <Switch
          label={t("widget_admin_store_feedback_text")}
          description={t("widget_admin_store_feedback_text_description")}
          value={widget.privacy.store_feedback_text ?? false}
          labelPosition="start"
          labelSpacing="spread"
          width="100%"
          isDisabled={governedLocked || singleTurn}
          disabledMessage={singleTurn ? t("widget_admin_single_turn_help") : governedMessage}
          onChange={(checked) => privacy({ store_feedback_text: checked })}
        />
      </SettingsGroup>

      <SettingsGroup
        title={t("widget_admin_protection")}
        description={t("widget_admin_bot_protection_description")}
      >
        <Selector
          label={t("widget_admin_bot_protection")}
          description={
            !noneAllowed && !protectionProblem
              ? t("widget_admin_blocker_bot_protection")
              : undefined
          }
          options={[
            { value: "altcha", label: t("widget_admin_bot_protection_altcha") },
            { value: "none", label: t("widget_admin_bot_protection_none"), disabled: !noneAllowed }
          ]}
          value={widget.bot_protection}
          isDisabled={governedLocked}
          disabledMessage={governedMessage}
          onChange={(value) =>
            autosave.patch({ bot_protection: value as NonNullable<Widget["bot_protection"]> })
          }
          status={protectionProblem ? { type: "error", message: protectionProblem } : undefined}
          width="100%"
        />
      </SettingsGroup>
    </div>
  );
}
