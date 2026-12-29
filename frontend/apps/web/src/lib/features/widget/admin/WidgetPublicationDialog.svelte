<script lang="ts">
  import type { Snippet } from "svelte";
  import * as AlertDialog from "$lib/components/ui/alert-dialog/index.js";
  import { m } from "$lib/paraglide/messages";

  type Props = {
    open: boolean;
    title: string;
    description: string;
    confirmLabel: string;
    loading: boolean;
    close: () => void;
    confirm: () => void;
    focusAfterClose?: () => HTMLElement | null;
    children?: Snippet;
    destructive?: boolean;
  };
  let {
    open,
    title,
    description,
    confirmLabel,
    loading,
    close,
    confirm,
    focusAfterClose,
    children,
    destructive = false
  }: Props = $props();
</script>

<AlertDialog.Root
  {open}
  onOpenChange={(next) => {
    if (!next && !loading) close();
  }}
>
  <AlertDialog.Content
    class="max-h-[90dvh] w-[calc(100%-2rem)] min-w-0 grid-cols-[minmax(0,1fr)] overflow-y-auto wrap-anywhere focus-visible:outline-2 focus-visible:-outline-offset-2 forced-colors:border data-[size=default]:max-w-2xl data-[size=default]:sm:max-w-2xl"
    escapeKeydownBehavior={loading ? "ignore" : "close"}
    onCloseAutoFocus={(event) => {
      const target = focusAfterClose?.();
      if (target?.isConnected) {
        event.preventDefault();
        target.focus();
      }
    }}
  >
    <AlertDialog.Header class="place-items-start text-left">
      <AlertDialog.Title>{title}</AlertDialog.Title>
      <AlertDialog.Description>{description}</AlertDialog.Description>
    </AlertDialog.Header>
    {@render children?.()}
    <AlertDialog.Footer>
      <AlertDialog.Cancel disabled={loading}>{m.cancel()}</AlertDialog.Cancel>
      <AlertDialog.Action
        aria-busy={loading}
        aria-disabled={loading}
        class={[
          "aria-busy:cursor-wait aria-disabled:opacity-50",
          destructive && "bg-negative-default text-on-fill"
        ]}
        onclick={(event) => {
          event.preventDefault();
          if (!loading) confirm();
        }}>{confirmLabel}</AlertDialog.Action
      >
    </AlertDialog.Footer>
  </AlertDialog.Content>
</AlertDialog.Root>
