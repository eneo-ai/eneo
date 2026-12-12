import {
  Dialog as AstryxDialog,
  type DialogProps as AstryxDialogProps
} from "@astryxdesign/core/Dialog";
import type { RefObject } from "react";
import { useReturnFocus } from "@/components/ui/dialog-focus";

export { DialogHeader } from "@astryxdesign/core/Dialog";

export type DialogProps = AstryxDialogProps & {
  /**
   * The control that opens the dialog, when the dialog's own component renders it: where focus
   * returns when nothing else says what opened the dialog.
   */
  triggerRef?: RefObject<HTMLElement | null>;
};

/**
 * Astryx Dialog with the app's focus return (src/components/ui/dialog-focus.ts): focus goes back
 * where Astryx cannot put it, and the page is told when the opener is gone, so its own target
 * takes focus instead of Astryx's stand-in. Lint sends every Dialog import here.
 */
export function Dialog({ triggerRef, ...props }: DialogProps) {
  useReturnFocus(props.isOpen, triggerRef);
  return <AstryxDialog {...props} />;
}
