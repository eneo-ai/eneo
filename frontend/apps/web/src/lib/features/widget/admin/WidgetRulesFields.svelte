<!-- Where the widget may run and what it may cost: origins, limits, privacy, protection. -->
<script lang="ts">
  import type { Widget, WidgetPolicy } from "@eneo/eneo-js";
  import * as Alert from "$lib/components/ui/alert/index.js";
  import { Button } from "$lib/components/ui/button/index.js";
  import * as Card from "$lib/components/ui/card/index.js";
  import * as Field from "$lib/components/ui/field/index.js";
  import { Input } from "$lib/components/ui/input/index.js";
  import * as Select from "$lib/components/ui/select/index.js";
  import { Switch } from "$lib/components/ui/switch/index.js";
  import { Textarea } from "$lib/components/ui/textarea/index.js";
  import { m } from "$lib/paraglide/messages";
  import TriangleAlert from "@lucide/svelte/icons/triangle-alert";
  import { untrack } from "svelte";
  import { blockerLabel } from "./blockers";
  import { MAX_DAILY_TOKEN_BUDGET } from "@eneo/eneo-js/widgets/limits";
  import { MAX_ALLOWED_ORIGINS, parseOrigins } from "@eneo/eneo-js/widgets/origins";
  import { restoreWidgetFocus } from "./restoreWidgetFocus";
  import { TextDraft } from "./textDraft.svelte";
  import type { WidgetAutosave } from "./widgetAutosave.svelte";
  import { intlLocale } from "$lib/core/formatting/dateTime";

  type Props = {
    autosave: WidgetAutosave;
    policy: WidgetPolicy | null;
    canPublish: boolean;
  };

  let { autosave, policy, canPublish }: Props = $props();

  const widget = $derived(autosave.widget);
  const singleTurn = $derived(
    widget.privacy.retention_days === 0 ||
      policy?.max_retention_days === 0 ||
      widget.access_review?.retention_days === 0
  );
  const governedLocked = $derived(widget.status === "active" && !canPublish);
  // A locked field is described by why it is locked too.
  const governed = (ids: string | undefined) =>
    [governedLocked && "widget-rules-governed", ids].filter(Boolean).join(" ") || undefined;

  function limits(change: Partial<Widget["limits"]>) {
    autosave.patch({ limits: { ...widget.limits, ...change } });
  }
  function privacy(change: Partial<Widget["privacy"]>) {
    if (change.retention_days === 0) {
      delete rangeErrors.turns;
      delete pendingNumbers.turns;
    }
    autosave.patch({ privacy: { ...widget.privacy, ...change } });
  }
  // Numbers are committed when the field is left, never per keystroke: a
  // half-typed budget must not reach the API as "2". Out-of-range values
  // stay in the field with an error instead of a failed save.
  let rangeErrors = $state<Record<string, string>>({});
  // Keep typed values through a server response to a previous edit, including an empty field.
  let pendingNumbers = $state<Record<string, string>>({});
  const typedNumber = (key: string, saved: number | null | undefined) => (event: Event) => {
    const raw = (event.currentTarget as HTMLInputElement).value;
    if (raw === String(saved ?? "")) delete pendingNumbers[key];
    else pendingNumbers[key] = raw;
  };
  function commitNumber(
    event: Event,
    key: string,
    min: number,
    max: number,
    apply: (value: number) => void
  ) {
    // valueAsNumber is NaN for an empty field. Number("") is 0, which would
    // silently switch retention to "do not persist" when the policy permits 0.
    const value = (event.currentTarget as HTMLInputElement).valueAsNumber;
    if (!Number.isInteger(value) || value < min || value > max) {
      rangeErrors = {
        ...rangeErrors,
        [key]: m.widget_admin_value_out_of_range({
          min: min.toLocaleString(intlLocale()),
          max: max.toLocaleString(intlLocale())
        })
      };
      if (key === "retention") releaseRetention();
      return;
    }
    delete pendingNumbers[key];
    const { [key]: _cleared, ...rest } = rangeErrors;
    rangeErrors = rest;
    apply(value);
  }
  // The next cleanup deletes what a shorter period no longer keeps, so the field
  // holds the value until that is confirmed. A draft has had no visitors.
  let shorterRetention = $state<number | null>(null);
  // Not while another value is typed: leaving the field for Cancel would save that one.
  const asksRetention = $derived(
    shorterRetention !== null && pendingNumbers.retention === String(shorterRetention)
  );
  function commitRetention(days: number) {
    const kept = Math.min(
      widget.privacy.retention_days ?? 0,
      widget.access_review?.retention_days ?? Infinity
    );
    if (widget.status === "draft" || days >= kept) {
      releaseRetention();
      privacy({ retention_days: days });
      return;
    }
    shorterRetention = days;
    pendingNumbers.retention = String(days);
  }
  function settleRetention(save: boolean) {
    if (save && shorterRetention !== null) privacy({ retention_days: shorterRetention });
    delete pendingNumbers.retention;
    releaseRetention();
  }
  // The question goes, and with it the button that focus may be on or on its way to.
  function releaseRetention() {
    if (shorterRetention === null) return;
    shorterRetention = null;
    void restoreWidgetFocus(null, () => document.getElementById("widget-retention"));
  }
  const blockers = $derived(widget.activation_blockers);
  // What is wrong with a field: the value just typed, the value the server
  // refused, or the saved value breaking the organisation's policy.
  function problem(key: string, path: string, ...codes: string[]): string | undefined {
    if (rangeErrors[key]) return rangeErrors[key];
    if (autosave.refusals[path]) return autosave.refusals[path];
    const code = codes.find((candidate) => blockers.includes(candidate));
    return code ? blockerLabel(code) : undefined;
  }
  const budgetProblem = $derived(
    problem("budget", "limits.daily_token_budget", "daily_token_budget_exceeds_policy")
  );
  const retentionProblem = $derived(
    problem(
      "retention",
      "privacy.retention_days",
      "retention_below_policy_minimum",
      "retention_above_policy_maximum"
    )
  );
  const protectionProblem = $derived(
    problem("protection", "bot_protection", "bot_protection_none_not_allowed")
  );
  const describedBy = (key: string, help: string, error?: string) =>
    rangeErrors[key] || error ? `${help} widget-${key}-error` : help;
  const budgetMax = $derived(
    Math.min(policy?.max_daily_token_budget ?? MAX_DAILY_TOKEN_BUDGET, MAX_DAILY_TOKEN_BUDGET)
  );

  // The list is committed when the field is left, and only when every line
  // is an origin the API accepts; the text stays as typed until then.
  const origins = new TextDraft(
    () => autosave.widget.allowed_origins.join("\n"),
    (text) => {
      const parsed = parseOrigins(text);
      return parsed.invalid.length === 0 && !parsed.tooMany ? parsed.origins.join("\n") : null;
    }
  );
  const parsedOrigins = $derived(parseOrigins(origins.text));
  // A live widget must keep serving: the API refuses an empty list for it.
  const emptiedWhileActive = $derived(
    widget.status === "active" &&
      parsedOrigins.origins.length === 0 &&
      parsedOrigins.invalid.length === 0
  );
  let originsTouched = $state(false);
  const savedOrigins = $derived(widget.allowed_origins.join("\n"));
  // Typed back to the saved list, the field is explained as the saved list.
  const originsEdited = $derived(origins.text !== savedOrigins);
  const originsProblem = $derived.by(() => {
    if (originsTouched && originsEdited) {
      if (parsedOrigins.invalid.length > 0) {
        return m.widget_admin_origins_invalid({ origins: parsedOrigins.invalid.join(", ") });
      }
      if (parsedOrigins.tooMany) {
        return m.widget_admin_origins_too_many({ max: String(MAX_ALLOWED_ORIGINS) });
      }
      if (emptiedWhileActive) return blockerLabel("allowed_origins_empty");
    }
    if (autosave.refusals["allowed_origins"]) return autosave.refusals["allowed_origins"];
    if (widget.allowed_origins.length === 0) return blockerLabel("allowed_origins_empty");
    return undefined;
  });
  // Lines that cannot be sent yet hold back the valid ones with them, and a
  // valid list typed but not yet committed (blur) is an edit too.
  $effect(() => {
    const held =
      originsEdited &&
      (parsedOrigins.invalid.length > 0 ||
        parsedOrigins.tooMany ||
        parsedOrigins.origins.join("\n") !== savedOrigins);
    autosave.markDraft("allowed_origins", held);
    return () => autosave.markDraft("allowed_origins", false);
  });
  $effect(() => {
    autosave.markDraft(
      "rule-numbers",
      Object.keys(rangeErrors).length > 0 || Object.keys(pendingNumbers).length > 0
    );
    return () => autosave.markDraft("rule-numbers", false);
  });

  // An empty list held back only because the widget was live is sent once it
  // no longer is, not left in the field until it is edited again.
  let emptiedHeld = $state(false);
  $effect(() => {
    if (!emptiedHeld || widget.status === "active" || widget.status === "archived") return;
    untrack(commitOrigins);
  });

  function commitOrigins() {
    originsTouched = true;
    emptiedHeld = emptiedWhileActive;
    if (parsedOrigins.invalid.length > 0 || parsedOrigins.tooMany || emptiedWhileActive) return;
    const saved = widget.allowed_origins;
    if (parsedOrigins.origins.join("\n") !== saved.join("\n")) {
      autosave.patch({ allowed_origins: parsedOrigins.origins });
    }
  }

  const protectionLabels = $derived({
    altcha: m.widget_admin_bot_protection_altcha(),
    none: m.widget_admin_bot_protection_none()
  });
  const review = $derived(widget.access_review);
  const noneAllowed = $derived(policy ? policy.allow_bot_protection_none : true);
</script>

<div class="grid gap-6">
  {#if !autosave.unsaved && review && (review.retention_days !== widget.privacy.retention_days || review.daily_token_budget !== widget.limits.daily_token_budget || review.bot_protection !== widget.bot_protection)}
    <p class="bg-secondary rounded-lg px-3 py-2 text-sm">
      {m.widget_admin_effective_values({
        days: String(review.retention_days),
        budget: review.daily_token_budget.toLocaleString(intlLocale()),
        protection:
          review.bot_protection === "altcha" ? "ALTCHA" : m.widget_admin_bot_protection_none()
      })}
    </p>
  {/if}
  {#if governedLocked}
    <p
      id="widget-rules-governed"
      role="note"
      class="bg-secondary text-secondary rounded-lg px-3 py-2 text-sm"
    >
      {m.widget_admin_governed_while_active()}
    </p>
  {/if}
  <Card.Root>
    <Card.Header>
      <Card.Title><h2>{m.widget_admin_placement()}</h2></Card.Title>
      <Card.Description>{m.widget_admin_allowed_origins_description()}</Card.Description>
    </Card.Header>
    <Card.Content>
      <Field.Field data-invalid={!!originsProblem || undefined}>
        <Field.Label for="widget-origins">{m.widget_admin_allowed_origins()}</Field.Label>
        <Textarea
          id="widget-origins"
          rows={3}
          class="font-mono"
          placeholder={m.widget_admin_allowed_origins_placeholder()}
          disabled={governedLocked}
          aria-invalid={!!originsProblem}
          aria-describedby={governed(
            originsProblem ? "widget-origins-help widget-origins-error" : "widget-origins-help"
          )}
          bind:value={origins.text}
          onfocus={origins.focus}
          onblur={origins.blur}
          onchange={commitOrigins}
        />
        <Field.Description id="widget-origins-help"
          >{m.widget_admin_allowed_origins_help()}</Field.Description
        >
        {#if originsProblem}
          <Field.Error id="widget-origins-error">{originsProblem}</Field.Error>
        {/if}
      </Field.Field>
    </Card.Content>
  </Card.Root>

  <Card.Root>
    <Card.Header>
      <Card.Title><h2>{m.widget_admin_limits()}</h2></Card.Title>
      <Card.Description>{m.widget_admin_limits_description()}</Card.Description>
    </Card.Header>
    <Card.Content>
      <Field.Group class="grid gap-6 sm:grid-cols-2">
        <Field.Field data-invalid={budgetProblem ? true : undefined}>
          <Field.Label for="widget-budget">{m.widget_admin_daily_budget()}</Field.Label>
          <Input
            id="widget-budget"
            type="number"
            min={1000}
            step={1000}
            max={budgetMax}
            value={pendingNumbers["budget"] ?? widget.limits.daily_token_budget}
            oninput={typedNumber("budget", widget.limits.daily_token_budget)}
            aria-invalid={!!budgetProblem}
            aria-describedby={describedBy("budget", "widget-budget-help", budgetProblem)}
            onchange={(event) =>
              commitNumber(event, "budget", 1000, budgetMax, (value) =>
                limits({ daily_token_budget: value })
              )}
          />
          {#if budgetProblem}
            <Field.Error id="widget-budget-error">{budgetProblem}</Field.Error>
          {/if}
          <Field.Description id="widget-budget-help">
            {policy
              ? m.widget_admin_daily_budget_description_policy({
                  max: policy.max_daily_token_budget.toLocaleString(intlLocale())
                })
              : m.widget_admin_daily_budget_description()}
          </Field.Description>
        </Field.Field>
        <Field.Field data-invalid={rangeErrors["visitor-rate"] ? true : undefined}>
          <Field.Label for="widget-visitor-rate"
            >{m.widget_admin_messages_per_visitor()}</Field.Label
          >
          <Input
            id="widget-visitor-rate"
            type="number"
            min={1}
            max={100}
            value={pendingNumbers["visitor-rate"] ?? widget.limits.messages_per_visitor_10min}
            oninput={typedNumber("visitor-rate", widget.limits.messages_per_visitor_10min)}
            aria-invalid={!!rangeErrors["visitor-rate"]}
            aria-describedby={describedBy("visitor-rate", "widget-visitor-rate-help")}
            onchange={(event) =>
              commitNumber(event, "visitor-rate", 1, 100, (value) =>
                limits({ messages_per_visitor_10min: value })
              )}
          />
          {#if rangeErrors["visitor-rate"]}
            <Field.Error id="widget-visitor-rate-error">{rangeErrors["visitor-rate"]}</Field.Error>
          {/if}
          <Field.Description id="widget-visitor-rate-help"
            >{m.widget_admin_messages_per_visitor_description()}</Field.Description
          >
        </Field.Field>
        <Field.Field data-invalid={rangeErrors["ip-rate"] ? true : undefined}>
          <Field.Label for="widget-ip-rate">{m.widget_admin_messages_per_ip()}</Field.Label>
          <Input
            id="widget-ip-rate"
            type="number"
            min={1}
            max={1000}
            value={pendingNumbers["ip-rate"] ?? widget.limits.messages_per_ip_hour}
            oninput={typedNumber("ip-rate", widget.limits.messages_per_ip_hour)}
            aria-invalid={!!rangeErrors["ip-rate"]}
            aria-describedby={describedBy("ip-rate", "widget-ip-rate-help")}
            onchange={(event) =>
              commitNumber(event, "ip-rate", 1, 1000, (value) =>
                limits({ messages_per_ip_hour: value })
              )}
          />
          {#if rangeErrors["ip-rate"]}
            <Field.Error id="widget-ip-rate-error">{rangeErrors["ip-rate"]}</Field.Error>
          {/if}
          <Field.Description id="widget-ip-rate-help"
            >{m.widget_admin_messages_per_ip_description()}</Field.Description
          >
        </Field.Field>
        <Field.Field data-invalid={rangeErrors["question-chars"] ? true : undefined}>
          <Field.Label for="widget-question-chars"
            >{m.widget_admin_max_question_chars()}</Field.Label
          >
          <Input
            id="widget-question-chars"
            type="number"
            min={100}
            max={8000}
            step={100}
            value={pendingNumbers["question-chars"] ?? widget.limits.max_question_chars}
            oninput={typedNumber("question-chars", widget.limits.max_question_chars)}
            aria-invalid={!!rangeErrors["question-chars"]}
            aria-describedby={describedBy("question-chars", "widget-question-chars-help")}
            onchange={(event) =>
              commitNumber(event, "question-chars", 100, 8000, (value) =>
                limits({ max_question_chars: value })
              )}
          />
          {#if rangeErrors["question-chars"]}
            <Field.Error id="widget-question-chars-error"
              >{rangeErrors["question-chars"]}</Field.Error
            >
          {/if}
          <Field.Description id="widget-question-chars-help"
            >{m.widget_admin_max_question_chars_description()}</Field.Description
          >
        </Field.Field>
        <Field.Field data-invalid={rangeErrors.turns ? true : undefined}>
          <Field.Label for="widget-turns">{m.widget_admin_max_turns()}</Field.Label>
          {#key singleTurn}
            <Input
              id="widget-turns"
              disabled={singleTurn}
              type="number"
              min={1}
              max={100}
              value={pendingNumbers["turns"] ?? widget.limits.max_session_turns}
              oninput={typedNumber("turns", widget.limits.max_session_turns)}
              aria-invalid={!!rangeErrors.turns}
              aria-describedby={describedBy("turns", "widget-turns-help")}
              onchange={(event) =>
                commitNumber(event, "turns", 1, 100, (value) =>
                  limits({ max_session_turns: value })
                )}
            />
          {/key}
          {#if rangeErrors.turns}
            <Field.Error id="widget-turns-error">{rangeErrors.turns}</Field.Error>
          {/if}
          <Field.Description id="widget-turns-help"
            >{singleTurn
              ? m.widget_admin_single_turn_help()
              : m.widget_admin_max_turns_description()}</Field.Description
          >
        </Field.Field>
      </Field.Group>
    </Card.Content>
  </Card.Root>

  <Card.Root>
    <Card.Header>
      <Card.Title><h2>{m.widget_admin_privacy()}</h2></Card.Title>
      <Card.Description>{m.widget_admin_privacy_description()}</Card.Description>
    </Card.Header>
    <Card.Content>
      <Field.Group class="grid gap-6">
        <Field.Field data-invalid={retentionProblem ? true : undefined}>
          <Field.Label for="widget-retention">{m.widget_admin_retention()}</Field.Label>
          <Input
            id="widget-retention"
            type="number"
            class="max-w-40"
            disabled={governedLocked}
            min={policy?.min_retention_days ?? 0}
            max={policy?.max_retention_days ?? 3650}
            value={pendingNumbers["retention"] ?? widget.privacy.retention_days}
            oninput={typedNumber("retention", widget.privacy.retention_days)}
            aria-invalid={!!retentionProblem}
            aria-describedby={governed(
              describedBy("retention", "widget-retention-help", retentionProblem)
            )}
            onchange={(event) =>
              commitNumber(
                event,
                "retention",
                policy?.min_retention_days ?? 0,
                policy?.max_retention_days ?? 3650,
                commitRetention
              )}
          />
          {#if retentionProblem}
            <Field.Error id="widget-retention-error">{retentionProblem}</Field.Error>
          {/if}
          <Field.Description id="widget-retention-help">
            {policy
              ? m.widget_admin_retention_description_policy({
                  min: String(policy.min_retention_days),
                  max: String(policy.max_retention_days)
                })
              : m.widget_admin_retention_description()}
          </Field.Description>
          {#if asksRetention}
            <Alert.Root>
              <TriangleAlert aria-hidden="true" />
              <Alert.Description>{m.widget_admin_retention_shorter_warning()}</Alert.Description>
              <div class="col-start-2 mt-2 flex flex-wrap gap-2">
                <Button variant="destructive" onclick={() => settleRetention(true)}
                  >{m.widget_admin_retention_shorter_save()}</Button
                >
                <Button variant="outline" onclick={() => settleRetention(false)}
                  >{m.cancel()}</Button
                >
              </div>
            </Alert.Root>
          {/if}
        </Field.Field>
        <Field.Field orientation="horizontal">
          <Field.Content>
            <Field.Label for="widget-feedback-text"
              >{m.widget_admin_store_feedback_text()}</Field.Label
            >
            <Field.Description id="widget-feedback-text-help"
              >{singleTurn
                ? m.widget_admin_single_turn_help()
                : m.widget_admin_store_feedback_text_description()}</Field.Description
            >
          </Field.Content>
          <Switch
            id="widget-feedback-text"
            aria-describedby={governed("widget-feedback-text-help")}
            disabled={governedLocked || singleTurn}
            checked={widget.privacy.store_feedback_text ?? false}
            onCheckedChange={(checked) => privacy({ store_feedback_text: checked })}
          />
        </Field.Field>
      </Field.Group>
    </Card.Content>
  </Card.Root>

  <Card.Root>
    <Card.Header>
      <Card.Title><h2>{m.widget_admin_protection()}</h2></Card.Title>
      <Card.Description>{m.widget_admin_bot_protection_description()}</Card.Description>
    </Card.Header>
    <Card.Content>
      <Field.Field data-invalid={protectionProblem ? true : undefined}>
        <Field.Label for="widget-protection">{m.widget_admin_bot_protection()}</Field.Label>
        <Select.Root
          type="single"
          value={widget.bot_protection}
          disabled={governedLocked}
          onValueChange={(value) =>
            autosave.patch({ bot_protection: value as NonNullable<Widget["bot_protection"]> })}
        >
          <Select.Trigger
            id="widget-protection"
            class="w-full sm:max-w-md"
            aria-invalid={!!protectionProblem}
            aria-describedby={governed(
              [
                !noneAllowed && !protectionProblem && "widget-protection-help",
                protectionProblem && "widget-protection-error"
              ]
                .filter(Boolean)
                .join(" ") || undefined
            )}
          >
            <span data-slot="select-value">{protectionLabels[widget.bot_protection]}</span>
          </Select.Trigger>
          <Select.Content>
            <Select.Item value="altcha" label={protectionLabels.altcha}
              >{protectionLabels.altcha}</Select.Item
            >
            <Select.Item value="none" label={protectionLabels.none} disabled={!noneAllowed}
              >{protectionLabels.none}</Select.Item
            >
          </Select.Content>
        </Select.Root>
        {#if !noneAllowed && !protectionProblem}
          <Field.Description id="widget-protection-help"
            >{m.widget_admin_blocker_bot_protection()}</Field.Description
          >
        {/if}
        {#if protectionProblem}
          <Field.Error id="widget-protection-error">{protectionProblem}</Field.Error>
        {/if}
      </Field.Field>
    </Card.Content>
  </Card.Root>
</div>
