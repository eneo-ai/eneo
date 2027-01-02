import { useState } from "react";
import type { InputField } from "../apps";

const kinds = (fields: InputField[]) => fields.map((field) => field.type).join();

/**
 * The input fields to show. An editor can give an app another kind of input
 * while someone has its page open. Changing the control at once would throw
 * away a recording, which exists nowhere else, and hide a file or a text that
 * the next run would still send. So the fields stay as they were (`outdated`)
 * for as long as the person `holds` something in them, and then follow the app.
 */
export function useHeldFields(current: InputField[], holds: boolean) {
  const [held, setHeld] = useState(current);
  const outdated = holds && kinds(held) !== kinds(current);
  if (held !== current && !outdated) setHeld(current);
  return { fields: outdated ? held : current, outdated };
}
