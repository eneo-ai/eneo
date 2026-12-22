import { Banner } from "@astryxdesign/core/Banner";
import { Button } from "@astryxdesign/core/Button";
import { Selector } from "@astryxdesign/core/Selector";
import { TextArea } from "@astryxdesign/core/TextArea";
import { type RefObject, useRef, useState } from "react";
import { useTranslations } from "use-intl";
import { runChoiceProps } from "./run-choices";
import { useCopy } from "@/lib/hooks/use-copy";
import { useFocusHandoff } from "../use-focus-handoff";

export type ReviewCopy = {
  id: string;
  version: number;
  order: number;
  attempt: number;
  label?: string;
  text: string;
};

function copyKey(item: ReviewCopy) {
  return `${item.id}:${item.version}`;
}

/** One preview even on a long run. A new copy must not replace the one being read. */
export function ReviewCopies({
  copies,
  headingRef
}: {
  copies: readonly ReviewCopy[];
  headingRef?: RefObject<HTMLHeadingElement | null>;
}) {
  const t = useTranslations();
  const { copy } = useCopy();
  const [selected, setSelected] = useState<string>();
  const current = copies.find((item) => copyKey(item) === selected) ?? copies[0];
  const key = current && copyKey(current);
  // Keep the fallback selected if a withheld copy becomes available again.
  if (selected !== key) setSelected(key);
  const multiple = copies.length > 1;
  const field = useRef<HTMLTextAreaElement>(null);
  const handoff = useFocusHandoff(`${key}:${multiple}`, () => field.current ?? headingRef?.current);
  if (!current) return null;

  function identify(item: ReviewCopy, label: string) {
    const step =
      item.attempt > 1
        ? t("flow_run_extras_call_step_attempt", { step: label, attempt: item.attempt })
        : label;
    return item.version > 1
      ? t("flow_runs_review_copy_version", { step, version: item.version })
      : step;
  }

  return (
    <div {...handoff}>
      <Banner
        status="warning"
        role="alert"
        title={
          multiple
            ? t("flow_runs_review_copies", { count: copies.length })
            : t("flow_runs_review_copy_only", { order: current.order })
        }
        description={t("flow_runs_review_copy_only_hint")}
        collapsible={false}
      >
        <div className="flex min-w-0 flex-col items-start gap-3">
          {multiple && (
            <Selector
              {...runChoiceProps(copies.length, t)}
              label={t("flow_runs_review_copy_select")}
              value={key}
              onChange={setSelected}
              width="100%"
              options={copies.map((item) => ({
                value: copyKey(item),
                label: identify(
                  item,
                  item.label
                    ? t("flow_runs_step_title", { order: item.order, label: item.label })
                    : t("flow_runs_step_title_unnamed", { order: item.order })
                )
              }))}
            />
          )}
          <TextArea
            key={key}
            ref={field}
            label={identify(current, t("flow_runs_review_local_copy", { order: current.order }))}
            value={current.text}
            rows={4}
            isReadOnly
            width="100%"
          />
          <Button
            key={`copy-${key}`}
            label={
              multiple
                ? identify(current, t("flow_runs_review_copy_step", { order: current.order }))
                : t("flow_runs_review_copy_draft")
            }
            onClick={() => void copy(current.text)}
          />
        </div>
      </Banner>
    </div>
  );
}
