import { Button } from "@astryxdesign/core/Button";
import { useTranslations } from "use-intl";
import { Textarea } from "@/components/ui/textarea";

/** Free-text input for a `text-field` app input. */
export function TextInput({
  value,
  description,
  blocked,
  onChange
}: {
  value: string;
  description?: string | null;
  blocked: boolean;
  onChange: (value: string) => void;
}) {
  const t = useTranslations();
  if (blocked && !value) return null;
  return (
    <div className="flex w-full max-w-[80ch] min-w-0 flex-col items-center gap-3">
      <Textarea
        aria-label={t("enter_your_question_here")}
        value={value}
        rows={4}
        readOnly={blocked}
        placeholder={description || t("enter_text_here")}
        className="bg-background phone:rounded-lg phone:px-3 max-h-[40dvh] resize-none rounded-2xl px-6 py-3 text-base shadow-sm"
        onChange={(event) => onChange(event.target.value)}
      />
      {blocked && <Button variant="ghost" label={t("clear")} onClick={() => onChange("")} />}
    </div>
  );
}
