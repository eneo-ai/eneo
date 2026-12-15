import { Button } from "@astryxdesign/core/Button";
import {
  DropdownMenu,
  DropdownMenuDivider,
  DropdownMenuItem
} from "@astryxdesign/core/DropdownMenu";
import { Heading } from "@astryxdesign/core/Heading";
import {
  TableBody,
  TableHeader,
  TableHeaderCell,
  TableRow,
  useTableSortable,
  useTableSortableState,
  type HeaderCellRenderProps
} from "@astryxdesign/core/Table";
import { useCollator } from "@astryxdesign/core/i18n";
import { Table } from "@/components/astryx/table";
import { Text } from "@astryxdesign/core/Text";
import { useQueryClient } from "@tanstack/react-query";
import { MoreHorizontal, Pencil, Plus, Trash2 } from "lucide-react";
import { useTranslations } from "use-intl";
import { useEffect, useId, useMemo, useRef, useState } from "react";
import { useFocusRescue } from "@/lib/focus-rescue";
import { useMediaQuery } from "@astryxdesign/core/hooks";
import { PHONE_QUERY } from "@/lib/hooks/use-media-match";
import { ProviderLogo } from "@/components/ai-elements/provider-logo";
import { ConfirmDialogControlled } from "@/components/composites/confirm-dialog";
import { CARD_HEADING_FILL, CARD_HEADING_TINT } from "@/components/composites/settings-rows";
import { StatusLabel } from "@/components/composites/status-label";
import type { SecurityClassification } from "@/features/admin/security-classifications/security-classifications";
import { useRemovalMutation } from "@/features/spaces/removal";
import { browserApi } from "@/lib/api/browser";
import { modelDisplayName } from "@/lib/models/model-display-name";
import { toast } from "@/lib/toast";
import { cn } from "@/lib/utils";
import { DeleteBlockedDialog } from "./delete-blocked-dialog";
import { deleteProvider, PROVIDERS_KEY, type RealtimeEligibility } from "./model-providers";
import { ModelDialogs, type ModelSelection } from "./model-dialogs";
import { COMPACT_HIDDEN, ModelRow } from "./model-row";
import { invalidateSpaceLiveText, MODELS_KEY } from "./models";
import { ProviderConnectionStatus } from "./provider-connection-status";
import { ProviderEditDialog } from "./provider-management";
import { useProviderNotices } from "./provider-notices";
import type { KindedModel, ProviderSection } from "./provider-sections";

/** The id of a provider's card, where the models page banner moves focus. */
export function providerCardId(providerId: string): string {
  return `provider-${providerId}`;
}

function ModelTable({
  models,
  labelledBy,
  showKind,
  classifications,
  securityEnabled,
  realtimeEligibility,
  onModelAction
}: {
  models: KindedModel[];
  labelledBy: string;
  showKind: boolean;
  classifications: SecurityClassification[];
  securityEnabled: boolean;
  realtimeEligibility: RealtimeEligibility;
  onModelAction: (selection: ModelSelection) => void;
}) {
  const t = useTranslations();
  const collator = useCollator();
  type SortKey = "name" | "enabled" | "classification";
  const comparators = useMemo(
    () => ({
      name: (a: KindedModel, b: KindedModel) =>
        collator.compare(modelDisplayName(a.model), modelDisplayName(b.model)),
      enabled: (a: KindedModel, b: KindedModel) =>
        Number(Boolean(a.model.is_org_enabled)) - Number(Boolean(b.model.is_org_enabled)),
      classification: (a: KindedModel, b: KindedModel) =>
        (a.model.security_classification?.security_level ?? -1) -
        (b.model.security_classification?.security_level ?? -1)
    }),
    [collator]
  );
  const { sortedData, sortConfig } = useTableSortableState<KindedModel, SortKey>({
    data: models,
    comparators
  });
  const sort = useTableSortable<KindedModel, SortKey>(sortConfig);

  // Children mode preserves row-owned mutations; Astryx owns the header's sort controls.
  function sortableHeader(key: SortKey, label: string, className?: string) {
    const initial: HeaderCellRenderProps = {
      htmlProps: { scope: "col", className },
      xstyle: [],
      content: label
    };
    const props =
      sort.transformHeaderCell?.(initial, { key, header: label, sortable: true }, 0, []) ?? initial;
    return (
      <TableHeaderCell
        {...props.htmlProps}
        scope="col"
        contextMenuActions={props.contextMenuActions}
      >
        {props.content}
      </TableHeaderCell>
    );
  }

  // Fixed layout: every column but "Modell" has a set width, so the model
  // column takes what is left and long ids truncate instead of widening the
  // table. Below the min width the table scrolls inside its own region.
  // Each set width is also a min width (AGENTS.md → Tables). Without the
  // security column the table fits an iPad held sideways; narrower, the type
  // and capabilities fold under the name (COMPACT_HIDDEN) and it fits an iPad
  // held upright beside the icon rail.
  return (
    <Table
      aria-labelledby={labelledBy}
      hasHover
      className={cn(
        "table-fixed",
        securityEnabled
          ? "min-w-154 @min-[54rem]/models:min-w-212"
          : "min-w-120 @min-[54rem]/models:min-w-180"
      )}
    >
      <TableHeader>
        <TableRow className="bg-ax-sunken [&>th]:text-xs">
          {sortableHeader("enabled", t("active"), "w-18 min-w-18")}
          {sortableHeader("name", t("model"))}
          {showKind && (
            <TableHeaderCell scope="col" className={cn("w-30 min-w-30", COMPACT_HIDDEN)}>
              {t("type")}
            </TableHeaderCell>
          )}
          <TableHeaderCell scope="col" className={cn("w-44 min-w-44", COMPACT_HIDDEN)}>
            {t("admin_models_column_capabilities")}
          </TableHeaderCell>
          <TableHeaderCell scope="col" className="w-38 min-w-38 text-end">
            {t("admin_models_column_price")}
          </TableHeaderCell>
          {securityEnabled &&
            sortableHeader("classification", t("admin_models_column_security"), "w-34 min-w-34")}
          <TableHeaderCell scope="col" className="bg-ax-sunken sticky end-0 w-14 min-w-14">
            <span className="sr-only">{t("actions")}</span>
          </TableHeaderCell>
        </TableRow>
      </TableHeader>
      <TableBody>
        {sortedData.map(({ model, kind }) => (
          <ModelRow
            key={model.id}
            model={model}
            kind={kind}
            classifications={classifications}
            securityEnabled={securityEnabled}
            showKind={showKind}
            realtimeEligibility={realtimeEligibility}
            onAction={(action) => onModelAction({ model, kind, action })}
          />
        ))}
      </TableBody>
    </Table>
  );
}

/**
 * One provider: logo, name, model count and masked key, a setup problem (key
 * missing, inactive), "Lägg till modell" and the provider menu (edit,
 * delete); then the connection line (latest check, key expiry, "Testa
 * anslutning") and its models as a table, or a line saying it has none yet.
 */
export function ProviderCard({
  section,
  models,
  showKind,
  classifications,
  securityEnabled,
  onAddModel
}: {
  section: ProviderSection;
  /** The provider's models that pass the page filters. */
  models: KindedModel[];
  showKind: boolean;
  classifications: SecurityClassification[];
  securityEnabled: boolean;
  onAddModel: (providerId: string) => void;
}) {
  const t = useTranslations();
  const queryClient = useQueryClient();
  const notices = useProviderNotices();
  const headingId = useId();
  const cardRef = useRef<HTMLElement>(null);
  const rescueFocus = useFocusRescue();
  const phone = useMediaQuery(PHONE_QUERY);
  const [modelSelection, setModelSelection] = useState<ModelSelection | null>(null);
  const [showEdit, setShowEdit] = useState(false);
  const [showDelete, setShowDelete] = useState(false);
  // All of them, not only those the filters show: any one blocks a delete.
  const dependencyCount = section.models.length;
  const visibleModelCount = models.length;
  // Also those the filters hide: a save that stops live text affects them all.
  const markedLiveTextModels = section.models
    .filter(({ model }) => "supports_realtime" in model && model.supports_realtime === true)
    .map(({ model }) => modelDisplayName(model));

  // Details show the model as the lists hold it now, so a refresh changes
  // what they say, and a model that is gone closes them. The edit form keeps
  // the model it opened with: it holds unsaved values.
  const detailModel =
    modelSelection?.action === "detail"
      ? section.models.find(
          ({ model, kind }) => kind === modelSelection.kind && model.id === modelSelection.model.id
        )
      : undefined;
  const shownSelection: ModelSelection | null =
    modelSelection?.action === "detail"
      ? detailModel
        ? { ...detailModel, action: "detail" }
        : null
      : modelSelection;
  // The gone model's row went too: focus moves to the card, as a close would.
  const detailGone = modelSelection?.action === "detail" && detailModel === undefined;
  useEffect(() => {
    if (detailGone) rescueFocus(() => cardRef.current);
  }, [detailGone, rescueFocus]);

  // The card, its menu and the dialog go with the provider: focus moves to
  // the page's RemovalFocusScope (the tab panel) once the lists refetched.
  const remove = useRemovalMutation({
    mutationFn: () => deleteProvider(browserApi, section.providerId),
    refresh: () =>
      Promise.all([
        queryClient.invalidateQueries({ queryKey: PROVIDERS_KEY }),
        queryClient.invalidateQueries({ queryKey: MODELS_KEY })
      ]),
    onRemoved: () => {
      // The spaces' copies are not on this page: focus does not wait for them.
      void invalidateSpaceLiveText(queryClient);
      setShowDelete(false);
      toast.success(t("admin_models_provider_deleted", { name: section.name }));
    }
  });

  const summary = [
    t("provider_model_count", { count: visibleModelCount }),
    section.maskedKey ? t("admin_models_provider_key", { key: section.maskedKey }) : null
  ]
    .filter(Boolean)
    .join(" · ");
  // A configured provider has no setup label: its connection line says more.
  const setup = notices.setup(section.status);

  return (
    <section
      ref={cardRef}
      id={providerCardId(section.providerId)}
      aria-labelledby={headingId}
      // Focusable from script only: the banner's link to this provider moves
      // focus here, so the next Tab continues inside the card.
      tabIndex={-1}
      // `relative` makes the card the containing block of the table's
      // visually hidden (absolutely positioned) texts. Without one they
      // escape the clipping scroll wrapper and widen the page, which then
      // scrolls sideways at 320 px (WCAG 1.4.10).
      className="bg-ax-card border-ax-border rounded-ax-container shadow-ax-low focus-visible:outline-ring relative overflow-hidden border focus-visible:outline-2 focus-visible:outline-offset-2"
    >
      <div
        className={cn(
          "border-ax-border flex flex-wrap items-center gap-x-3 gap-y-2 border-b py-3 ps-4 pe-2.5",
          CARD_HEADING_TINT
        )}
      >
        <span
          className={cn(
            "bg-ax-muted rounded-ax-inner flex size-8 shrink-0 items-center justify-center",
            CARD_HEADING_FILL
          )}
        >
          <ProviderLogo provider={section.providerType} className="size-5" />
        </span>
        <div className="flex min-w-0 flex-col">
          <Heading level={2} id={headingId} className="text-base break-words">
            {section.name}
          </Heading>
          <Text type="supporting">{summary}</Text>
        </div>
        {setup ? <StatusLabel status={setup.tone} label={setup.label} /> : null}
        <div className="ms-auto flex items-center gap-1">
          <Button
            size="sm"
            label={t("add_model")}
            aria-label={t("admin_models_add_model_to", { name: section.name })}
            icon={<Plus className="size-4" aria-hidden="true" />}
            onClick={() => onAddModel(section.providerId)}
          />
          <DropdownMenu
            button={{
              label: t("admin_models_provider_menu", { name: section.name }),
              tooltip: t("admin_models_provider_menu", { name: section.name }),
              icon: <MoreHorizontal className="size-4" aria-hidden="true" />,
              isIconOnly: true,
              variant: "ghost",
              size: "sm"
            }}
            hasChevron={false}
            alignment="end"
          >
            <DropdownMenuItem
              icon={Pencil}
              label={t("edit_provider")}
              onClick={() => setShowEdit(true)}
            />
            <DropdownMenuDivider />
            <DropdownMenuItem
              icon={Trash2}
              label={t("delete_provider")}
              // The reason is at the action, and the item stays reachable:
              // Astryx menus skip disabled items, reason and all.
              description={
                dependencyCount > 0
                  ? t("provider_delete_models_first", { count: dependencyCount })
                  : undefined
              }
              variant="destructive"
              onClick={() => setShowDelete(true)}
            />
          </DropdownMenu>
        </div>
      </div>

      <ProviderConnectionStatus provider={section.provider} />

      {visibleModelCount === 0 ? (
        <Text type="supporting" className="block px-4 py-3">
          {t(dependencyCount > 0 ? "no_models_found" : "provider_no_models")}
        </Text>
      ) : (
        <>
          {/* Rows on a phone (decision 31), the table from 768 px; both until
              the width is known, CSS showing one. */}
          {phone !== false ? (
            <div className="md:hidden">
              {/* The table's header in short: what the switch at each row's end is. */}
              <div
                aria-hidden="true"
                className="text-ax-text-secondary border-ax-border flex justify-between border-b px-4 py-1.5 text-xs font-medium"
              >
                <span>{t("model")}</span>
                <span className="pe-14">{t("active")}</span>
              </div>
              <ul aria-labelledby={headingId} className="divide-ax-border divide-y px-4">
                {models.map(({ model, kind }) => (
                  <ModelRow
                    key={model.id}
                    model={model}
                    kind={kind}
                    classifications={classifications}
                    securityEnabled={securityEnabled}
                    showKind={showKind}
                    realtimeEligibility={section.provider.realtime_eligibility}
                    onAction={(action) => setModelSelection({ model, kind, action })}
                    layout="list"
                  />
                ))}
              </ul>
            </div>
          ) : null}
          {phone !== true ? (
            <div className="@container/models max-md:hidden">
              <ModelTable
                models={models}
                onModelAction={setModelSelection}
                labelledBy={headingId}
                showKind={showKind}
                classifications={classifications}
                securityEnabled={securityEnabled}
                realtimeEligibility={section.provider.realtime_eligibility}
              />
            </div>
          ) : null}
        </>
      )}

      {shownSelection && (
        <ModelDialogs
          key={`${shownSelection.kind}:${shownSelection.model.id}`}
          selection={shownSelection}
          classifications={classifications}
          securityEnabled={securityEnabled}
          onClose={() => {
            rescueFocus(
              () =>
                cardRef.current?.querySelector<HTMLElement>(
                  `[data-model-id="${CSS.escape(shownSelection.model.id)}"] [aria-haspopup="menu"]`
                ) ?? cardRef.current
            );
            setModelSelection((current) => (current === modelSelection ? null : current));
          }}
          onMigrate={() => setModelSelection({ ...shownSelection, action: "migrate" })}
          onEdit={() => setModelSelection({ ...shownSelection, action: "edit" })}
        />
      )}
      <ProviderEditDialog
        provider={section.provider}
        markedLiveTextModels={markedLiveTextModels}
        open={showEdit}
        onOpenChange={setShowEdit}
      />
      {dependencyCount > 0 ? (
        <DeleteBlockedDialog
          open={showDelete}
          onOpenChange={setShowDelete}
          title={t("provider_delete_blocked_title", { name: section.name })}
          description={
            <>
              <p>{t("provider_delete_blocked_description", { count: dependencyCount })}</p>
              <ul className="mt-3 list-disc space-y-1 ps-5">
                {section.models.map(({ model, kind }) => (
                  <li key={`${kind}:${model.id}`}>{modelDisplayName(model)}</li>
                ))}
              </ul>
            </>
          }
        />
      ) : (
        <ConfirmDialogControlled
          open={showDelete}
          onOpenChange={setShowDelete}
          title={t("delete_provider")}
          description={`${t("delete_provider_confirm", { name: section.name })} ${t("delete_provider_warning")}`}
          confirmLabel={t("delete")}
          pending={remove.isPending}
          onConfirm={() => remove.mutate()}
        />
      )}
    </section>
  );
}
