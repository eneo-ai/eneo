import {
  NumberInput as AstryxNumberInput,
  type NumberInputProps as AstryxNumberInputProps
} from "@astryxdesign/core/NumberInput";
import { useFormatter, useTranslations } from "use-intl";
import { useState } from "react";

export type NumberInputProps = AstryxNumberInputProps;

/**
 * Astryx NumberInput that keeps a number outside `min` and `max` in the field
 * and says which numbers it takes. Astryx itself commits the nearest bound, so
 * a mistyped limit was saved as another number than the one on screen. Lint
 * sends every NumberInput import here.
 *
 * While the field rejects its text, `value` is the last committed number: a
 * form learns of the rejection from `onEntryErrorChange`.
 */
export function NumberInput({ onEntryErrorChange, status, ...props }: NumberInputProps) {
  const t = useTranslations();
  const format = useFormatter();
  const [isRejected, setIsRejected] = useState(false);
  const { min, max, isIntegerOnly } = props;

  let range: string | undefined;
  if (min != null && max != null) {
    range = t(isIntegerOnly ? "form_problem_whole_number_between" : "form_problem_number_between", {
      min: format.number(min),
      max: format.number(max)
    });
  } else if (min != null && isIntegerOnly) {
    range = t("form_problem_whole_number_from", { min: format.number(min) });
  }

  return (
    <AstryxNumberInput
      outOfRange="reject"
      {...props}
      status={isRejected && range ? { type: "error", message: range } : status}
      onEntryErrorChange={(error) => {
        setIsRejected(error !== null);
        onEntryErrorChange?.(error);
      }}
    />
  );
}
