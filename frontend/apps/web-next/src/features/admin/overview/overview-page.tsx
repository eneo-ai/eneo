import { modelEntries } from "../models/provider-sections";

import { Card } from "@astryxdesign/core/Card";
import { Heading } from "@astryxdesign/core/Heading";
import { Link } from "@astryxdesign/core/Link";
import { List, ListItem } from "@astryxdesign/core/List";
import { useQueries, useQuery, type UseQueryResult } from "@tanstack/react-query";
import {
  Activity,
  ChevronRight,
  Cpu,
  Globe,
  MessagesSquare,
  Users,
  type LucideIcon
} from "lucide-react";
import { useFormatter, useLocale, useTranslations } from "use-intl";
import { useId, useMemo, useRef, useState, type ReactNode } from "react";
import { EmptyState } from "@/components/composites/empty-state";
import { LoadingState } from "@/components/composites/loading-state";
import { PageHeader } from "@/components/composites/page-header";
import { blockingError, ListError, RefreshError } from "@/components/composites/query-state";
import { StatusLabel, type StatusTone } from "@/components/composites/status-label";
import { useAppContext } from "@/components/providers/app-context";
import { browserApi } from "@/lib/api/browser";
import { useFocusAcrossLayouts } from "@/lib/hooks/use-focus-across-layouts";
import { useMediaQuery } from "@astryxdesign/core/hooks";
import { PHONE_QUERY } from "@/lib/hooks/use-media-match";
import { cn } from "@/lib/utils";
import type { CrawlerSchedulerHealth } from "@/features/admin/crawler/crawler";
import { periodTotals } from "@/features/admin/insights/insights";
import { adminModelsQueryOptions } from "@/features/admin/models/models";
import { UsageBar, type UsageSegment } from "@/features/admin/usage/usage-parts";
import type { InsightRange } from "@/features/insights/insights-range";
import { useStatisticsToday } from "@/features/insights/statistics-day";
import type { IsoDate } from "@/lib/calendar-date";
import { AttentionSection, useAdminAttention, useModelsAttention } from "./attention";
import { MiniBars } from "./mini-bars";
import {
  overviewActiveUsersQueryOptions,
  overviewCrawlerQueryOptions,
  overviewQuestionsQueryOptions,
  overviewQuestionsRange,
  overviewUsageQueryOptions,
  overviewUsersQueryOptions,
  overviewWeeks,
  questionsPerDay
} from "./overview";

type CardQuery = Pick<
  UseQueryResult<unknown, Error>,
  "data" | "isPending" | "isError" | "isFetching" | "errorUpdatedAt" | "dataUpdatedAt" | "error"
> & {
  /** One query's refetch, or several at once for a card that reads more than one. */
  refetch: () => unknown;
};

function useNumberFormat() {
  const locale = useLocale();
  return useMemo(() => new Intl.NumberFormat(locale), [locale]);
}

function CardEmpty({ title }: { title: string }) {
  return <EmptyState title={title} headingLevel={3} isCompact framed={false} />;
}

/**
 * One landing card: a titled region with its page's link, that always ends
 * in content, an empty state or an error with retry (never a stuck skeleton).
 */
function OverviewCard({
  title,
  href,
  linkLabel,
  query,
  children
}: {
  title: string;
  href: string;
  linkLabel: string;
  query: CardQuery;
  children: ReactNode;
}) {
  const headingId = useId();
  const failed = blockingError(query);
  return (
    <section aria-labelledby={headingId} className="flex min-w-0">
      <Card className="flex min-w-0 flex-1 flex-col gap-4">
        <Heading level={2} id={headingId} className="text-base">
          {title}
        </Heading>
        <div className="flex flex-1 flex-col gap-3">
          {failed ? (
            <ListError
              error={query.error}
              isRetrying={query.isFetching}
              onRetry={() => void query.refetch()}
            />
          ) : query.isPending ? (
            <LoadingState rows={2} />
          ) : (
            <>
              <RefreshError queries={[query]} />
              {children}
            </>
          )}
        </div>
        <Link
          href={href}
          className="inline-flex min-h-6 items-center self-start text-sm pointer-coarse:min-h-11"
        >
          {linkLabel}
        </Link>
      </Card>
    </section>
  );
}

/** A figure, not a paragraph: a large bold <p> reads as a fake heading to axe (p-as-heading). */
function BigNumber({ value }: { value: string }) {
  return <div className="text-3xl font-semibold tabular-nums">{value}</div>;
}

/** A calendar date for a label: local noon, clear of any change of UTC offset. */
const dateOf = (date: IsoDate) => new Date(`${date}T12:00:00`);

/**
 * The people who used Eneo in each of the last four weeks, as bars. Not the
 * card's own figure (accounts that are active): this counts who had a
 * conversation. Needs the insights permission; where it cannot be read it is
 * left out, and the card stands without it.
 */
function WeeklyActiveUsers() {
  const t = useTranslations();
  const format = useFormatter();
  const numbers = useNumberFormat();
  const today = useStatisticsToday();
  const [weeks] = useState(() => overviewWeeks(today));
  const results = useQueries({
    queries: weeks.map((week) => overviewActiveUsersQueryOptions(browserApi, week))
  });
  if (results.some((result) => result.isError)) return null;
  const day = (date: IsoDate) => format.dateTime(dateOf(date), { day: "numeric", month: "short" });
  const bars = weeks.map((week: InsightRange, index) => ({
    key: week.start,
    label: day(week.start),
    name: t("admin_overview_period", { from: day(week.start), to: day(week.end) }),
    value: results[index]?.data?.active_user_count
  }));
  return (
    <div className="flex flex-col gap-2">
      <p className="text-ax-text-secondary text-sm">{t("admin_overview_users_weekly")}</p>
      {bars.every((bar) => bar.value !== undefined) ? (
        <MiniBars
          label={t("admin_overview_users_weekly")}
          bars={bars.map((bar) => ({ ...bar, value: bar.value ?? 0 }))}
          formatValue={(value) => numbers.format(value)}
        />
      ) : (
        // As tall as the bars, so the card does not grow when they arrive.
        <div className="h-28">
          <LoadingState rows={2} />
        </div>
      )}
    </div>
  );
}

function UsersCard() {
  const t = useTranslations();
  const format = useNumberFormat();
  const { can } = useAppContext();
  const query = useQuery(overviewUsersQueryOptions(browserApi));
  const metadata = query.data?.metadata;
  // The query asks for active users, so total_count is their number; the
  // per-state counts (when the backend sends them) add the inactive ones.
  const active = metadata?.counts?.active ?? metadata?.total_count ?? 0;
  const inactive = metadata?.counts?.inactive;

  return (
    <OverviewCard
      title={t("active_users")}
      href="/admin/users"
      linkLabel={t("admin_overview_users_link")}
      query={query}
    >
      <BigNumber value={format.format(active)} />
      {inactive != null ? (
        <p className="text-ax-text-secondary text-sm">
          {t("admin_overview_users_inactive", { count: inactive })}
        </p>
      ) : null}
      {can("insights") ? <WeeklyActiveUsers /> : null}
    </OverviewCard>
  );
}

/**
 * How much Eneo is used, in a figure easier to read than tokens: the
 * questions to assistants and group chats over the last seven days, one bar a
 * day. Flow and app runs are not questions and are not counted here.
 */
function QuestionsCard() {
  const t = useTranslations();
  const format = useFormatter();
  const numbers = useNumberFormat();
  const { settings } = useAppContext();
  const today = useStatisticsToday();
  const [range] = useState(() => overviewQuestionsRange(today));
  const query = useQuery(overviewQuestionsQueryOptions(browserApi, range));
  const days = query.data ? questionsPerDay(query.data, range, settings.default_timezone) : [];
  const total = query.data ? periodTotals(query.data).questions : 0;

  return (
    <OverviewCard
      title={t("admin_overview_questions_title")}
      href="/admin/insights"
      linkLabel={t("admin_overview_questions_link")}
      query={query}
    >
      {query.data && total === 0 ? (
        <CardEmpty title={t("admin_overview_questions_empty")} />
      ) : query.data ? (
        <>
          <BigNumber value={numbers.format(total)} />
          <MiniBars
            label={t("admin_overview_questions_per_day")}
            bars={days.map(({ date, count }) => ({
              key: date,
              label: format.dateTime(dateOf(date), { weekday: "short" }),
              name: format.dateTime(dateOf(date), {
                weekday: "long",
                day: "numeric",
                month: "long"
              }),
              value: count
            }))}
            formatValue={(value) => numbers.format(value)}
          />
        </>
      ) : null}
    </OverviewCard>
  );
}

/** The models named in the usage bar before the rest are summed as "Övriga". */
const USAGE_MODELS_SHOWN = 4;
/** The categorical hues in order, so neighbouring segments never share one. */
const SEGMENT_CLASSES = ["bg-ax-blue", "bg-ax-teal", "bg-ax-purple", "bg-ax-orange"];

function UsageCard() {
  const t = useTranslations();
  const format = useNumberFormat();
  const compact = useFormatter();
  const query = useQuery(overviewUsageQueryOptions(browserApi, useStatisticsToday()));
  const usage = query.data;
  const tokens = (value: number) => compact.number(value, { notation: "compact" });
  const byUse = [...(usage?.models ?? [])]
    .filter((model) => model.total_token_usage > 0)
    .sort((a, b) => b.total_token_usage - a.total_token_usage);
  const segments = byUse.slice(0, USAGE_MODELS_SHOWN).map((model, index): UsageSegment => ({
    key: model.model_id,
    name: model.model_nickname || model.model_name,
    detail: tokens(model.total_token_usage),
    value: model.total_token_usage,
    className: SEGMENT_CLASSES[index % SEGMENT_CLASSES.length]!
  }));
  const rest = byUse
    .slice(USAGE_MODELS_SHOWN)
    .reduce((sum, model) => sum + model.total_token_usage, 0);
  if (rest > 0) {
    segments.push({
      key: "other",
      name: t("admin_overview_usage_other"),
      detail: tokens(rest),
      value: rest,
      className: "bg-ax-pink"
    });
  }

  return (
    <OverviewCard
      title={t("admin_overview_usage_title")}
      href="/admin/usage"
      linkLabel={t("admin_overview_usage_link")}
      query={query}
    >
      {usage && usage.total_token_usage === 0 ? (
        <CardEmpty title={t("admin_overview_usage_empty")} />
      ) : usage ? (
        <>
          <BigNumber value={format.format(usage.total_token_usage)} />
          <dl className="grid grid-cols-[auto_1fr] gap-x-3 gap-y-1 text-sm">
            <dt className="text-ax-text-secondary">{t("input")}</dt>
            <dd className="tabular-nums">{format.format(usage.total_input_token_usage)}</dd>
            <dt className="text-ax-text-secondary">{t("output")}</dt>
            <dd className="tabular-nums">{format.format(usage.total_output_token_usage)}</dd>
          </dl>
          {segments.length > 0 ? (
            <UsageBar segments={segments} total={usage.total_token_usage} />
          ) : null}
        </>
      ) : null}
    </OverviewCard>
  );
}

const SCHEDULER_TONE: Record<CrawlerSchedulerHealth["status"], StatusTone> = {
  ok: "success",
  degraded: "warning",
  stale: "error",
  unknown: "neutral"
};

function CrawlerCard() {
  const t = useTranslations();
  const format = useNumberFormat();
  const query = useQuery(overviewCrawlerQueryOptions(browserApi));
  const overview = query.data;
  const summary = overview?.summary;
  const isIdle = summary ? summary.ongoing + summary.queued + summary.issues === 0 : false;

  // Issues are the one count that asks for attention: the warning colour.
  const segments: UsageSegment[] = summary
    ? [
        { key: "admin_crawler_ongoing", value: summary.ongoing, className: "bg-ax-blue" },
        { key: "admin_crawler_queued", value: summary.queued, className: "bg-ax-teal" },
        { key: "admin_crawler_issues", value: summary.issues, className: "bg-ax-warning" }
      ].map((count) => ({ ...count, name: t(count.key), detail: format.format(count.value) }))
    : [];

  return (
    <OverviewCard
      title={t("admin_crawler_title")}
      href="/admin/crawler"
      linkLabel={t("admin_overview_crawler_link")}
      query={query}
    >
      {overview ? (
        <>
          <p className="flex flex-wrap items-center gap-x-3 gap-y-1 text-sm">
            <span>{t("admin_crawler_scheduler")}</span>
            <StatusLabel
              status={SCHEDULER_TONE[overview.scheduler.status]}
              label={t(`admin_crawler_scheduler_${overview.scheduler.status}`)}
            />
          </p>
          {isIdle ? (
            <CardEmpty title={t("admin_overview_crawler_empty")} />
          ) : (
            <UsageBar
              segments={segments}
              total={summary ? summary.ongoing + summary.queued + summary.issues : 0}
            />
          )}
        </>
      ) : null}
    </OverviewCard>
  );
}

/**
 * The models an admin has to act on before assistants that use them are
 * affected: those about to be retired, and deprecated ones still in use (the
 * models page's own attention, so the two never disagree).
 */
function ModelsCard() {
  const t = useTranslations();
  const format = useNumberFormat();
  const { attention, queries, isReady } = useModelsAttention();
  // One state for the three queries the figures are read from: a failure that
  // leaves nothing to show first, else a refresh that failed with the figures up.
  const failed =
    queries.find((query) => blockingError(query)) ?? queries.find((query) => query.isError);
  const query: CardQuery = {
    data: isReady ? attention : undefined,
    isPending: !isReady,
    isError: failed !== undefined,
    isFetching: queries.some((entry) => entry.isFetching),
    errorUpdatedAt: failed?.errorUpdatedAt ?? 0,
    dataUpdatedAt: failed?.dataUpdatedAt ?? 0,
    error: failed?.error ?? null,
    refetch: () => Promise.all(queries.map((entry) => entry.refetch()))
  };
  const counts = [
    { key: "admin_overview_models_retiring", value: attention.retiring.length },
    { key: "admin_overview_models_deprecated", value: attention.deprecated.length }
  ];

  return (
    <OverviewCard
      title={t("admin_overview_models_title")}
      href="/admin/models"
      linkLabel={t("admin_overview_models_link")}
      query={query}
    >
      {counts.every((count) => count.value === 0) ? (
        <CardEmpty title={t("admin_overview_models_empty")} />
      ) : (
        <dl className="grid grid-cols-2 gap-3">
          {counts.map((count) => (
            <div key={count.key} className="flex min-w-0 flex-col justify-between gap-0.5">
              <dt className="text-ax-text-secondary text-sm">{t(count.key)}</dt>
              <dd
                className={cn(
                  "text-3xl font-semibold tabular-nums",
                  count.value > 0 && "text-ax-warning"
                )}
              >
                {format.format(count.value)}
              </dd>
            </div>
          ))}
        </dl>
      )}
    </OverviewCard>
  );
}

/** One area on a phone: its name, how it stands now, and its page. */
function AreaRow({
  href,
  icon: Icon,
  label,
  query,
  state
}: {
  href: string;
  icon: LucideIcon;
  label: string;
  query: CardQuery;
  /** How the area stands, once its data is in. */
  state: ReactNode;
}) {
  const t = useTranslations();
  const description = blockingError(query)
    ? t("query_error_title")
    : query.isPending
      ? t("loading")
      : state;
  return (
    <ListItem
      href={href}
      className="min-h-14"
      label={
        <span className="block break-words">
          {label}
          <span className="sr-only">, </span>
        </span>
      }
      description={
        <span className="flex flex-wrap items-center gap-x-1 break-words">{description}</span>
      }
      startContent={<Icon aria-hidden="true" className="text-ax-text-secondary size-5" />}
      endContent={<ChevronRight aria-hidden="true" className="text-ax-text-secondary size-4" />}
    />
  );
}

/**
 * "Läget just nu" on a phone (decision 30): each area as a row with its live
 * state, in place of the cards. An area whose problem leads the page says so
 * here too, so the row never contradicts it.
 */
function AreaRows({ className }: { className?: string }) {
  const t = useTranslations();
  const id = useId();
  const format = useNumberFormat();
  const { can } = useAppContext();
  const users = useQuery(overviewUsersQueryOptions(browserApi));
  const models = useQuery(adminModelsQueryOptions(browserApi));
  const today = useStatisticsToday();
  const usage = useQuery(overviewUsageQueryOptions(browserApi, today));
  const crawler = useQuery(overviewCrawlerQueryOptions(browserApi));
  const [questionsRange] = useState(() => overviewQuestionsRange(today));
  const questions = useQuery({
    ...overviewQuestionsQueryOptions(browserApi, questionsRange),
    enabled: can("insights")
  });
  // What leads the page is said here too, so a row never reads as fine.
  const attention = useAdminAttention();
  const modelsAttention = attention.filter((row) => row.href.startsWith("/admin/models"));
  const scheduler = attention.find((row) => row.key === "crawler-scheduler");

  const metadata = users.data?.metadata;
  const active = metadata?.counts?.active ?? metadata?.total_count ?? 0;
  const inactive = metadata?.counts?.inactive;
  // The models the Modeller page lists: those of a provider (built-in global
  // models without one are not managed there).
  const providerModels = models.data
    ? modelEntries(models.data)
        .map(({ model }) => model)
        .filter((model) => model.provider_id != null)
    : [];
  const summary = crawler.data?.summary;

  return (
    <section aria-labelledby={id} className={cn("flex flex-col gap-2", className)}>
      <Heading level={2} id={id} className="text-lg">
        {t("admin_areas_title")}
      </Heading>
      <List hasDividers edge="outset">
        <AreaRow
          href="/admin/users"
          icon={Users}
          label={t("users")}
          query={users}
          state={
            metadata
              ? inactive != null
                ? t("admin_area_users", { active, inactive })
                : t("admin_area_users_active", { active })
              : null
          }
        />
        {can("insights") ? (
          <AreaRow
            href="/admin/insights"
            icon={MessagesSquare}
            label={t("questions")}
            query={questions}
            state={
              questions.data
                ? t("admin_area_questions", { count: periodTotals(questions.data).questions })
                : null
            }
          />
        ) : null}
        <AreaRow
          href="/admin/models"
          icon={Cpu}
          label={t("models")}
          query={models}
          state={
            models.data ? (
              <>
                {modelsAttention.length > 0 ? (
                  <>
                    <StatusLabel
                      status={
                        modelsAttention.some((row) => row.tone === "error") ? "error" : "warning"
                      }
                      label={t("admin_attention_title")}
                      className="text-[length:inherit]"
                    />
                    {" · "}
                  </>
                ) : null}
                {t("admin_area_models", {
                  active: providerModels.filter((model) => model.is_org_enabled).length,
                  total: providerModels.length
                })}
              </>
            ) : null
          }
        />
        <AreaRow
          href="/admin/usage"
          icon={Activity}
          label={t("usage")}
          query={usage}
          state={
            usage.data
              ? usage.data.total_token_usage === 0
                ? t("admin_overview_usage_empty")
                : t("admin_area_usage", {
                    tokens: format.format(usage.data.total_token_usage),
                    count: usage.data.models.length
                  })
              : null
          }
        />
        <AreaRow
          href="/admin/crawler"
          icon={Globe}
          label={t("admin_crawler_title")}
          query={crawler}
          state={
            summary ? (
              <>
                {scheduler ? (
                  <>
                    <StatusLabel
                      status={scheduler.tone}
                      label={scheduler.description}
                      className="text-[length:inherit]"
                    />
                    {" · "}
                  </>
                ) : null}
                {[
                  summary.issues > 0
                    ? t("admin_attention_crawler_issues", { count: summary.issues })
                    : null,
                  t("admin_area_crawler", {
                    ongoing: format.format(summary.ongoing),
                    queued: format.format(summary.queued)
                  })
                ]
                  .filter(Boolean)
                  .join(" · ")}
              </>
            ) : null
          }
        />
      </List>
    </section>
  );
}

/**
 * The admin landing: what needs an admin first, when anything does
 * (decision 30), then what is going on in the organisation, one card per
 * area with a link to its page, or on a phone one row per area. The cards
 * hold figures and things to act on, not settings or logs: those have their
 * pages in the menu. The questions need the insights permission. Both layouts
 * render until the width is known; CSS shows one.
 */
export function AdminOverviewPage() {
  const t = useTranslations();
  const { can } = useAppContext();
  const phone = useMediaQuery(PHONE_QUERY);
  const layouts = useRef<HTMLDivElement>(null);
  useFocusAcrossLayouts(layouts, phone);

  return (
    <div className="flex w-full flex-col gap-6">
      <PageHeader
        title={t("overview")}
        // The cards' summary; a phone's rows say it themselves ("Läget just nu").
        description={<span className="max-md:hidden">{t("admin_overview_description")}</span>}
      />
      <AttentionSection />
      <div ref={layouts} className="contents">
        {phone !== false ? <AreaRows className="md:hidden" /> : null}
        {phone !== true ? (
          <div className="grid gap-4 max-md:hidden md:grid-cols-2">
            <UsersCard />
            {can("insights") ? <QuestionsCard /> : null}
            <UsageCard />
            <ModelsCard />
            <CrawlerCard />
          </div>
        ) : null}
      </div>
    </div>
  );
}
