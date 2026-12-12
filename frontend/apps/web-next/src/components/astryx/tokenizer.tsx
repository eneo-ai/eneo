import { Tokenizer as AstryxTokenizer, type TokenizerProps } from "@astryxdesign/core/Tokenizer";
import type { SearchableItem } from "@astryxdesign/core/Typeahead";
import type { KeyboardAttributes } from "./typeahead";

/**
 * Astryx Tokenizer whose input takes a `KEYBOARD` preset, as Typeahead's
 * does. Lint sends every Tokenizer import here.
 *
 * It stays a field on every screen (`presentation="popover"`). Astryx's own
 * default swaps it for a button and a bottom sheet on a phone, where the
 * preset has no input to reach, `hasEntriesOnFocus` is not drawn and
 * `onChange` waits for the sheet's Save.
 */
export function Tokenizer<T extends SearchableItem>({
  enterKeyHint,
  inputMode,
  autoCapitalize,
  autoCorrect,
  spellCheck,
  presentation = "popover",
  ...props
}: TokenizerProps<T> & KeyboardAttributes) {
  const keyboard: object = { enterKeyHint, inputMode, autoCapitalize, autoCorrect, spellCheck };
  return <AstryxTokenizer {...keyboard} {...props} presentation={presentation} />;
}
