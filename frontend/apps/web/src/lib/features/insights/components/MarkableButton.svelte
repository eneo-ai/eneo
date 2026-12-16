<!--
    @component
    A button whose text can be marked and copied, alone or across table rows. Safari never starts a
    selection in a `<button>`, whatever its CSS says, so the text is a label on top of an empty
    button: it names the button, and a click on it clicks the button.
-->

<script lang="ts">
  import { Button, type ButtonProps } from "$lib/components/ui/button/index.js";
  import { cn } from "$lib/utils.js";

  type Props = Omit<ButtonProps, "children" | "class" | "href"> & {
    text: string;
    class?: string;
    /** Classes for the text, which also carries the button's padding. */
    textClass?: string;
  };

  const uid = $props.id();
  let { text, id = uid, class: className, textClass, ...buttonProps }: Props = $props();

  let pressedAt = { x: 0, y: 0 };

  /** Marking text with the mouse ends in a click on the label: keep the text marked, press nothing. */
  function ignoreDrag(event: MouseEvent) {
    const distance = Math.hypot(event.clientX - pressedAt.x, event.clientY - pressedAt.y);
    if (distance > 4 && getSelection()?.isCollapsed === false) event.preventDefault();
  }
</script>

<div class={cn("relative flex max-w-full min-w-0", className)}>
  <Button {...buttonProps} {id} variant="ghost" class="absolute inset-0 h-auto p-0" />
  <!-- The button takes the keyboard -->
  <!-- svelte-ignore a11y_click_events_have_key_events, a11y_no_noninteractive_element_interactions -->
  <label
    for={id}
    onpointerdown={(event) => (pressedAt = { x: event.clientX, y: event.clientY })}
    onclick={ignoreDrag}
    class={cn(
      "relative min-w-0 border border-transparent px-2.5 text-sm font-medium select-text",
      textClass
    )}
  >
    {text}
  </label>
</div>
