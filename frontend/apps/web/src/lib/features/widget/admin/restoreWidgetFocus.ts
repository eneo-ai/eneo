import { tick } from "svelte";

const usable = (element: HTMLElement | null): element is HTMLElement =>
  !!element?.isConnected && !element.matches(":disabled");

export async function restoreWidgetFocus(
  button: HTMLElement | null,
  fallback: () => HTMLElement | null | undefined
) {
  await tick();
  const active = document.activeElement;
  // Focus the user has moved on stays where it is. Focus still on a button
  // the action left disabled is not: browsers drop it, or strand it there.
  if (active && active !== document.body && !active.matches(":disabled")) return;
  (usable(button) ? button : fallback())?.focus();
}
