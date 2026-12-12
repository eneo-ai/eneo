import { Button } from "@astryxdesign/core/Button";
import { CheckboxList, CheckboxListItem } from "@astryxdesign/core/CheckboxList";
import { RadioList, RadioListItem } from "@astryxdesign/core/RadioList";
import { TextInput } from "@/components/astryx/text-input";
import { Token } from "@astryxdesign/core/Token";
import { ArrowUp } from "lucide-react";
import { useTranslations } from "use-intl";
import { useId, useState, type KeyboardEvent } from "react";
import { questionAnswer, type OpenQuestion } from "./questions";

const MAX_HOTKEYS = 4;

export type AnswerDraft = Pick<OpenQuestion, "messageId" | "toolCallId"> & {
  picked: string[];
  other: string;
};

/**
 * A question the assistant asked, docked above the composer until it is
 * answered. Choices are drafts. Only the Answer button or Enter in the
 * text field sends them. The person can add context or clear the choices
 * without losing their text. Esc in the field moves to the composer.
 */
export function QuestionPrompt({
  question,
  onAnswer,
  initialAnswer,
  onDismiss,
  plainText = (text) => text,
  sending = false
}: {
  question: OpenQuestion;
  /** Sends the answer as the next message. */
  onAnswer: (text: string, draft: AnswerDraft) => void;
  /** Restore just this question after a rejected send. */
  initialAnswer?: AnswerDraft;
  /** The person would rather type: focus goes to the composer. */
  onDismiss: () => void;
  /** The host's readable reference names, without changing option identity. */
  plainText?: (text: string) => string;
  sending?: boolean;
}) {
  const t = useTranslations();
  const headingId = useId();
  const [picked, setPicked] = useState<string[]>(initialAnswer?.picked ?? []);
  const [other, setOther] = useState(initialAnswer?.other ?? "");
  const answer = questionAnswer(question, picked, other);
  const retry =
    initialAnswer && answer === questionAnswer(question, initialAnswer.picked, initialAnswer.other);
  const canSend = answer.length > 0 && !sending;

  const send = () => {
    if (canSend)
      onAnswer(answer, {
        messageId: question.messageId,
        toolCallId: question.toolCallId,
        picked,
        other
      });
  };
  // Number shortcuts belong to the options, never to the page or a
  // text field. Move focus with the selection, like the native arrow keys.
  const onOptionKeyDown = (event: KeyboardEvent<HTMLElement>) => {
    if (
      sending ||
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

  const onFieldKeyDown = (event: KeyboardEvent<HTMLInputElement>) => {
    if (event.key !== "Escape") return;
    event.preventDefault();
    onDismiss();
  };

  const hint = t("chat_question_hint", {
    count: Math.min(question.options.length, MAX_HOTKEYS)
  });

  return (
    <section
      aria-labelledby={headingId}
      onKeyDownCapture={onOptionKeyDown}
      // It scrolls its own content where the conversation is too short to show it whole.
      className="border-ax-border bg-ax-card rounded-ax-chat shadow-ax-med flex min-h-0 w-full flex-col gap-2.5 overflow-y-auto overscroll-y-contain border p-3.5"
    >
      <div className="flex items-center justify-between gap-3">
        <div className="flex min-w-0 flex-wrap items-center gap-2">
          {question.header && <Token label={plainText(question.header)} size="sm" color="blue" />}
          <span className="text-ax-text-secondary text-xs">
            {t("chat_question_from_assistant")}
            {question.multiSelect && ` · ${t("chat_question_pick_several")}`}
          </span>
        </div>
        <Button
          variant="ghost"
          size="sm"
          label={t(picked.length ? "chat_question_clear" : "chat_question_answer_freely")}
          onClick={picked.length ? () => setPicked([]) : onDismiss}
        />
      </div>
      <h2 id={headingId} className="m-0 text-[15px] leading-snug font-semibold">
        {plainText(question.question)}
      </h2>
      {question.multiSelect ? (
        <CheckboxList
          label={plainText(question.question)}
          isLabelHidden
          value={picked}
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
      <TextInput
        label={t("chat_question_other")}
        value={other}
        onChange={setOther}
        onEnter={send}
        onKeyDown={onFieldKeyDown}
      />
      <div className="flex min-h-8 items-center justify-between gap-3">
        <p className="text-ax-text-secondary m-0 text-xs">{hint}</p>
        <Button
          variant="primary"
          size="sm"
          label={retry ? t("chat_retry") : t("chat_question_send")}
          icon={<ArrowUp aria-hidden="true" className="size-4" />}
          isDisabled={!canSend}
          isLoading={sending}
          isInterruptible
          onClick={send}
        />
      </div>
    </section>
  );
}
