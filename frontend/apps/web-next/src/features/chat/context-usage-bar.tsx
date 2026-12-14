import { Button } from "@astryxdesign/core/Button";
import { Popover } from "@astryxdesign/core/Popover";
import { EyeOff, Info, TriangleAlert } from "lucide-react";
import { useFormatter, useTranslations } from "use-intl";
import { useMemo, useState, useSyncExternalStore } from "react";
import type { ContextUsage } from "@/lib/chat/use-preflight";
import { usePhoneScreen } from "@/lib/hooks/use-media-match";
import { cn } from "@/lib/utils";

const PINNED_STORAGE_KEY = "contextUsageBarPinned";

// localStorage-backed "always show" preference, read via useSyncExternalStore
// so every reader follows the same stored preference.
const pinListeners = new Set<() => void>();

function subscribePinned(callback: () => void) {
  pinListeners.add(callback);
  return () => pinListeners.delete(callback);
}

function readPinned() {
  try {
    return window.localStorage.getItem(PINNED_STORAGE_KEY) === "true";
  } catch {
    return false;
  }
}

/**
 * Whether the user asked to always see the meter (the chat menu's "Visa
 * kontextanvändning"). The meter can also surface automatically,
 * for example when file contents are missing from the estimate.
 */
export function useContextUsagePinned(): boolean {
  return useSyncExternalStore(subscribePinned, readPinned);
}

export function setContextUsagePinned(next: boolean) {
  try {
    window.localStorage.setItem(PINNED_STORAGE_KEY, next ? "true" : "false");
  } catch {
    // Ignore persistence failures (private mode / blocked storage).
  }
  for (const listener of pinListeners) listener();
}

/**
 * Segments use the eneo chart palette so each
 * keeps contrast against the track and each other in both themes:
 *   baseline prompt / locked input → neutral gray (provider prompt: system + RAG + history)
 *   locked output → green  (model's previous reply)
 *   pending text  → blue   (locally estimated tokens for the current input)
 *   baseline attachments / pending files → amber  (locally estimated multimodal/file tokens)
 */
const SEGMENT_CLASS: Record<string, string> = {
  baselinePrompt: "bg-ax-text-secondary",
  baselineFiles: "bg-ax-orange",
  lockedInput: "bg-ax-text-secondary",
  lockedOutput: "bg-ax-purple",
  pendingText: "bg-ax-blue",
  pendingFiles: "bg-ax-orange"
};

/**
 * After the first question, the meter appears from this share of the window,
 * or when the user pinned it. A new assistant's baseline is shown immediately.
 */
export const SHOW_FROM_PERCENT = 60;

/** Shortening a draft only helps if the rest of the context fits. */
export function contextLimitMessage(usage: ContextUsage) {
  const draft = usage.pendingTextTokens + usage.pendingFileTokens;
  return draft > 0 && usage.usedTokens - draft < usage.contextLimit
    ? "context_usage_will_exceed_estimate"
    : "context_usage_history_over_limit";
}

/** The meter's row and its track, shared by the meter and its place held while waiting. */
const ROW_CLASS =
  "rounded-ax-inner flex min-h-6 w-full items-center gap-3 px-1 text-xs leading-none pointer-coarse:min-h-11";
const TRACK_CLASS =
  "bg-ax-muted border-ax-border relative h-1.5 flex-1 overflow-hidden rounded-full border";

/**
 * Context-usage meter ported from the Svelte `ContextUsageBar`: a segmented
 * progress bar under the composer with a detailed popover breaking the estimate
 * into locked (last turn) vs pending (your text/files) tokens, the running
 * conversation total, and an over-limit warning. Shown for files whose contents
 * are missing from the estimate, from SHOW_FROM_PERCENT of the window,
 * when the estimate overflows, before the first question, or always when pinned.
 */
export function ContextUsageBar({
  usage,
  pending,
  fileEstimateMissing = false,
  modelName,
  cumulativeTokens,
  turnCount,
  onNewConversation
}: {
  usage: ContextUsage;
  /** The estimate for a new draft, file or model is on its way. */
  pending: boolean;
  /** Files are attached but the estimate for this draft has not arrived or failed. */
  fileEstimateMissing?: boolean;
  modelName?: string | null;
  cumulativeTokens: number;
  turnCount: number;
  onNewConversation?: () => void;
}) {
  const t = useTranslations();
  const { number: fmt } = useFormatter();

  const pinned = useContextUsagePinned();
  const phone = usePhoneScreen();
  const [open, setOpen] = useState(false);

  const {
    contextLimit,
    lockedInputTokens,
    lockedOutputTokens,
    pendingTextTokens,
    excludedFileCount,
    pendingFileTokens,
    assistantPromptTokens,
    assistantAttachmentTokens,
    skillContextTokens,
    usedTokens: projectedTotal,
    willExceedContext: willExceed
  } = usage;

  const baselineTotal = assistantPromptTokens + assistantAttachmentTokens;
  const pendingTotal = pendingTextTokens + pendingFileTokens;
  const hasUsage =
    contextLimit > 0 &&
    (lockedInputTokens + lockedOutputTokens + baselineTotal > 0 ||
      pendingTotal > 0 ||
      excludedFileCount > 0);
  const projectedPercent = contextLimit > 0 ? (projectedTotal / contextLimit) * 100 : 0;

  // Lay segments out left-to-right, capping each so they never overflow the bar.
  const segments = useMemo(() => {
    if (contextLimit <= 0) return [];
    const raw = [
      { key: "baselinePrompt", tokens: assistantPromptTokens },
      { key: "baselineFiles", tokens: assistantAttachmentTokens },
      { key: "lockedInput", tokens: lockedInputTokens },
      { key: "lockedOutput", tokens: lockedOutputTokens },
      { key: "pendingText", tokens: pendingTextTokens },
      { key: "pendingFiles", tokens: pendingFileTokens }
    ];
    let cursor = 0;
    return raw.map((segment) => {
      const widthPct = (segment.tokens / contextLimit) * 100;
      const capped = Math.max(0, Math.min(100 - cursor, widthPct));
      const result = { ...segment, leftPct: cursor, widthPct: capped };
      cursor += capped;
      return result;
    });
  }, [
    contextLimit,
    lockedInputTokens,
    lockedOutputTokens,
    pendingTextTokens,
    pendingFileTokens,
    assistantPromptTokens,
    assistantAttachmentTokens
  ]);

  const hasCumulative = cumulativeTokens > 0 && turnCount > 0;
  const cumulativeSummary =
    turnCount === 1
      ? t("context_usage_cumulative_summary_singular", {
          total: fmt(cumulativeTokens),
          turns: turnCount
        })
      : t("context_usage_cumulative_summary", { total: fmt(cumulativeTokens), turns: turnCount });
  const averagePerTurn = turnCount > 0 ? Math.round(cumulativeTokens / turnCount) : 0;

  function segmentClass(key: string) {
    if (willExceed && (key === "pendingText" || key === "pendingFiles")) return "bg-ax-error";
    return SEGMENT_CLASS[key] ?? "bg-ax-text-secondary";
  }

  // Show the assistant's fixed context before the first question, except on a
  // phone, where the composer's row is the room there is; later, surface the
  // meter as the window fills or when it is pinned.
  const warranted =
    excludedFileCount > 0 ||
    projectedPercent >= SHOW_FROM_PERCENT ||
    willExceed ||
    (turnCount === 0 && baselineTotal > 0 && !phone);
  const fileStatus = fileEstimateMissing
    ? pending
      ? t("context_usage_files_pending")
      : t("context_usage_files_unavailable")
    : null;
  const visible = (hasUsage && (warranted || pinned)) || (fileEstimateMissing && !pending);
  // Whether the row was there when the last estimate came, kept while a new one is on
  // its way. A row that would go meanwhile (its estimate is not in yet) holds its place,
  // without figures (no old estimate is shown), so the composer, centred before the
  // first question, does not jump as one types or changes the model. A row the
  // conversation already fills keeps its figures: they are current, not an old estimate.
  // Without an answer the row is as it would be.
  const [settledVisible, setSettledVisible] = useState(visible);
  if (!pending && settledVisible !== visible) setSettledVisible(visible);
  // File estimates may exclude content. Preserve the trigger and open dialog
  // during edits without suggesting the history alone is the new total.
  const keepFileRow = fileEstimateMissing && (settledVisible || pinned);
  if (!visible && !keepFileRow && open) setOpen(false);
  if (pending && settledVisible && !visible && !keepFileRow) {
    return (
      <div aria-hidden="true" className={ROW_CLASS}>
        <div className={TRACK_CLASS} />
      </div>
    );
  }
  if (!visible && !keepFileRow) return null;

  const percentLabel = projectedPercent.toFixed(projectedPercent >= 10 ? 0 : 1);

  const details = (
    <div className="flex flex-col text-xs">
      <div className="border-ax-border border-b pb-3">
        <p className="text-sm font-medium">{t("context_usage_estimate")}</p>
        <p className="text-ax-text-secondary mt-0.5 text-xs tabular-nums">
          {fileStatus ?? (
            <>
              ≈ {fmt(projectedTotal)} / {fmt(contextLimit)} {t("chat_tokens_separator")}{" "}
              {percentLabel}%
            </>
          )}
        </p>
      </div>

      <div className="space-y-3 py-3">
        {baselineTotal > 0 && (
          <div className="space-y-1.5">
            <p className="text-ax-text-secondary text-xs font-medium tracking-wide uppercase">
              {t("context_usage_section_baseline")}
            </p>
            <div className="flex items-baseline justify-between gap-3">
              <span>{t("context_usage_label_assistant_prompt")}</span>
              <span className="text-ax-text-secondary tabular-nums">
                {fmt(assistantPromptTokens)}
              </span>
            </div>
            <div className="flex items-baseline justify-between gap-3">
              <span>{t("context_usage_label_assistant_attachments")}</span>
              <span className="text-ax-text-secondary tabular-nums">
                {fmt(assistantAttachmentTokens)}
              </span>
            </div>
            <p className="text-ax-text-secondary text-xs leading-snug">
              {t("context_usage_assistant_baseline_hint")}
            </p>
            {skillContextTokens > 0 && (
              <>
                <div className="flex items-baseline justify-between gap-3 ps-3">
                  <span>{t("context_usage_label_skills_subset")}</span>
                  <span className="text-ax-text-secondary tabular-nums">
                    {fmt(skillContextTokens)}
                  </span>
                </div>
                <p className="text-ax-text-secondary ps-3 text-xs leading-snug">
                  {t("context_usage_skills_subset_hint")}
                </p>
              </>
            )}
          </div>
        )}
        {(lockedInputTokens > 0 || lockedOutputTokens > 0) && (
          <div className="space-y-1.5">
            <p className="text-ax-text-secondary text-xs font-medium tracking-wide uppercase">
              {t("context_usage_section_locked")}
            </p>
            <div className="flex items-baseline justify-between gap-3">
              <span className="flex items-center gap-2">
                <span className="bg-ax-text-secondary inline-block size-2.5 rounded-full" />
                {t("context_usage_label_input")}
              </span>
              <span className="text-ax-text-secondary tabular-nums">{fmt(lockedInputTokens)}</span>
            </div>
            <p className="text-ax-text-secondary ps-[18px] text-xs leading-snug">
              {t("context_usage_label_input_hint")}
            </p>
            <div className="flex items-baseline justify-between gap-3">
              <span className="flex items-center gap-2">
                <span className="bg-ax-purple inline-block size-2.5 rounded-full" />
                {t("context_usage_label_output")}
              </span>
              <span className="text-ax-text-secondary tabular-nums">{fmt(lockedOutputTokens)}</span>
            </div>
          </div>
        )}

        {excludedFileCount > 0 && (
          <p className="border-ax-border border-t pt-3 leading-snug">
            {t("context_usage_files_omitted_hint", { count: excludedFileCount })}
          </p>
        )}

        {pendingTotal > 0 && (
          <div className="border-ax-border space-y-1.5 border-t pt-3">
            <p className="text-ax-text-secondary text-xs font-medium tracking-wide uppercase">
              {t("context_usage_section_pending")}
            </p>
            {pendingTextTokens > 0 && (
              <div className="flex items-baseline justify-between gap-3">
                <span className="flex items-center gap-2">
                  <span className="bg-ax-blue inline-block size-2.5 rounded-full" />
                  {t("context_usage_label_your_text")}
                </span>
                <span className="text-ax-text-secondary tabular-nums">
                  {fmt(pendingTextTokens)}
                </span>
              </div>
            )}
            {pendingFileTokens > 0 && (
              <div className="flex items-baseline justify-between gap-3">
                <span className="flex items-center gap-2">
                  <span className="bg-ax-orange inline-block size-2.5 rounded-full" />
                  {t("context_usage_label_files")}
                </span>
                <span className="text-ax-text-secondary tabular-nums">
                  {fmt(pendingFileTokens)}
                </span>
              </div>
            )}
          </div>
        )}

        {pendingTotal > 0 && (
          <div className="border-ax-border space-y-1.5 border-t pt-3">
            <p className="text-ax-text-secondary text-xs font-medium tracking-wide uppercase">
              {t("context_usage_section_excluded")}
            </p>
            <p className="text-ax-text-secondary leading-snug">
              {t("context_usage_excluded_hint")}
            </p>
          </div>
        )}

        {hasCumulative && (
          <div className="border-ax-border space-y-1.5 border-t pt-3">
            <p className="text-ax-text-secondary text-xs font-medium tracking-wide uppercase">
              {t("context_usage_section_cumulative")}
            </p>
            <div className="flex items-baseline justify-between gap-3">
              <span>{t("context_usage_cumulative_label")}</span>
              <span className="text-ax-text-secondary tabular-nums">{cumulativeSummary}</span>
            </div>
            {turnCount > 1 && (
              <p className="text-ax-text-secondary text-xs leading-snug tabular-nums">
                {t("context_usage_cumulative_average", { average: fmt(averagePerTurn) })}
              </p>
            )}
            <p className="text-ax-text-secondary leading-snug">
              {t("context_usage_cumulative_hint")}
            </p>
          </div>
        )}

        {willExceed && (
          <div className="bg-ax-error-muted text-ax-error rounded-ax-inner flex flex-col gap-2 px-2 py-1.5">
            <div className="flex items-start gap-2">
              <TriangleAlert className="mt-0.5 size-3.5 shrink-0" aria-hidden />
              <span className="text-xs leading-snug">{t(contextLimitMessage(usage))}</span>
            </div>
            {onNewConversation && (
              <Button
                label={t("new_conversation")}
                variant="secondary"
                size="sm"
                onClick={() => {
                  setOpen(false);
                  onNewConversation();
                }}
                className="self-start"
              />
            )}
          </div>
        )}
      </div>

      <div className="border-ax-border flex items-center justify-between gap-2 border-t pt-2">
        {modelName ? (
          <p className="text-ax-text-secondary text-xs">
            {t("context_usage_model_label")}: <span className="text-ax-text">{modelName}</span>
          </p>
        ) : (
          <span />
        )}
        {/* Only a pinned meter can be hidden here: from SHOW_FROM_PERCENT it
            stays, as the warning it is. */}
        {pinned && !warranted && !fileStatus ? (
          <Button
            label={t("context_usage_menu_hide")}
            variant="ghost"
            size="sm"
            icon={<EyeOff className="size-3" aria-hidden />}
            onClick={() => {
              setOpen(false);
              setContextUsagePinned(false);
            }}
          />
        ) : (
          <span />
        )}
      </div>
    </div>
  );

  return (
    <Popover
      isOpen={open}
      onOpenChange={setOpen}
      placement="above"
      alignment="end"
      width={340}
      label={t("context_usage_estimate")}
      closeButtonLabel={t("close")}
      content={details}
    >
      <button
        type="button"
        aria-haspopup="dialog"
        aria-expanded={open}
        className={cn(
          ROW_CLASS,
          "text-ax-text-secondary hover:text-ax-text focus-visible:outline-ring transition-colors focus-visible:outline-2 focus-visible:outline-offset-2"
        )}
      >
        <span className="sr-only">{t("context_usage")}: </span>
        {fileStatus || excludedFileCount > 0 ? (
          <span className="flex-1 text-start leading-snug">
            {fileStatus ?? t("context_usage_files_omitted", { count: excludedFileCount })}
          </span>
        ) : (
          <div aria-hidden="true" className={TRACK_CLASS}>
            {segments.map((seg) =>
              seg.widthPct > 0 ? (
                <div
                  key={seg.key}
                  className={cn(
                    "absolute top-0 bottom-0 my-auto h-[calc(100%-2px)] rounded-full transition-[left,width] duration-(--duration-medium-min) ease-[cubic-bezier(0.22,1,0.36,1)]",
                    segmentClass(seg.key)
                  )}
                  style={{
                    left: `${seg.leftPct}%`,
                    width: `max(3px, calc(${seg.widthPct}% - 2px))`,
                    marginLeft: "1px"
                  }}
                />
              ) : null
            )}
          </div>
        )}
        <span
          className={cn(
            "flex items-center gap-1.5 whitespace-nowrap tabular-nums",
            willExceed ? "text-ax-error" : "text-ax-text-secondary"
          )}
        >
          {willExceed && <TriangleAlert className="size-3" aria-hidden />}
          {!fileStatus && (
            <>
              ≈ {fmt(projectedTotal)} / {fmt(contextLimit)} ({percentLabel}%)
            </>
          )}
          <Info className="size-3" aria-hidden />
        </span>
      </button>
    </Popover>
  );
}
