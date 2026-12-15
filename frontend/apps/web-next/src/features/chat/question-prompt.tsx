import { Button } from "@astryxdesign/core/Button";
import { CheckboxList, CheckboxListItem } from "@astryxdesign/core/CheckboxList";
import { useAnnounce, useMediaQuery } from "@astryxdesign/core/hooks";
import { HStack } from "@astryxdesign/core/HStack";
import { RadioList, RadioListItem } from "@astryxdesign/core/RadioList";
import { TextArea } from "@astryxdesign/core/TextArea";
import { isImeKeyEvent } from "@astryxdesign/core/utils";
import { Token } from "@astryxdesign/core/Token";
import { ArrowUp } from "lucide-react";
import { useTranslations } from "use-intl";
import { useId, type KeyboardEvent, type Ref } from "react";
import { questionAnswer, type OpenQuestion } from "./questions";

const MAX_HOTKEYS = 4;

export type AnswerDraft = Pick<OpenQuestion, "messageId" | "toolCallId"> & {
  picked: string[];
  other: string;
};

/**
 * A question the assistant asked. Choices are drafts. The same Return
 * keys as the composer submit the answer or add a line on touch.
 * The person can add context or clear the choices
 * without losing their text. Esc in the field moves to the composer.
 */
export function QuestionPrompt({
  question,
  answerRef,
  onAnswer,
  draft,
  onChange,
  retry,
  onDismiss,
  unavailable,
  answerHint,
  readOnly = false,
  plainText = (text) => text
}: {
  question: OpenQuestion;
  /** Return here when the person stops a queued card answer to edit it. */
  answerRef?: Ref<HTMLTextAreaElement>;
  /** Sends the answer as the next message. */
  onAnswer: (text: string) => void;
  /** The conversation keeps the draft while another turn is in flight. */
  draft?: AnswerDraft;
  onChange: (draft: AnswerDraft) => void;
  retry?: { text: string; hint?: string; send: () => void };
  /** The person would rather type: focus goes to the composer. */
  onDismiss: () => void;
  /** The host's readable reference names, without changing option identity. */
  plainText?: (text: string) => string;
  unavailable?: string | null;
  /** What replying in the current mode can do. */
  answerHint?: string;
  /** A pending switch can replace this question with a new conversation. */
  readOnly?: boolean;
}) {
  const t = useTranslations();
  const announce = useAnnounce();
  const coarse = useMediaQuery("(pointer: coarse)");
  const headingId = useId();
  const hintId = useId();
  const { picked = [], other = "" } = draft ?? {};
  const identity = { messageId: question.messageId, toolCallId: question.toolCallId };
  const setPicked = (picked: string[]) => onChange({ ...identity, picked, other });
  const setOther = (other: string) => onChange({ ...identity, picked, other });
  const answer = questionAnswer(question, picked, other);
  const repeat = retry?.text === answer ? retry : undefined;
  const canSend = answer.length > 0 && !readOnly && !unavailable;

  const send = () => {
    if (unavailable) announce(unavailable);
    else if (canSend && repeat) repeat.send();
    else if (canSend) onAnswer(answer);
  };
  // Number shortcuts belong to the options, never to the page or a
  // text field. Move focus with the selection, like the native arrow keys.
  const onQuestionKeyDown = (event: KeyboardEvent<HTMLElement>) => {
    if (event.target instanceof HTMLTextAreaElement) return onFieldKeyDown(event);
    if (
      readOnly ||
      event.altKey ||
      event.ctrlKey ||
      event.metaKey ||
      event.shiftKey ||
      event.repeat ||
      event.nativeEvent.isComposing ||
      !(event.target instanceof HTMLInputElement) ||
      !["radio", "checkbox"].includes(event.target.type)
    ) {
      return;
    }
    const index = Number(event.key) - 1;
    if (!Number.isInteger(index) || index < 0 || index >= MAX_HOTKEYS) return;
    const option = event.currentTarget.querySelectorAll<HTMLInputElement>(
      'input[type="radio"], input[type="checkbox"]'
    )[index];
    if (!option) return;
    event.preventDefault();
    option.focus();
    option.click();
  };

  const onFieldKeyDown = (event: KeyboardEvent<HTMLElement>) => {
    if (isImeKeyEvent(event.nativeEvent)) return;
    if (event.key === "Escape") {
      event.preventDefault();
      onDismiss();
    } else if (
      event.key === "Enter" &&
      (event.ctrlKey || event.metaKey || (!coarse && !event.shiftKey))
    ) {
      event.preventDefault();
      if (!event.repeat) send();
    }
  };

  const hint = coarse
    ? t("chat_question_hint_touch")
    : t("chat_question_hint", { count: Math.min(question.options.length, MAX_HOTKEYS) });

  return (
    <section
      aria-labelledby={headingId}
      data-clear-of-toasts=""
      onKeyDownCapture={onQuestionKeyDown}
      // It scrolls its own content where the conversation is too short to show it whole.
      className="border-ax-border bg-ax-card rounded-ax-chat wide:shadow-ax-med wide:overflow-y-auto wide:overscroll-y-contain flex min-h-0 w-full flex-col gap-3 border p-3.5"
    >
      <HStack wrap="wrap" vAlign="center" hAlign="between" gap={2}>
        <div className="flex min-w-0 flex-wrap items-center gap-2">
          {question.header && <Token label={plainText(question.header)} size="sm" color="blue" />}
          {(question.multiSelect || !question.header) && (
            <span className="text-ax-text-secondary text-xs">
              {question.multiSelect
                ? t("chat_question_pick_several")
                : t("chat_question_from_assistant")}
            </span>
          )}
        </div>
        <Button
          variant="ghost"
          size="sm"
          label={t(picked.length ? "chat_question_clear" : "chat_question_answer_freely")}
          isDisabled={readOnly && picked.length > 0}
          onClick={picked.length ? () => setPicked([]) : onDismiss}
        />
      </HStack>
      <h2 id={headingId} className="m-0 text-[15px] leading-snug font-semibold wrap-anywhere">
        {plainText(question.question)}
      </h2>
      {question.multiSelect ? (
        <CheckboxList
          label={plainText(question.question)}
          isLabelHidden
          value={picked}
          isReadOnly={readOnly}
          onChange={setPicked}
          density="compact"
        >
          {question.options.map((option) => (
            <CheckboxListItem
              key={option.label}
              value={option.label}
              label={plainText(option.label)}
              description={option.description ? plainText(option.description) : undefined}
            />
          ))}
        </CheckboxList>
      ) : (
        <RadioList
          label={plainText(question.question)}
          isLabelHidden
          value={picked[0] ?? ""}
          isDisabled={readOnly}
          onChange={(label) => setPicked([label])}
        >
          {question.options.map((option) => (
            <RadioListItem
              key={option.label}
              value={option.label}
              label={plainText(option.label)}
              description={option.description ? plainText(option.description) : undefined}
            />
          ))}
        </RadioList>
      )}
      <div
        className={
          answerHint
            ? "[&_textarea]:[field-sizing:content] [&_textarea]:max-h-[min(12rem,32dvh)] [&_textarea]:min-h-24"
            : "contents"
        }
      >
        <TextArea
          ref={answerRef}
          label={t("chat_question_other")}
          rows={answerHint ? 4 : 2}
          isReadOnly={readOnly}
          description={answerHint ? hint : undefined}
          value={other}
          onChange={setOther}
        />
      </div>
      <HStack wrap="wrap" vAlign="center" hAlign="between" gap={3}>
        <p
          id={hintId}
          className="text-ax-text-secondary m-0 min-w-0 flex-1 basis-28 text-xs wrap-anywhere"
        >
          {unavailable ?? repeat?.hint ?? answerHint ?? hint}
        </p>
        <Button
          variant="primary"
          size="sm"
          label={repeat ? t("chat_retry") : t("chat_question_send")}
          icon={<ArrowUp aria-hidden="true" className="size-4" />}
          aria-describedby={hintId}
          className="ms-auto shrink-0"
          isDisabled={!canSend}
          onClick={send}
        />
      </HStack>
    </section>
  );
}
