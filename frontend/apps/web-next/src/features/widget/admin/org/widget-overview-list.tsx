"use client";

import { isWidgetPaused } from "@eneo/eneo-js/widgets/publication";

import { Badge } from "@astryxdesign/core/Badge";
import { Button } from "@astryxdesign/core/Button";
import { ProgressBar } from "@astryxdesign/core/ProgressBar";
import { useQueryClient } from "@tanstack/react-query";
import { ArrowRight, LockKeyhole, Pause, Play } from "lucide-react";
import { externalToolServers } from "@eneo/eneo-js/widgets/access-review";
import { WidgetAccessReview } from "../widget-access-review";
import { WidgetActivation } from "../widget-activation";
import { ConfirmDialogControlled } from "@/components/composites/confirm-dialog";
import { useFocusRescue } from "@/lib/focus-rescue";
import Link from "@/lib/link";
import { browserApi } from "@/lib/api/browser";
import { useLocale, useTranslations } from "use-intl";
import { useId, useRef, useState } from "react";
import { Switch } from "@astryxdesign/core/Switch";
import { blockerLabel } from "../blockers";
import { toastWidgetError } from "../errors";
import { spaceWidgetsQueryOptions, widgetApi } from "../queries";
import {
  widgetOverviewQueryOptions,
  WIDGET_OVERVIEW_KEY,
  type WidgetOverview,
  type WidgetOverviewItem
} from "./queries";

/**
 * The organisation's widgets at a glance, one card each: where it lives,
 * whether it is serving visitors and how much it is used. Cards instead of a
 * wide table so nothing needs to scroll sideways and each widget reads as a
 * unit on any screen.
 */
export function WidgetOverviewList({ overview }: { overview: WidgetOverview }) {
  const t = useTranslations();
  const locale = useLocale();
  const queryClient = useQueryClient();
  const activeFilter = useRef<HTMLInputElement>(null);
  const rescueFocus = useFocusRescue();
  const activationNoticeId = useId();
  const intlLocale = locale === "sv" ? "sv-SE" : "en-US";
  const number = new Intl.NumberFormat(intlLocale);
  const day = new Intl.DateTimeFormat(intlLocale, { day: "numeric", month: "short" });

  // Keep the reviewed item stable even when the overview refreshes.
  const [review, setReview] = useState<WidgetOverviewItem | null>(null);
  const [toPause, setToPause] = useState<WidgetOverviewItem | null>(null);
  const lockingPause = toPause?.status === "paused";
  const [busyId, setBusyId] = useState<string | null>(null);
  const [onlyActive, setOnlyActive] = useState(false);

  async function refresh(item: WidgetOverviewItem) {
    await Promise.all([
      queryClient.invalidateQueries({ queryKey: WIDGET_OVERVIEW_KEY }),
      queryClient.invalidateQueries({
        queryKey: spaceWidgetsQueryOptions(browserApi, item.space_id).queryKey
      })
    ]);
  }
  async function pause(item: WidgetOverviewItem) {
    if (busyId) return;
    setBusyId(item.id);
    try {
      await widgetApi.pause(item.id);
      setToPause(null);
      await refresh(item);
      rescueFocus(() =>
        onlyActive ? activeFilter.current : document.getElementById(`widget-title-${item.id}`)
      );
    } catch (error) {
      toastWidgetError(error, t);
    } finally {
      setBusyId(null);
    }
  }

  const items = onlyActive
    ? overview.items.filter((item) => item.status === "active")
    : overview.items;

  const statusLabel = (item: WidgetOverviewItem) =>
    item.status === "active"
      ? t("widget_admin_status_active")
      : item.status === "paused_by_admin"
        ? t("widget_admin_status_paused_by_admin")
        : isWidgetPaused(item.status)
          ? t("widget_admin_status_paused")
          : item.status === "archived"
            ? t("widget_admin_status_archived")
            : t("widget_admin_status_draft");
  const widgetHref = (item: WidgetOverviewItem) =>
    `/spaces/${item.space_id}/assistants/${item.target_id}/widget?widget=${item.id}`;
  const blockedReason = (item: WidgetOverviewItem) => {
    const reasons = item.activation_blockers.map((code) => blockerLabel(code, t));
    return reasons.join(", ");
  };
  const budgetPercent = (item: WidgetOverviewItem) =>
    item.daily_token_budget
      ? Math.min(100, Math.round((item.budget_used_today / item.daily_token_budget) * 100))
      : 0;

  if (overview.items.length === 0) {
    return <p className="text-ax-text-secondary text-sm">{t("widget_admin_overview_empty")}</p>;
  }

  return (
    <div className="flex flex-col gap-4">
      <div className="flex justify-end">
        <Switch
          ref={activeFilter}
          label={t("widget_admin_overview_only_active")}
          value={onlyActive}
          labelPosition="start"
          onChange={setOnlyActive}
        />
      </div>

      {items.some((item) => item.status === "draft" || isWidgetPaused(item.status)) && (
        <p id={activationNoticeId} className="text-ax-text-secondary text-sm">
          {items.some((item) => item.access_review?.approval_required)
            ? t("widget_admin_external_tools_note")
            : t("widget_admin_visitor_access_specialists")}
        </p>
      )}
      <ul className="grid gap-4 xl:grid-cols-2" aria-label={t("widget_admin_overview_caption")}>
        {items.map((item) => {
          const reason = blockedReason(item);
          const servers = item.status === "archived" ? [] : externalToolServers(item.access_review);
          const percent = budgetPercent(item);
          return (
            <li key={item.id}>
              <article className="bg-ax-card border-ax-border flex h-full flex-col gap-4 rounded-xl border p-4">
                <div className="border-ax-border flex flex-wrap items-start justify-between gap-2 border-b pb-3">
                  <div className="min-w-0">
                    <h2
                      id={`widget-title-${item.id}`}
                      tabIndex={-1}
                      className="flex flex-wrap items-center gap-2 text-base font-semibold"
                    >
                      {item.status === "archived" ? (
                        item.name
                      ) : (
                        <Link
                          className="inline-flex min-h-6 min-w-6 items-center underline-offset-2 hover:underline pointer-coarse:min-h-11 pointer-coarse:min-w-11"
                          href={widgetHref(item)}
                        >
                          {item.name}
                        </Link>
                      )}
                      <Badge
                        variant={
                          item.status === "active"
                            ? "success"
                            : isWidgetPaused(item.status)
                              ? "warning"
                              : "neutral"
                        }
                        label={statusLabel(item)}
                      />
                    </h2>
                    <p className="text-ax-text-secondary text-sm">
                      {item.space_name ?? "–"} · {item.assistant_name ?? "–"} ·{" "}
                      {item.allowed_origins.length === 1
                        ? t("widget_admin_overview_origins_one")
                        : t("widget_admin_overview_origins", {
                            count: number.format(item.allowed_origins.length)
                          })}
                    </p>
                  </div>
                  {item.status !== "archived" && (
                    <Link
                      className="text-ax-accent inline-flex min-h-6 min-w-6 items-center gap-1 text-sm underline-offset-2 hover:underline pointer-coarse:min-h-11 pointer-coarse:min-w-11"
                      href={widgetHref(item)}
                      aria-label={t("widget_admin_overview_open", { name: item.name })}
                    >
                      {t("widget_admin_open")}
                      <ArrowRight className="size-4" aria-hidden="true" />
                    </Link>
                  )}
                </div>

                {item.status === "active" && reason && (
                  // Live, but not serving as configured: say so where the badge says "Aktiv".
                  <p className="bg-ax-orange-muted text-ax-orange rounded-lg px-3 py-2 text-sm">
                    {t("widget_admin_overview_active_issues", { reasons: reason })}
                  </p>
                )}
                {item.status !== "archived" && (
                  <>
                    {servers.length > 0 && (
                      // The widget's reach beyond Eneo: what an anonymous visitor can make the assistant call.
                      <p className="text-ax-text-secondary text-sm">
                        {t("widget_admin_overview_external_tools", {
                          servers: servers.join(", ")
                        })}
                      </p>
                    )}

                    <details>
                      <summary className="focus-visible:outline-ring cursor-pointer py-1 text-sm font-medium focus-visible:outline-2 focus-visible:outline-offset-2 pointer-coarse:min-h-11">
                        {t("widget_admin_review_access")}
                      </summary>
                      <p className="text-ax-text-secondary mb-2 text-sm">
                        {t("widget_admin_visitor_access_description")}
                      </p>
                      <WidgetAccessReview widget={item} />
                    </details>
                  </>
                )}
                <dl className="grid grid-cols-2 gap-x-4 gap-y-3 sm:grid-cols-5">
                  <div>
                    <dt className="text-ax-text-secondary text-xs">
                      {t("widget_admin_overview_questions_7d")}
                    </dt>
                    <dd className="text-lg font-semibold tabular-nums">
                      {number.format(item.questions_7d)}
                    </dd>
                  </div>
                  <div>
                    <dt className="text-ax-text-secondary text-xs">
                      {t("widget_admin_overview_questions_30d")}
                    </dt>
                    <dd className="text-lg font-semibold tabular-nums">
                      {number.format(item.questions_30d)}
                    </dd>
                  </div>
                  <div>
                    <dt className="text-ax-text-secondary text-xs">
                      {t("widget_admin_overview_tokens_30d")}
                    </dt>
                    <dd className="text-lg font-semibold tabular-nums">
                      {number.format(item.input_tokens_30d + item.output_tokens_30d)}
                    </dd>
                  </div>
                  <div>
                    <dt className="text-ax-text-secondary text-xs">
                      {t("widget_admin_overview_blocked_30d")}
                    </dt>
                    <dd
                      className={`text-lg font-semibold tabular-nums ${item.blocked_30d > 0 ? "text-ax-orange" : ""}`}
                    >
                      {number.format(item.blocked_30d)}
                    </dd>
                  </div>
                  <div>
                    <dt className="text-ax-text-secondary text-xs">
                      {t("widget_admin_overview_feedback_30d")}
                    </dt>
                    <dd className="text-lg font-semibold tabular-nums">
                      {t("widget_admin_overview_feedback_value", {
                        helpful: number.format(item.helpful_30d),
                        unhelpful: number.format(item.unhelpful_30d)
                      })}
                    </dd>
                  </div>
                </dl>

                <ProgressBar
                  label={t("widget_admin_overview_budget_today")}
                  value={percent}
                  max={100}
                  variant={!item.budget_allows_question || percent >= 90 ? "error" : "accent"}
                  hasValueLabel
                  formatValueLabel={() =>
                    item.status === "active"
                      ? t("widget_admin_budget_used", {
                          used: number.format(item.budget_used_today),
                          budget: number.format(item.daily_token_budget)
                        })
                      : t("widget_admin_overview_budget_inactive", {
                          budget: number.format(item.daily_token_budget)
                        })
                  }
                />
                {item.status === "active" && !item.budget_allows_question && (
                  <p className="text-ax-text text-sm font-medium">
                    {t("widget_admin_overview_budget_stopped")}
                  </p>
                )}
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <p className="text-ax-text-secondary text-xs">
                    {t("widget_admin_overview_last_activity")}:{" "}
                    {item.last_activity
                      ? day.format(new Date(item.last_activity))
                      : t("widget_admin_overview_never")}
                  </p>
                  {item.status !== "archived" && (
                    <div
                      role="group"
                      aria-label={t("widget_admin_overview_actions", { name: item.name })}
                      className="flex flex-wrap items-center justify-end gap-2"
                    >
                      {item.status === "paused" && (
                        <Button
                          size="sm"
                          label={t("widget_admin_lock_pause")}
                          icon={<LockKeyhole aria-hidden="true" className="size-4" />}
                          onClick={() => setToPause(item)}
                        />
                      )}
                      {item.status === "active" ? (
                        <Button
                          size="sm"
                          label={t("widget_admin_pause")}
                          icon={<Pause aria-hidden="true" className="size-4" />}
                          onClick={() => setToPause(item)}
                        />
                      ) : (
                        <>
                          <Button
                            size="sm"
                            label={
                              isWidgetPaused(item.status)
                                ? t("widget_admin_resume")
                                : t("widget_admin_activate")
                            }
                            icon={<Play aria-hidden="true" className="size-4" />}
                            isDisabled={reason !== ""}
                            aria-describedby={reason ? undefined : activationNoticeId}
                            tooltip={reason || undefined}
                            isLoading={busyId === item.id}
                            isInterruptible
                            onClick={() => setReview(item)}
                          />
                          {reason && (
                            <p className="text-ax-orange w-full text-xs">
                              {t("widget_admin_overview_blocked", { reasons: reason })}
                            </p>
                          )}
                        </>
                      )}
                    </div>
                  )}
                </div>
              </article>
            </li>
          );
        })}
      </ul>

      {review && (
        <WidgetActivation
          widget={review}
          close={() => setReview(null)}
          latest={async () => {
            // A tenant administrator may have no access to the editor's space.
            const current = await queryClient.query({
              ...widgetOverviewQueryOptions(browserApi),
              staleTime: 0
            });
            return current.items.find((item) => item.id === review.id) ?? null;
          }}
          reload={() => refresh(review)}
          confirm={async () => {
            if (!review.access_review) return;
            await widgetApi.activate(review.id, review.revision, review.access_review.fingerprint);
            await refresh(review);
          }}
        />
      )}
      <ConfirmDialogControlled
        open={toPause !== null}
        onOpenChange={(open) => {
          if (!open && !busyId) setToPause(null);
        }}
        title={
          lockingPause
            ? t("widget_admin_overview_lock_pause_title", { name: toPause.name })
            : t("widget_admin_overview_pause_title", { name: toPause?.name ?? "" })
        }
        description={
          lockingPause
            ? t("widget_admin_overview_lock_pause_description")
            : t("widget_admin_overview_pause_description")
        }
        confirmLabel={lockingPause ? t("widget_admin_lock_pause") : t("widget_admin_pause")}
        pending={busyId !== null}
        onConfirm={() => {
          if (toPause) void pause(toPause);
        }}
      />
    </div>
  );
}
