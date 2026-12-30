import {
  NumberInput as AstryxNumberInput,
  type NumberInputEntryError,
  type NumberInputProps as AstryxNumberInputProps
} from "@astryxdesign/core/NumberInput";
import { useFormatter, useTranslations } from "use-intl";
import { useState } from "react";

export type NumberInputProps = AstryxNumberInputProps;

/**
 * Astryx NumberInput that saves the number on screen or none: one outside `min`
 * and `max` stays in the field, with a message that says what it takes, where
 * Astryx itself commits the nearest bound. The wheel does not change it, since
 * it is also what scrolls a page that saves by itself. Lint sends every
 * NumberInput import here.
 *
 * While the field rejects its text, `value` is the last committed number: a
 * form learns of the rejection from `onEntryErrorChange`. It lasts until the
 * person confirms a number, also when a new range allows the one it refused.
 */
export function NumberInput({ onEntryErrorChange, status, ...props }: NumberInputProps) {
  const t = useTranslations();
  const format = useFormatter();
  const [rejection, setRejection] = useState<NumberInputEntryError | null>(null);
  const { min, max, isIntegerOnly } = props;

  const refused = rejection?.kind === "outOfRange" ? rejection.value : undefined;
  let message: string | undefined;
  if (refused !== undefined && refused >= (min ?? -Infinity) && refused <= (max ?? Infinity)) {
    message = t("form_problem_number_allowed_now");
  } else if (min != null && max != null) {
    message = t(
      isIntegerOnly ? "form_problem_whole_number_between" : "form_problem_number_between",
      {
        min: format.number(min),
        max: format.number(max)
      }
    );
  } else if (min != null && isIntegerOnly) {
    message = t("form_problem_whole_number_from", { min: format.number(min) });
  }

  return (
    <AstryxNumberInput
      outOfRange="reject"
      isWheelEnabled={false}
      {...props}
      status={rejection && message ? { type: "error", message } : status}
      onEntryErrorChange={(error) => {
        setRejection(error);
        onEntryErrorChange?.(error);
      }}
    />
  );
}
