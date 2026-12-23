import { IconButton } from "@astryxdesign/core/IconButton";
import { ChevronDown, Lock, X } from "lucide-react";
import { useTranslations } from "use-intl";
import {
  useEffect,
  useId,
  useMemo,
  useRef,
  useState,
  useSyncExternalStore,
  type KeyboardEvent,
  type ReactNode
} from "react";
import { modelName, type ModelRef } from "@/components/ai-elements/model-selector";
import { ProviderLogo, modelLogoProvider } from "@/components/ai-elements/provider-logo";
import { sortModels } from "@/features/ai-models/sort-models";
import type { Schema } from "@/lib/api/models";
import { usePhoneScreen } from "@/lib/hooks/use-media-match";
import { cn } from "@/lib/utils";
import { ComposerPanel, useFitAbove, type ComposerPanelSurface } from "./composer-panel";
import { ModelInfo, ModelInfoCard, ModelInfoSheet } from "./model-info";
import { ModelList, SEARCH_FROM } from "./model-list";
import { queuePartnerUpdate } from "./partner-updates";
import {
  effectiveReasoningEffort,
  reasoningEffortLabel,
  reasoningNeedleAngle,
  reasoningEffortOptions
} from "./reasoning-effort";
import { ReasoningGauge } from "./reasoning-gauge";
import { ReasoningLevelChoice } from "./reasoning-level-choice";

type CompletionModel = Schema<"CompletionModelPublic">;

/**
 * A choice is saved once it has rested this long, or when its panel closes. A
 * phone's sheet holds the models and the levels and stays open: a model and a
 * level chosen one after the other there go in one update.
 */
const SAVE_DELAY_MS = 300;
/** The popover's width: the model menu, and with a model's details open beside it. */
const MODEL_MENU_WIDTH = 288;
const MODEL_INFO_WIDTH = 272;
const LEVEL_MENU_WIDTH = 232;

/** The model and the level as one choice; the level is null for the organisation's default. */
type Choice = { modelId: string | null; level: string | null };
/** What a save changes: only the parts the person changed. */
export type ModelReasoningChange = { modelId?: string; level?: string | null };

/**
 * A choice still saving, per assistant. It is kept here rather than in the
 * picker because it outlives the picker: the first question moves the
 * composer, which mounts the picker anew while the save is on its way.
 */
type Saving = {
  /** The latest choice, shown until its save settles. */
  latest: { id: number; choice: Choice };
  /** The parts carried by every save queued since saving began, kept until the latest save settles. */
  unsettled: Set<keyof Choice>;
  /** The latest save, which a choice that changes nothing waits for. */
  lastSave: Promise<unknown>;
};
const saving = new Map<string, Saving>();
const savingListeners = new Set<() => void>();
// One count for every assistant, so an older save never ends a newer choice's wait.
let lastChoiceId = 0;

function subscribeSaving(listener: () => void) {
  savingListeners.add(listener);
  return () => void savingListeners.delete(listener);
}

function setSaving(assistantId: string, next: Saving | null) {
  if (next) saving.set(assistantId, next);
  else saving.delete(assistantId);
  for (const listener of savingListeners) listener();
}

/**
 * The model and the level, shown at once and saved together after a rest, in
 * one update with the parts that changed. A level the model the choice rests
 * on does not offer is not saved. A rest also sends again the parts that the
 * saves queued since saving began carry, until the latest settles: a level
 * chosen while a model's save is on its way goes with that model, so were that
 * save refused, the backend checks the level against the model it was chosen
 * for, not the stored one. A model that is pinned, or follows the policy (no
 * id), is never sent: its part is never chosen. Only the save of the latest
 * choice ends the waiting state, so an older save that settles late never
 * shows an older choice. A rejected save falls back to the saved choice (the
 * caller reports the failure). What is still saving is kept per assistant,
 * outside the picker, until the latest save settles.
 */
function useRestedChoice(
  assistantId: string,
  saved: Choice,
  save: (change: ModelReasoningChange) => void | Promise<unknown>,
  levelsOf: (modelId: string | null) => string[]
) {
  const latest = useSyncExternalStore(
    subscribeSaving,
    () => saving.get(assistantId)?.latest ?? null
  );
  // What was shown when the rest began (a save still under way included), what
  // is chosen now, and the place it holds in the save queue.
  const resting = useRef<{
    timer: number;
    id: number;
    from: Choice;
    choice: Choice;
    rested: () => void;
  } | null>(null);
  const shown = latest?.choice ?? saved;
  // A choice still resting when the picker goes is saved, so its place in the queue is let go.
  const commitRef = useRef<() => void>(() => {});
  useEffect(() => () => commitRef.current(), []);

  const commit = () => {
    const rest = resting.current;
    if (!rest) return;
    resting.current = null;
    window.clearTimeout(rest.timer);
    // The rest's choice is the latest, so its record is there; were it not, the queue is still let go.
    const record = saving.get(assistantId);
    if (!record) return rest.rested();
    const { id, from, choice } = rest;
    const carried = record.unsettled;
    // A rest that ends where it began changes nothing, whatever is still on its way.
    const moved = choice.modelId !== from.modelId || choice.level !== from.level;
    const change: ModelReasoningChange = {};
    if (choice.modelId !== null && (choice.modelId !== from.modelId || carried.has("modelId")))
      change.modelId = choice.modelId;
    const levels = levelsOf(choice.modelId);
    if (
      (choice.level !== from.level || carried.has("level")) &&
      levels.length > 0 &&
      (choice.level === null || levels.includes(choice.level))
    ) {
      change.level = choice.level;
    }
    if (moved && Object.keys(change).length > 0) {
      for (const key of Object.keys(change) as (keyof Choice)[]) carried.add(key);
      record.lastSave = Promise.resolve(save(change)).catch(() => {});
    }
    // Queued behind its place, the save now holds the questions sent meanwhile.
    rest.rested();
    void record.lastSave.finally(() => {
      if (saving.get(assistantId)?.latest.id === id) setSaving(assistantId, null);
    });
  };
  useEffect(() => {
    commitRef.current = commit;
  });
  return {
    shown,
    busy: latest !== null,
    choose(part: Partial<Choice>) {
      const id = ++lastChoiceId;
      const from = resting.current?.from ?? shown;
      const choice = { ...(resting.current?.choice ?? shown), ...part };
      let rested = resting.current?.rested;
      if (resting.current) window.clearTimeout(resting.current.timer);
      else {
        // A question sent while the choice rests (Send pressed with the panel
        // open, before the panel closes) waits for its save, not just for
        // saves already made.
        const place = new Promise<void>((resolve) => (rested = resolve));
        void queuePartnerUpdate(() => place);
      }
      const record = saving.get(assistantId);
      setSaving(assistantId, {
        latest: { id, choice },
        unsettled: record?.unsettled ?? new Set(),
        lastSave: record?.lastSave ?? Promise.resolve()
      });
      resting.current = {
        id,
        from,
        choice,
        rested: rested!,
        timer: window.setTimeout(commit, SAVE_DELAY_MS)
      };
    },
    /** Saves a choice still resting, now: a question sent next must wait for it. */
    flush: commit
  };
}

export type ModelReasoningPickerProps = {
  /** The assistant the choice is saved on: a choice still saving is kept per assistant. */
  assistantId: string;
  models: CompletionModel[];
  selectedId: string | null | undefined;
  /** A model the governance policy pins: shown read-only, with a lock. */
  locked?: ModelRef | null;
  /** When false, input/output prices are hidden (org-controlled). */
  showPricing?: boolean;
  /** Whether the governance policy lets people choose the reasoning level. */
  levelConfigurable?: boolean;
  /** The reasoning level stored on the assistant, if any. */
  storedLevel: string | null;
  /** The organisation policy's default level, if any. */
  policyDefaultLevel: string | null;
  /**
   * Saves what changed in one update: the model, the level (null for the
   * organisation default), or both. A rejected save shows the stored choice again.
   */
  onSave: (change: ModelReasoningChange) => void | Promise<unknown>;
};

/**
 * The personal chat composer's model picker, and the reasoning level where
 * people may choose it. Beside the send button it is two pills, each with a
 * small menu of its own: the model (logo and name) and the level. A choice
 * closes its menu. Every model row has an info button that opens the model's
 * details next to the list (what it is for, where it runs, what it can do, its
 * prices) without choosing it. On a phone it is one pill, with the level after
 * the model, and one sheet: the list and the levels under it; the sheet stays
 * open until it is closed, and a model's details open in a sheet of their own
 * over it. A model pinned by the governance policy shows its details in place
 * of the list.
 */
export function ModelReasoningPicker({
  assistantId,
  models,
  selectedId,
  locked = null,
  showPricing = true,
  levelConfigurable = true,
  storedLevel,
  policyDefaultLevel,
  onSave
}: ModelReasoningPickerProps) {
  const t = useTranslations();
  const infoDomId = useId();
  const phone = usePhoneScreen();
  const [modelOpen, setModelOpen] = useState(false);
  const [levelOpen, setLevelOpen] = useState(false);
  const [query, setQuery] = useState("");
  const [infoId, setInfoId] = useState<string | null>(null);
  // One pill or two is chosen as a panel opens and kept until it closes, as the
  // panel's own surface is: a phone turned with the sheet open keeps its sheet.
  const [openedCompact, setOpenedCompact] = useState<boolean | null>(null);
  const anyOpen = modelOpen || levelOpen;
  if (anyOpen && openedCompact === null) setOpenedCompact(phone);
  if (!anyOpen && openedCompact !== null) setOpenedCompact(null);
  const compact = openedCompact ?? phone;

  const sorted = useMemo(() => sortModels(models), [models]);
  const byId = useMemo(() => new Map(sorted.map((item) => [item.id, item])), [sorted]);
  const choice = useRestedChoice(
    assistantId,
    { modelId: locked ? locked.id : (selectedId ?? null), level: storedLevel },
    onSave,
    (id) => reasoningEffortOptions(id ? byId.get(id) : undefined)
  );
  const shownId = choice.shown.modelId;
  const shown = shownId ? byId.get(shownId) : undefined;
  const shownName = locked
    ? modelName(locked)
    : shown
      ? modelName(shown)
      : shownId
        ? t("unsupported_model_selected")
        : t("select_a_model");

  const levels = reasoningEffortOptions(shown);
  // The organisation's default, when the shown model offers it: named with the
  // default, which follows the organisation when it changes its level.
  const policyLevel = effectiveReasoningEffort({
    stored: null,
    policyDefault: policyDefaultLevel,
    options: levels
  });
  // The account's own level, also when it is the same as the organisation's:
  // only "Standard" follows a changed default. A level the shown model does
  // not offer is not in force.
  const ownLevel = effectiveReasoningEffort({
    stored: choice.shown.level,
    policyDefault: null,
    options: levels
  });
  const ownLevelText = ownLevel ? reasoningEffortLabel(ownLevel, t) : null;
  // The gauge shows the level the model is asked for: one's own, else the organisation's.
  const needleAngle = reasoningNeedleAngle(ownLevel ?? policyLevel, levels);
  // On a phone the one pill says the level too, when the account has one of its own.
  const levelInModelPill = levelConfigurable && compact ? ownLevelText : null;

  const label = t("completion_model");
  const levelLabel = t("reasoning_effort");
  const searchable = sorted.length >= SEARCH_FROM;
  const info = infoId ? byId.get(infoId) : undefined;
  const lockedModel = locked ? byId.get(locked.id) : undefined;

  const changeModelOpen = (next: boolean) => {
    if (!next) {
      choice.flush();
      setQuery("");
      setInfoId(null);
    }
    setModelOpen(next);
  };
  const changeLevelOpen = (next: boolean) => {
    if (!next) choice.flush();
    setLevelOpen(next);
  };
  const chooseLevel = (picked: string | null) => {
    if (picked !== ownLevel) choice.choose({ level: picked });
  };

  const modelPanel = ({ stacked, anchor, onClose }: ComposerPanelSurface) => (
    <ModelPanel
      stacked={stacked}
      anchor={anchor}
      onClose={onClose}
      title={label}
      filling={searchable && !locked}
      columnClassName={locked ? undefined : searchable ? "min-h-50" : "min-h-40"}
      infoId={info ? info.id : null}
      onCloseInfo={() => setInfoId(null)}
      card={
        stacked ? (
          <ModelInfoSheet
            id={infoDomId}
            model={info ?? null}
            showPricing={showPricing}
            onClose={() => setInfoId(null)}
          />
        ) : (
          info && (
            <ModelInfoCard
              // A card of its own per model: focus moves to each as it opens.
              key={info.id}
              id={infoDomId}
              model={info}
              showPricing={showPricing}
              anchor={anchor}
            />
          )
        )
      }
      levels={
        levelConfigurable && (
          <ReasoningLevelChoice
            stacked
            levels={levels}
            ownLevel={ownLevel}
            policyLevel={policyLevel}
            needleAngle={needleAngle}
            onChoose={chooseLevel}
          />
        )
      }
    >
      {locked ? (
        <div className="flex min-h-0 flex-col gap-3 overflow-y-auto">
          <div className="flex flex-col gap-0.5">
            <p className="flex items-center gap-2 text-sm font-semibold">
              <Lock aria-hidden="true" className="text-ax-text-secondary size-3.5 shrink-0" />
              {shownName}
            </p>
            <p className="text-ax-text-secondary text-xs">{t("governance_locked_by_admin")}</p>
          </div>
          {lockedModel && <ModelInfo model={lockedModel} showPricing={showPricing} />}
        </div>
      ) : (
        <ModelList
          models={sorted}
          chosenId={shownId}
          onChoose={(id) => {
            if (id !== shownId) choice.choose({ modelId: id });
            // Beside the pill a choice closes the menu; the sheet also holds the levels.
            if (!stacked) changeModelOpen(false);
          }}
          query={query}
          onQuery={setQuery}
          infoId={info ? info.id : null}
          infoDomId={infoDomId}
          onToggleInfo={(id) => setInfoId((current) => (current === id ? null : id))}
          stacked={stacked}
          open={modelOpen}
        />
      )}
    </ModelPanel>
  );

  const levelPanel = ({ anchor }: ComposerPanelSurface) => (
    <LevelPanel anchor={anchor}>
      <ReasoningLevelChoice
        stacked={false}
        levels={levels}
        ownLevel={ownLevel}
        policyLevel={policyLevel}
        onChoose={(picked) => {
          chooseLevel(picked);
          changeLevelOpen(false);
        }}
      />
    </LevelPanel>
  );

  // What the level's pill shows: the account's own level, "Standard" while it
  // follows the organisation's, and for a model without levels the pill stays
  // and its menu says why, so the footer keeps its shape between models.
  const levelText =
    levels.length === 0 ? t("model_picker_reasoning") : (ownLevelText ?? t("default_behavior"));
  const levelValue =
    levels.length === 0 ? t("model_picker_no_levels") : (ownLevelText ?? t("default_behavior"));

  return (
    <>
      {levelConfigurable && !compact && (
        <ComposerPanel
          face={
            <>
              <ReasoningGauge angle={needleAngle} />
              {/* In a composer under 40rem (a chat beside an open panel), or one with
                  three panel pills, the gauge stands for the level: with the text, the
                  pills pushed Send out of the composer or broke the footer into two rows. */}
              <span className="composer-crowded:sr-only @max-[40rem]/composer:sr-only">
                {levelText}
              </span>{" "}
              <ChevronDown aria-hidden="true" className="size-3.5 shrink-0" />
            </>
          }
          name={t("model_picker_level_named", { label: levelLabel, level: levelValue })}
          busy={choice.busy}
          label={levelLabel}
          open={levelOpen}
          onOpenChange={changeLevelOpen}
          width={LEVEL_MENU_WIDTH}
          alignment="end"
          sheetHeight="hug"
        >
          {levelPanel}
        </ComposerPanel>
      )}
      <ComposerPanel
        face={
          <>
            {locked ? (
              <Lock aria-hidden="true" className="size-[15px] shrink-0" />
            ) : (
              <ProviderLogo provider={modelLogoProvider(shown)} />
            )}
            {/* Below 640 px the provider's logo stands for the model: a name here
                pushed the send button off a 390 px screen. So it does in a composer
                under 30rem. A long name is cut by the composer's width, not the window's
                (beside an open panel the composer is half of it), and shorter still
                where three panel pills share the row. */}
            <span className="composer-crowded:max-w-28 max-w-[min(12rem,28cqw)] truncate max-sm:sr-only @max-[30rem]/composer:sr-only">
              {shownName}
            </span>{" "}
            {levelInModelPill && (
              <>
                {/* A rule is an item of its own, so the pill's gap sets the room on both sides. */}
                <span
                  aria-hidden="true"
                  className="border-ax-border-strong h-3.5 border-s max-sm:hidden"
                />{" "}
                {/* A level of one's own stays in view on a phone too: the logo alone
                    is the same for every level. */}
                <span className="text-ax-text-secondary font-medium">{levelInModelPill}</span>
              </>
            )}
            {/* On a phone the room goes to the level; the composer's other pills have no chevron. */}
            <ChevronDown aria-hidden="true" className="size-3.5 shrink-0 max-sm:hidden" />
          </>
        }
        name={
          levelInModelPill
            ? t("chat_model_with_reasoning_named", {
                label,
                model: shownName,
                level: levelInModelPill
              })
            : t("chat_model_named", { label, model: shownName })
        }
        busy={choice.busy}
        label={label}
        open={modelOpen}
        onOpenChange={changeModelOpen}
        width={info && !compact ? MODEL_MENU_WIDTH + MODEL_INFO_WIDTH : MODEL_MENU_WIDTH}
        alignment="end"
        // A search field brings up the keyboard: only a tall sheet makes room for it.
        // Without one (a pinned model has none) the sheet is as tall as its content.
        sheetHeight={searchable && !locked ? "tall" : "hug"}
      >
        {modelPanel}
      </ComposerPanel>
    </>
  );
}

/**
 * The model panel's frame. Beside the pill: the list, and a model's details to
 * its left while they are open, so the list stays where it is under the
 * pointer. In the sheet: a title, the list and the levels under it, and the
 * details' own sheet, which opens over this one.
 */
function ModelPanel({
  stacked,
  anchor,
  onClose,
  title,
  filling,
  columnClassName,
  infoId,
  onCloseInfo,
  card,
  levels,
  children
}: ComposerPanelSurface & {
  title: string;
  /** In a tall sheet: take its height, so the model list scrolls above the levels. */
  filling: boolean;
  /** The sheet's list column: how short the sheet may squeeze it. */
  columnClassName?: string;
  /** The model whose details are open. */
  infoId: string | null;
  onCloseInfo: () => void;
  /** A model's details: beside the list while open, or their sheet over a phone's. */
  card: ReactNode;
  /** The level control, under the list in the sheet. */
  levels: ReactNode;
  children: ReactNode;
}) {
  const t = useTranslations();
  const list = useFitAbove(anchor);
  // Beside the pill, Escape closes open details first and gives focus back to
  // their button; pressed again it closes the panel. The panel's own Escape
  // gives way to a key that is already handled. A phone's details are a sheet
  // of their own, which Escape closes before the one beneath.
  const closeInfoOnEscape = (event: KeyboardEvent<HTMLDivElement>) => {
    if (event.key !== "Escape" || !infoId) return;
    event.preventDefault();
    const button = [...event.currentTarget.querySelectorAll<HTMLElement>("[data-model-info]")].find(
      (candidate) => candidate.dataset.modelInfo === infoId
    );
    onCloseInfo();
    button?.focus();
  };

  if (!stacked) {
    return (
      <div
        role="presentation"
        className="flex min-h-0 flex-row-reverse"
        onKeyDown={closeInfoOnEscape}
      >
        <div ref={list} className="flex min-h-0 min-w-0 flex-1 flex-col gap-2">
          {children}
        </div>
        {card}
      </div>
    );
  }
  return (
    <div className={cn("flex min-h-0 flex-col gap-3 p-4", filling && "h-full")}>
      <div className="flex shrink-0 items-center justify-between gap-3">
        <p className="text-sm font-semibold">{title}</p>
        <IconButton
          label={t("close")}
          icon={<X aria-hidden="true" />}
          variant="ghost"
          onClick={onClose}
        />
      </div>
      {/* The column shrinks so its list scrolls, but never below the list's rows and the
          search above them: a sheet shorter than that scrolls, and the levels follow the
          list instead of being drawn over it. A pinned model has no list: its column
          keeps its content's height. */}
      <div className={cn("flex min-w-0 flex-1 flex-col gap-2", columnClassName)}>{children}</div>
      {levels && (
        <div className="border-ax-border flex shrink-0 flex-col gap-2 border-t pt-3">{levels}</div>
      )}
      {card}
    </div>
  );
}

/** The level menu's frame, kept within the room above its pill. */
function LevelPanel({ anchor, children }: { anchor?: HTMLElement | null; children: ReactNode }) {
  const panel = useFitAbove(anchor);
  return (
    <div ref={panel} className="flex min-h-0 flex-col gap-1 overflow-y-auto">
      {children}
    </div>
  );
}
