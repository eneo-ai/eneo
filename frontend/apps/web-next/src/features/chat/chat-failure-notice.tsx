import { Button } from "@astryxdesign/core/Button";
import { HStack, VStack } from "@astryxdesign/core/Layout";
import { ChevronDown, CircleAlert } from "lucide-react";
import { useId, type Ref } from "react";
import { useFormatter, useTranslations } from "use-intl";
import { useCollapsible } from "@/components/astryx/collapsible";
import type { ChatFailure } from "@/lib/chat/chat-error";

type Props = {
  failure: ChatFailure;
  preserved?: "answer" | "question";
  retry?: {
    send: () => void;
    hint?: string;
    unavailable?: string | null;
    uploads?: { files: readonly { key: string; name: string }[]; discard: () => void };
  };
  retryRef: Ref<HTMLButtonElement>;
  onNewConversation?: () => void;
};

// The send handler announces the error once. Keep the recovery options
// with that turn, including when a failed first send returns to the start.
export function ChatFailureNotice({
  failure,
  preserved,
  retry,
  retryRef,
  onNewConversation
}: Props) {
  const t = useTranslations();
  const format = useFormatter();
  const messageId = useId();
  const hintId = useId();
  const detailsId = useId();
  const { isOpen, toggle } = useCollapsible({ isCollapsible: { defaultIsOpen: false } });
  const { used, limit } = failure.context ?? {};
  const uploads = retry?.uploads;
  const hint = retry?.unavailable ?? retry?.hint;
  const hasDetails = failure.details.length > 0 || Boolean(uploads);
  const startNew = failure.context && onNewConversation;

  return (
    <HStack vAlign="start" gap={2} className="w-full max-w-prose min-w-0 text-start text-sm">
      <CircleAlert aria-hidden="true" className="text-ax-error mt-0.5 size-4 shrink-0" />
      <VStack gap={2} className="min-w-0 flex-1 wrap-anywhere">
        <p id={messageId} className="m-0 font-medium">
          {failure.message}
        </p>
        {used !== undefined && limit !== undefined && (
          <p className="text-ax-text-secondary m-0">
            {t("chat_context_rejection_counts", {
              used: format.number(used),
              limit: format.number(limit),
              excess: format.number(used - limit)
            })}
          </p>
        )}
        {preserved && (
          <p className="text-ax-text-secondary m-0">
            {t(
              preserved === "answer"
                ? "chat_context_answer_preserved"
                : "chat_context_draft_preserved"
            )}
          </p>
        )}
        {hint && (
          <p id={hintId} className="text-ax-text-secondary m-0">
            {hint}
          </p>
        )}
        {(retry || startNew || hasDetails) && (
          <HStack wrap="wrap" vAlign="center" gap={2}>
            {startNew && (
              <Button
                label={t("new_conversation")}
                size="sm"
                variant="secondary"
                onClick={startNew}
              />
            )}
            {retry && (
              <Button
                ref={retryRef}
                label={t("chat_retry")}
                size="sm"
                variant="secondary"
                isDisabled={Boolean(retry.unavailable)}
                aria-describedby={hint ? `${messageId} ${hintId}` : messageId}
                onClick={retry.send}
              />
            )}
            {hasDetails && (
              <Button
                label={t(isOpen ? "chat_error_hide_details" : "chat_error_show_details")}
                size="sm"
                variant="ghost"
                endContent={
                  <ChevronDown
                    aria-hidden="true"
                    className={isOpen ? "size-4 rotate-180" : "size-4"}
                  />
                }
                aria-controls={detailsId}
                aria-expanded={isOpen}
                onClick={toggle}
              />
            )}
          </HStack>
        )}
        {hasDetails && (
          <div hidden={!isOpen} id={detailsId} className="space-y-2">
            {uploads && (
              <VStack gap={1} hAlign="start">
                <p className="m-0 font-medium">{t("chat_retry_uploads")}</p>
                <ul className="m-0 list-none space-y-1 p-0">
                  {uploads.files.map((file) => (
                    <li key={file.key}>
                      <bdi>{file.name}</bdi>
                    </li>
                  ))}
                </ul>
                <Button
                  size="sm"
                  variant="ghost"
                  label={t("chat_retry_discard")}
                  onClick={uploads.discard}
                />
              </VStack>
            )}
            {failure.details.length > 0 && (
              <ul
                aria-label={t("chat_error_details_label")}
                className="text-ax-text-secondary m-0 list-none space-y-1 p-0 font-mono text-xs"
              >
                {failure.details.map((line) => (
                  <li key={line}>{line}</li>
                ))}
              </ul>
            )}
          </div>
        )}
      </VStack>
    </HStack>
  );
}
