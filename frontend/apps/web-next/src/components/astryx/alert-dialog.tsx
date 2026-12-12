import {
  AlertDialog as AstryxAlertDialog,
  type AlertDialogProps
} from "@astryxdesign/core/AlertDialog";
import { useReturnFocus } from "@/components/ui/dialog-focus";

/**
 * Astryx AlertDialog with the app's focus return, as `Dialog` in ./dialog.tsx has it. A
 * confirmation is the dialog that most often removes what opened it. Lint sends every
 * AlertDialog import here.
 */
export function AlertDialog(props: AlertDialogProps) {
  useReturnFocus(props.isOpen);
  return <AstryxAlertDialog {...props} />;
}
