import { Pagination } from "@astryxdesign/core/Pagination";
import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { Download } from "lucide-react";
import { pushUrl, replaceUrl, usePathname, useSearchParams } from "@/lib/navigation";
import { useTranslations } from "use-intl";
import { useEffect, useMemo, useRef, useState } from "react";
import { EmptyState } from "@/components/composites/empty-state";
import { LoadingState } from "@/components/composites/loading-state";
import { PageHeader } from "@/components/composites/page-header";
import { blockingError, QueryStateBoundary } from "@/components/composites/query-state";
import { Button } from "@/components/ui/button";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { browserApi } from "@/lib/api/browser";
import { EneoApiError } from "@/lib/api/errors";
import { useFocusRescue } from "@/lib/focus-rescue";
import { useLastAnswer } from "@/lib/hooks/use-last-answer";
import { useSearchDraft } from "@/lib/hooks/use-search-draft";
import { showListTop } from "@/lib/show-list-top";
import { cn } from "@/lib/utils";
import { auditLogsQueryOptions, type AuditFilters } from "./audit";
import { AuditConfig } from "./audit-config";
import { AuditFilterBar } from "./audit-filters";
import { AuditTable } from "./audit-table";
import { auditFiltersSearchParams, parseAuditFilters, parseAuditTab } from "./audit-url-filters";
import { ExportDialog } from "./export-dialog";
import { JustificationForm } from "./justification-form";
import { RetentionPolicySection } from "./retention-policy-section";

function LogsTab() {
  const t = useTranslations();
  const searchParams = useSearchParams();
  const pathname = usePathname();
  const filters = useMemo(() => parseAuditFilters(searchParams), [searchParams]);
  const search = useSearchDraft(filters.search);
  const [showExport, setShowExport] = useState(false);
  const listRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (search.settled !== filters.search) {
      const query = auditFiltersSearchParams({
        ...filters,
        search: search.settled,
        page: 1
      }).toString();
      replaceUrl(query ? `${pathname}?${query}` : pathname);
    }
  }, [filters, search.settled, pathname]);

  const logsQuery = useQuery({
    ...auditLogsQueryOptions(browserApi, filters),
    placeholderData: keepPreviousData
  });
  const { data, error, isPlaceholderData } = logsQuery;
  const failed = blockingError(logsQuery);

  // 401 = no active access session; show the justification gate instead. When
  // the session ends while the log is open, focus follows to the gate.
  const isGated = error instanceof EneoApiError && error.status === 401;
  const gateRef = useRef<HTMLHeadingElement>(null);
  const wasOpen = useRef(false);
  const rescueFocus = useFocusRescue();
  useEffect(() => {
    if (!isGated) wasOpen.current ||= data !== undefined;
    else if (wasOpen.current) rescueFocus(() => gateRef.current);
  }, [isGated, data, rescueFocus]);

  function patchFilters(next: Partial<AuditFilters>) {
    const query = auditFiltersSearchParams({
      ...filters,
      ...next,
      page: next.page ?? 1
    }).toString();
    replaceUrl(query ? `${pathname}?${query}` : pathname);
  }

  const counted = useLastAnswer({ ...filters, page: undefined }, logsQuery);
  const lastPage = Math.max(1, counted?.total_pages ?? 1);
  const shownPage = data && !failed ? data.page : filters.page;
  // A page past the end (its entries were removed, or an old link): show the last page.
  useEffect(() => {
    if (!data || isPlaceholderData || filters.page <= lastPage) return;
    const query = auditFiltersSearchParams({ ...filters, page: lastPage }).toString();
    replaceUrl(query ? `${pathname}?${query}` : pathname);
  }, [data, isPlaceholderData, filters, lastPage, pathname]);

  return (
    <>
      {isGated ? (
        <JustificationForm headingRef={gateRef} />
      ) : (
        <div className="flex flex-col gap-6">
          <div className="flex justify-end">
            <Button variant="outline" onClick={() => setShowExport(true)}>
              <Download className="size-4" /> {t("audit_export_csv")}
            </Button>
          </div>

          <AuditFilterBar
            filters={{ ...filters, search: search.draft }}
            onChange={({ search: nextSearch, ...rest }) => {
              if (nextSearch !== undefined) search.setDraft(nextSearch);
              if (nextSearch === "") patchFilters({ ...rest, search: "" });
              else if (Object.keys(rest).length > 0) patchFilters(rest);
            }}
          />

          <div
            ref={listRef}
            tabIndex={-1}
            aria-busy={isPlaceholderData || undefined}
            className={cn(isPlaceholderData && !failed && "opacity-60 transition-opacity")}
          >
            <QueryStateBoundary query={logsQuery} rows={5}>
              {(page) =>
                page.page > Math.max(1, page.total_pages) ? (
                  <LoadingState rows={5} />
                ) : page.logs.length === 0 ? (
                  <EmptyState title={t("audit_no_logs_found")} />
                ) : (
                  <AuditTable logs={page.logs} />
                )
              }
            </QueryStateBoundary>
          </div>

          {counted && lastPage > 1 && (
            <div className="flex items-center justify-between">
              {/* The page in view: while the next one loads, still the one before it. */}
              <span className="text-muted-foreground text-sm">
                {t("page")} {Math.min(shownPage, lastPage)} / {lastPage} · {counted.total_count}
              </span>
              <Pagination
                variant="none"
                page={Math.min(filters.page, lastPage)}
                totalPages={lastPage}
                onChange={(page) => {
                  showListTop(listRef.current);
                  patchFilters({ page });
                  // Should the pager leave (one page is left), focus moves to the list.
                  rescueFocus(listRef.current);
                }}
              />
            </div>
          )}

          <RetentionPolicySection />
        </div>
      )}
      {/* Outside the gate, so an export that runs is still there after a new reason. */}
      <ExportDialog
        open={showExport && !isGated}
        onOpenChange={setShowExport}
        filters={logsQuery.isError ? null : filters}
        isListLoading={
          logsQuery.isPending || isPlaceholderData || search.draft.trim() !== filters.search
        }
      />
    </>
  );
}

export function AuditPage() {
  const t = useTranslations();
  const searchParams = useSearchParams();
  const pathname = usePathname();
  const tab = parseAuditTab(searchParams.get("tab"));
  return (
    <div className="flex w-full flex-col gap-6">
      <PageHeader title={t("audit_logs")} />
      <Tabs
        value={tab}
        onValueChange={(value) => {
          const next = parseAuditTab(value);
          if (next === tab) return;
          const params = new URLSearchParams(searchParams.toString());
          if (next === "config") params.set("tab", "config");
          else params.delete("tab");
          const query = params.toString();
          pushUrl(query ? `${pathname}?${query}` : pathname);
        }}
      >
        <TabsList>
          <TabsTrigger value="logs">{t("audit_logs")}</TabsTrigger>
          <TabsTrigger value="config">{t("audit_categories")}</TabsTrigger>
        </TabsList>
        <TabsContent value="logs" className="pt-4">
          <LogsTab />
        </TabsContent>
        <TabsContent value="config" className="pt-4">
          <AuditConfig />
        </TabsContent>
      </Tabs>
    </div>
  );
}
