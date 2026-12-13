import { Button } from "@astryxdesign/core/Button";
import { Popover } from "@astryxdesign/core/Popover";
import { Text } from "@astryxdesign/core/Text";
import { Token } from "@astryxdesign/core/Token";
import { Info, Workflow } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { useTranslations } from "use-intl";
import type { ComposerInsert } from "@/features/chat/chat-references";

// A tab restores draft text across languages. Use a stable marker only
// to block an unsafe mode switch. Collapse exact known instructions only.
export const hasSketchRequest = (text: string) => text.includes("[flow-sketch]");

// Keep the full instruction in the actual question so preflight, retries
// and history agree. Never mount a popover inside the editable text.
export function SketchInstructions({ request, sent = false }: { request: string; sent?: boolean }) {
  const t = useTranslations();
  return (
    <Popover
      placement="above"
      alignment="center"
      width={320}
      label={t("flows_chat_sketch_label")}
      closeButtonLabel={t("close")}
      content={
        <div className="max-h-[50dvh] overflow-auto text-sm break-words">
          {request && (
            <Text weight="semibold" display="block">
              {t("flows_chat_sketch_instructions")}
            </Text>
          )}
          {request}
          {!sent && (
            <Text display="block" className="mt-2" size="sm">
              {t("flows_chat_sketch_remove")}
            </Text>
          )}
        </div>
      }
    >
      <Button
        label={t(sent ? "flows_chat_sketch_label" : "flows_chat_sketch_info")}
        size="sm"
        variant={sent ? "secondary" : "ghost"}
        className="h-8 pointer-coarse:h-11"
        icon={sent ? <Info aria-hidden /> : undefined}
      />
    </Popover>
  );
}

export function SketchAction({
  composer,
  editing,
  locked,
  request,
  added,
  switchToAsk
}: {
  composer: ComposerInsert;
  editing: boolean;
  locked: boolean;
  request: string;
  added: boolean;
  switchToAsk: () => void;
}) {
  const t = useTranslations();
  const trigger = useRef<HTMLButtonElement>(null);
  const returnFocus = useRef(false);
  const [open, setOpen] = useState(false);
  useEffect(() => {
    // The edit popover and its trigger disappear after confirmation. Only
    // restore focus if the person did not move on while the request ran.
    if (locked || !returnFocus.current) return;
    returnFocus.current = false;
    if (document.activeElement === document.body) trigger.current?.focus();
  }, [locked, editing]);
  if (added && !editing) return <SketchInstructions request={request} />;
  const label = t("flows_chat_sketch_label");
  const insert = () => {
    composer.startLineAtEnd();
    composer.insertToken({
      value: request,
      render: () => (
        <Token
          label={label}
          size="sm"
          color="blue"
          icon={<Workflow aria-hidden className="size-3.5" />}
        />
      )
    });
  };
  const button = (
    <Button
      ref={trigger}
      label={t("flows_chat_sketch")}
      icon={<Workflow aria-hidden />}
      size="sm"
      className="phone:gap-1 phone:px-1 h-8 pointer-coarse:h-11"
      variant="ghost"
      isDisabled={locked}
      onClick={editing ? undefined : insert}
    />
  );
  if (!editing || locked) return button;
  // Switching permissions and inserting a request are separate actions.
  return (
    <Popover
      isOpen={open}
      onOpenChange={setOpen}
      placement="above"
      alignment="center"
      width={280}
      label={label}
      hasCloseButton={false}
      content={
        <div className="flex flex-col items-start gap-3">
          <Text size="sm">{t("flows_chat_sketch_hint")}</Text>
          <div className="flex flex-wrap gap-2">
            <Button
              size="sm"
              label={t("flows_chat_sketch_switch")}
              isDisabled={locked}
              onClick={() => {
                setOpen(false);
                returnFocus.current = true;
                switchToAsk();
              }}
            />
            <Button variant="ghost" size="sm" label={t("cancel")} onClick={() => setOpen(false)} />
          </div>
        </div>
      }
    >
      {button}
    </Popover>
  );
}
