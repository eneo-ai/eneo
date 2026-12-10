import { Button } from "@astryxdesign/core/Button";
import { DateTimeInput, type ISODateTimeString } from "@astryxdesign/core/DateTimeInput";
import { Dialog, DialogHeader } from "@astryxdesign/core/Dialog";
import { useAnnounce } from "@astryxdesign/core/hooks";
import { useLocale } from "@astryxdesign/core/i18n";
import { Layout, LayoutContent, LayoutFooter } from "@astryxdesign/core/Layout";
import { RadioList, RadioListItem } from "@astryxdesign/core/RadioList";
import { Selector } from "@astryxdesign/core/Selector";
import { Switch } from "@astryxdesign/core/Switch";
import { TextArea } from "@astryxdesign/core/TextArea";
import { TextInput } from "@/components/astryx/text-input";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useTranslations } from "use-intl";
import { useId, useRef, useState } from "react";
import { revealProblems } from "@/components/composites/field-problem";
import { useReturnFocus } from "@/components/ui/dialog-focus";
import { browserApi } from "@/lib/api/browser";
import { unwrap } from "@/lib/api/errors";
import { toastApiError } from "@/lib/api/toast";
import { toast } from "@/lib/toast";
import { adminModelsQueryOptions } from "@/features/admin/models/models";
import {
  initialDraft,
  isSpaceTarget,
  publicByDefault,
  targetLabel,
  type DraftTarget,
  MESSAGE_MAX_LENGTH,
  messageBody,
  messageProblems,
  OPERATIONAL_MESSAGES_KEY,
  type MessageDraft,
  type MessageProblem,
  type OperationalMessage,
  type OperationalMessageScope,
  type OperationalMessageSeverity,
  type OperationalMessageWrite
} from "@/features/operational-messages/operational-messages";

/**
 * Where messages are managed. An administrator targets the organisation or a
 * model through the admin endpoints; a space's administrator targets the
 * space or one of its assistants through the space's.
 */
export type MessageContext =
  | { kind: "admin" }
  | { kind: "space"; spaceId: string; assistants: { id: string; name: string }[] };

function saveMessage(
  context: MessageContext,
  message: OperationalMessage | null,
  body: OperationalMessageWrite
): Promise<OperationalMessage> {
  if (context.kind === "space") {
    const space_id = context.spaceId;
    return message
      ? unwrap(
          browserApi.PUT("/api/v1/spaces/{space_id}/operational-messages/{id}/", {
            params: { path: { space_id, id: message.id } },
            body
          })
        )
      : unwrap(
          browserApi.POST("/api/v1/spaces/{space_id}/operational-messages/", {
            params: { path: { space_id } },
            body
          })
        );
  }
  return message
    ? unwrap(
        browserApi.PUT("/api/v1/admin/operational-messages/{id}/", {
          params: { path: { id: message.id } },
          body
        })
      )
    : unwrap(browserApi.POST("/api/v1/admin/operational-messages/", { body }));
}

/** 24-hour clock where the locale writes one (Swedish), 12-hour otherwise. */
function useHourFormat(): "12h" | "24h" {
  const locale = useLocale();
  const cycle = new Intl.DateTimeFormat(locale, { hour: "numeric" }).resolvedOptions().hourCycle;
  return cycle === "h11" || cycle === "h12" ? "12h" : "24h";
}

/**
 * The message's fields. Problems are explained at their field on save (WCAG
 * 3.3.1, 3.3.3) and focus moves to the first; the save button is never
 * disabled, and busy it keeps focus while a second press is ignored. "No end"
 * disables and empties the end field; without it the end is required and
 * must come after the start.
 */
function MessageForm({
  formId,
  message,
  context,
  defaultTarget,
  onSaved,
  onPendingChange
}: {
  formId: string;
  /** Null: create mode. */
  message: OperationalMessage | null;
  context: MessageContext;
  defaultTarget: DraftTarget;
  onSaved: () => void;
  onPendingChange: (pending: boolean) => void;
}) {
  const t = useTranslations();
  const queryClient = useQueryClient();
  const announce = useAnnounce();
  const hourFormat = useHourFormat();
  const [draft, setDraft] = useState<MessageDraft>(() =>
    initialDraft(message, new Date(), defaultTarget)
  );
  const [submitted, setSubmitted] = useState(false);
  const messageRef = useRef<HTMLTextAreaElement>(null);
  const targetRef = useRef<HTMLButtonElement>(null);
  const models = useQuery({
    ...adminModelsQueryOptions(browserApi),
    enabled: context.kind === "admin"
  });
  // Posted from a space: an administrator sees its target but changes it only there.
  const targetLocked =
    context.kind === "admin" && message !== null && isSpaceTarget(message.scope_type);
  const startRef = useRef<HTMLInputElement>(null);
  const endRef = useRef<HTMLInputElement>(null);
  const problems = messageProblems(draft);

  const problemText: Record<MessageProblem, string> = {
    message_required: t("operational_messages_error_message_required"),
    message_too_long: t("operational_messages_error_message_too_long", {
      max: String(MESSAGE_MAX_LENGTH)
    }),
    start_required: t("operational_messages_error_start_required"),
    end_required: t("operational_messages_error_end_required"),
    end_before_start: t("operational_messages_error_end_before_start"),
    model_required: t("operational_messages_error_model_required"),
    assistant_required: t("operational_messages_error_assistant_required")
  };
  const status = (problem: MessageProblem | undefined) =>
    submitted && problem ? { type: "error" as const, message: problemText[problem] } : undefined;
  const update = (patch: Partial<MessageDraft>) =>
    setDraft((current) => ({ ...current, ...patch }));

  /**
   * A new target. A new message's public choice follows it (on for an
   * assistant); an edited one keeps what was stored. A model or assistant
   * picked earlier stays picked when the same kind is chosen again.
   */
  function changeTarget(scopeType: OperationalMessageScope) {
    setDraft((current) => ({
      ...current,
      scopeType,
      scopeId:
        scopeType === "space" && context.kind === "space"
          ? context.spaceId
          : current.scopeType === "space"
            ? undefined
            : current.scopeId,
      showInPublic: message ? current.showInPublic : publicByDefault(scopeType)
    }));
  }

  const save = useMutation({
    mutationFn: (body: OperationalMessageWrite) => saveMessage(context, message, body),
    onMutate: () => onPendingChange(true),
    onSettled: () => onPendingChange(false),
    onSuccess: () => {
      // The list and every banner, the administrator's own included.
      void queryClient.invalidateQueries({ queryKey: OPERATIONAL_MESSAGES_KEY });
      const text = message ? t("operational_messages_saved") : t("operational_messages_created");
      announce(text);
      toast.success(text);
      onSaved();
    },
    onError: (error) => toastApiError(error, t)
  });

  function submit(event: React.SubmitEvent<HTMLFormElement>) {
    event.preventDefault();
    if (save.isPending) return;
    const first = problems.message
      ? messageRef.current
      : problems.target
        ? targetRef.current
        : problems.start
          ? startRef.current
          : problems.end
            ? endRef.current
            : null;
    if (first) {
      revealProblems(() => setSubmitted(true), first);
      return;
    }
    save.mutate(messageBody(draft));
  }

  return (
    <form id={formId} onSubmit={submit} noValidate className="flex flex-col gap-4">
      <TextArea
        ref={messageRef}
        label={t("operational_messages_col_message")}
        value={draft.message}
        onChange={(text) => update({ message: text })}
        isRequired
        rows={4}
        maxLength={MESSAGE_MAX_LENGTH}
        htmlName="message"
        status={status(problems.message)}
        statusVariant="detached"
        width="100%"
      />
      <RadioList
        label={t("operational_messages_col_severity")}
        value={draft.severity}
        onChange={(severity) => update({ severity: severity as OperationalMessageSeverity })}
        orientation="horizontal"
        htmlName="severity"
      >
        <RadioListItem value="info" label={t("operational_messages_severity_info")} />
        <RadioListItem value="warning" label={t("operational_messages_severity_warning")} />
      </RadioList>
      {targetLocked ? (
        <TextInput
          label={t("operational_messages_target_label")}
          description={t("operational_messages_target_locked_hint")}
          value={message ? targetLabel(t, message) : ""}
          isReadOnly
          width="100%"
        />
      ) : (
        <div className="flex flex-col gap-3">
          <RadioList
            label={t("operational_messages_target_label")}
            value={draft.scopeType}
            onChange={(scopeType) => changeTarget(scopeType as OperationalMessageScope)}
            htmlName="scope_type"
          >
            {context.kind === "admin" ? (
              <>
                <RadioListItem
                  value="organisation"
                  label={t("operational_messages_target_option_organisation")}
                />
                <RadioListItem
                  value="model"
                  label={t("operational_messages_target_option_model")}
                />
              </>
            ) : (
              <>
                <RadioListItem
                  value="space"
                  label={t("operational_messages_target_option_space")}
                />
                <RadioListItem
                  value="assistant"
                  label={t("operational_messages_target_option_assistant")}
                />
              </>
            )}
          </RadioList>
          {draft.scopeType === "model" && (
            <Selector
              ref={targetRef}
              label={t("operational_messages_model_label")}
              options={(models.data?.completion_models ?? []).map((model) => ({
                value: model.id,
                label: model.nickname ?? model.name
              }))}
              value={draft.scopeId}
              onChange={(scopeId) => update({ scopeId })}
              isRequired
              isLoading={models.isPending}
              hasSearch
              htmlName="scope_id"
              status={status(problems.target)}
              statusVariant="detached"
              width="100%"
            />
          )}
          {draft.scopeType === "assistant" && context.kind === "space" && (
            <Selector
              ref={targetRef}
              label={t("operational_messages_assistant_label")}
              options={context.assistants.map((assistant) => ({
                value: assistant.id,
                label: assistant.name
              }))}
              value={draft.scopeId}
              onChange={(scopeId) => update({ scopeId })}
              isRequired
              hasSearch
              htmlName="scope_id"
              status={status(problems.target)}
              statusVariant="detached"
              width="100%"
            />
          )}
        </div>
      )}
      <Switch
        label={t("operational_messages_show_in_public")}
        description={t("operational_messages_show_in_public_hint")}
        value={draft.showInPublic}
        onChange={(showInPublic) => update({ showInPublic })}
        htmlName="show_in_public"
      />
      {/* adaptive-bottom-sheet: the browser pickers' engine probe injects a
          <style> the production CSP blocks (AGENTS.md → CSP). */}
      <DateTimeInput
        ref={startRef}
        label={t("operational_messages_col_start")}
        description={t("operational_messages_times_hint")}
        value={draft.start as ISODateTimeString | undefined}
        onChange={(start) => update({ start })}
        isRequired
        hourFormat={hourFormat}
        weekStartsOn="mon"
        presentation="adaptive-bottom-sheet"
        status={status(problems.start)}
        width="100%"
      />
      <div className="flex flex-col gap-3">
        <DateTimeInput
          ref={endRef}
          label={t("operational_messages_col_end")}
          description={t("operational_messages_times_hint")}
          value={draft.noEnd ? undefined : (draft.end as ISODateTimeString | undefined)}
          onChange={(end) => update({ end })}
          isRequired={!draft.noEnd}
          isDisabled={draft.noEnd}
          hourFormat={hourFormat}
          weekStartsOn="mon"
          presentation="adaptive-bottom-sheet"
          status={draft.noEnd ? undefined : status(problems.end)}
          width="100%"
        />
        <Switch
          label={t("operational_messages_no_end")}
          description={t("operational_messages_no_end_hint")}
          value={draft.noEnd}
          onChange={(noEnd) => update(noEnd ? { noEnd, end: undefined } : { noEnd })}
          htmlName="no_end"
        />
      </div>
    </form>
  );
}

/**
 * Create or edit an operational message in a dialog. The form mounts fresh
 * each time the dialog opens, so a new message starts now and a reopened
 * dialog never shows a stale draft.
 */
export function MessageDialog({
  message,
  context,
  defaultTarget,
  open,
  onOpenChange
}: {
  /** The message to edit; null creates a new one. */
  message: OperationalMessage | null;
  context: MessageContext;
  /** Where a new message points at first. */
  defaultTarget: DraftTarget;
  open: boolean;
  onOpenChange: (open: boolean) => void;
}) {
  const t = useTranslations();
  const formId = useId();
  const [pending, setPending] = useState(false);
  // Opened from a row menu, whose item is gone by the time the dialog is up:
  // focus goes back to the menu button.
  const noTrigger = useRef<HTMLElement | null>(null);
  useReturnFocus(open, noTrigger);

  function requestOpenChange(next: boolean) {
    if (!next && pending) return;
    onOpenChange(next);
  }

  const title = message
    ? t("operational_messages_edit_title")
    : t("operational_messages_create_title");

  return (
    <Dialog isOpen={open} onOpenChange={requestOpenChange} purpose="form" width={640}>
      <Layout
        height="auto"
        header={<DialogHeader title={title} onOpenChange={requestOpenChange} />}
        content={
          open ? (
            <LayoutContent>
              <MessageForm
                key={message?.id ?? "new"}
                formId={formId}
                message={message}
                context={context}
                defaultTarget={defaultTarget}
                onSaved={() => onOpenChange(false)}
                onPendingChange={setPending}
              />
            </LayoutContent>
          ) : null
        }
        footer={
          open ? (
            <LayoutFooter>
              <div className="flex flex-wrap items-center justify-end gap-2">
                <Button
                  label={t("cancel")}
                  isDisabled={pending}
                  onClick={() => requestOpenChange(false)}
                />
                <Button
                  type="submit"
                  form={formId}
                  variant="primary"
                  label={t("save")}
                  // Busy, it stays enabled (aria-busy) and keeps focus; a
                  // second press is ignored by the form.
                  isLoading={pending}
                  isInterruptible
                />
              </div>
            </LayoutFooter>
          ) : null
        }
      />
    </Dialog>
  );
}
