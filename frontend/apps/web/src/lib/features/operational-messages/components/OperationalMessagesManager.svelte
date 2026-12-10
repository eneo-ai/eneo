<!--
    Copyright (c) 2026 Sundsvalls Kommun
-->

<script lang="ts">
  import { dialogLayout } from "$lib/components/dialogLayout.js";
  import { Badge } from "$lib/components/ui/badge/index.js";
  import { Button } from "$lib/components/ui/button/index.js";
  import * as Card from "$lib/components/ui/card/index.js";
  import * as Dialog from "$lib/components/ui/dialog/index.js";
  import * as Table from "$lib/components/ui/table/index.js";
  import * as Tabs from "$lib/components/ui/tabs/index.js";
  import { getErrorMessage } from "$lib/core/errors";
  import { m } from "$lib/paraglide/messages";
  import Pencil from "@lucide/svelte/icons/pencil";
  import Plus from "@lucide/svelte/icons/plus";
  import Trash2 from "@lucide/svelte/icons/trash-2";
  import {
    formatMessageTime,
    severityLabel,
    statusLabel,
    targetLabel,
    type MessageTargets,
    type OperationalMessageAdmin,
    type OperationalMessageScope,
    type OperationalMessageWrite
  } from "../operationalMessageForm";
  import OperationalMessageForm from "./OperationalMessageForm.svelte";

  type Props = {
    messages: OperationalMessageAdmin[];
    targets: MessageTargets;
    /** Split the list in two tabs: the whole organisation, and targeted messages. */
    splitByReach?: boolean;
    emptyTitle: string;
    emptyDescription: string;
    /** Create a message, or replace the one with `id`. */
    save: (payload: OperationalMessageWrite, id: string | null) => Promise<void>;
    remove: (id: string) => Promise<void>;
  };

  const {
    messages,
    targets,
    splitByReach = false,
    emptyTitle,
    emptyDescription,
    save,
    remove
  }: Props = $props();

  type Tab = "organisation" | "targeted";
  let tab = $state<Tab>("organisation");

  const organisationMessages = $derived(
    messages.filter((item) => item.scope_type === "organisation")
  );
  const targetedMessages = $derived(messages.filter((item) => item.scope_type !== "organisation"));

  /** A new message from the targeted tab starts out targeting a model. */
  const defaultScope = $derived<OperationalMessageScope | undefined>(
    splitByReach && tab === "targeted" ? "model" : undefined
  );

  function activeCount(items: OperationalMessageAdmin[]) {
    return items.filter((item) => item.status === "active").length;
  }

  /** The form dialog: `null` closed, `"new"` creating, or the message being edited. */
  let editing = $state<OperationalMessageAdmin | "new" | null>(null);
  let confirmDelete = $state<OperationalMessageAdmin | null>(null);
  let deleteError = $state<string | null>(null);
  let isDeleting = $state(false);

  async function submit(payload: OperationalMessageWrite) {
    await save(payload, editing && editing !== "new" ? editing.id : null);
    editing = null;
  }

  async function performDelete() {
    if (!confirmDelete) return;
    isDeleting = true;
    deleteError = null;
    try {
      await remove(confirmDelete.id);
      confirmDelete = null;
    } catch (error) {
      deleteError = getErrorMessage(error, m.operational_messages_delete_error());
    } finally {
      isDeleting = false;
    }
  }

  function statusClass(status: OperationalMessageAdmin["status"]) {
    switch (status) {
      case "active":
        return "border-positive-default bg-positive-dimmer text-positive-stronger";
      case "scheduled":
        return "border-accent-default bg-accent-dimmer text-accent-stronger";
      case "ended":
        return "";
    }
  }
</script>

{#snippet createButton()}
  <Button onclick={() => (editing = "new")} size="sm">
    <Plus class="mr-2 h-4 w-4" />
    {m.operational_messages_create()}
  </Button>
{/snippet}

{#snippet list(shown: OperationalMessageAdmin[], showTarget: boolean)}
  {#if shown.length === 0}
    <div
      class="border-default bg-secondary/30 flex flex-col items-center justify-center rounded-xl border-2 border-dashed px-8 py-16"
    >
      <h2 class="text-default mb-2 text-lg font-medium">{emptyTitle}</h2>
      <p class="text-muted mb-6 max-w-sm text-center text-sm">{emptyDescription}</p>
      {@render createButton()}
    </div>
  {:else}
    <Card.Root>
      <Table.Root>
        <Table.Header>
          <Table.Row>
            <Table.Head>{m.operational_messages_col_message()}</Table.Head>
            {#if showTarget}
              <Table.Head>{m.operational_messages_col_target()}</Table.Head>
            {/if}
            <Table.Head>{m.operational_messages_col_severity()}</Table.Head>
            <Table.Head>{m.operational_messages_col_start()}</Table.Head>
            <Table.Head>{m.operational_messages_col_end()}</Table.Head>
            <Table.Head>{m.status()}</Table.Head>
            {#if splitByReach && showTarget}
              <Table.Head>{m.operational_messages_col_created_by()}</Table.Head>
            {/if}
            <Table.Head class="w-24 text-right">{m.actions()}</Table.Head>
          </Table.Row>
        </Table.Header>
        <Table.Body>
          {#each shown as item (item.id)}
            <Table.Row>
              <Table.Cell class="max-w-md min-w-48 align-top whitespace-normal">
                <span class="line-clamp-3 break-words">{item.message}</span>
              </Table.Cell>
              {#if showTarget}
                <Table.Cell class="align-top text-sm whitespace-normal">
                  {targetLabel(item)}
                </Table.Cell>
              {/if}
              <Table.Cell class="align-top">
                <Badge
                  variant="outline"
                  class={item.severity === "warning"
                    ? "border-warning-default bg-warning-dimmer text-warning-stronger"
                    : ""}
                >
                  {severityLabel(item.severity)}
                </Badge>
              </Table.Cell>
              <Table.Cell class="text-muted align-top text-sm">
                <time datetime={item.starts_at}>{formatMessageTime(item.starts_at)}</time>
              </Table.Cell>
              <Table.Cell class="text-muted align-top text-sm">
                {#if item.ends_at}
                  <time datetime={item.ends_at}>{formatMessageTime(item.ends_at)}</time>
                {:else}
                  {m.operational_messages_no_end()}
                {/if}
              </Table.Cell>
              <Table.Cell class="align-top">
                <Badge variant="outline" class={statusClass(item.status)}>
                  {statusLabel(item.status)}
                </Badge>
              </Table.Cell>
              {#if splitByReach && showTarget}
                <Table.Cell class="text-muted align-top text-sm break-all">
                  {item.created_by ?? "–"}
                </Table.Cell>
              {/if}
              <Table.Cell class="text-right align-top">
                <div class="flex justify-end gap-1">
                  <Button
                    variant="ghost"
                    size="icon-sm"
                    title={m.edit()}
                    aria-label={m.operational_messages_edit_label({ message: item.message })}
                    onclick={() => (editing = item)}
                  >
                    <Pencil class="h-4 w-4" />
                  </Button>
                  <Button
                    variant="ghost"
                    size="icon-sm"
                    title={m.delete()}
                    aria-label={m.operational_messages_delete_label({ message: item.message })}
                    onclick={() => (confirmDelete = item)}
                  >
                    <Trash2 class="h-4 w-4" />
                  </Button>
                </div>
              </Table.Cell>
            </Table.Row>
          {/each}
        </Table.Body>
      </Table.Root>
    </Card.Root>
  {/if}
{/snippet}

{#if splitByReach}
  <Tabs.Root value={tab} onValueChange={(value) => (tab = value as Tab)}>
    <div class="mb-4 flex flex-wrap items-center justify-between gap-3">
      <Tabs.List>
        <Tabs.Trigger value="organisation">
          {m.operational_messages_tab_count({
            label: m.operational_messages_tab_organisation(),
            count: activeCount(organisationMessages)
          })}
        </Tabs.Trigger>
        <Tabs.Trigger value="targeted">
          {m.operational_messages_tab_count({
            label: m.operational_messages_tab_targeted(),
            count: activeCount(targetedMessages)
          })}
        </Tabs.Trigger>
      </Tabs.List>
      {#if (tab === "organisation" ? organisationMessages : targetedMessages).length > 0}
        {@render createButton()}
      {/if}
    </div>
    <Tabs.Content value="organisation">{@render list(organisationMessages, false)}</Tabs.Content>
    <Tabs.Content value="targeted">{@render list(targetedMessages, true)}</Tabs.Content>
  </Tabs.Root>
{:else}
  {#if messages.length > 0}
    <div class="mb-4 flex justify-end">{@render createButton()}</div>
  {/if}
  {@render list(messages, true)}
{/if}

<Dialog.Root
  open={editing !== null}
  onOpenChange={(open) => {
    if (!open) editing = null;
  }}
>
  <Dialog.Content class={dialogLayout.content("medium")} closeLabel={m.close()}>
    <Dialog.Header class={dialogLayout.header}>
      <Dialog.Title>
        {editing === "new"
          ? m.operational_messages_create_title()
          : m.operational_messages_edit_title()}
      </Dialog.Title>
      <Dialog.Description>{m.operational_messages_form_desc()}</Dialog.Description>
    </Dialog.Header>
    <div class={dialogLayout.body}>
      {#if editing !== null}
        {#key editing}
          <OperationalMessageForm
            initial={editing === "new" ? null : editing}
            {targets}
            {defaultScope}
            submitLabel={editing === "new" ? m.create() : m.save()}
            onSubmit={submit}
            onCancel={() => (editing = null)}
          />
        {/key}
      {/if}
    </div>
  </Dialog.Content>
</Dialog.Root>

<Dialog.Root
  open={confirmDelete !== null}
  onOpenChange={(open) => {
    if (!open) {
      confirmDelete = null;
      deleteError = null;
    }
  }}
>
  <Dialog.Content closeLabel={m.close()}>
    <Dialog.Header>
      <Dialog.Title>{m.operational_messages_delete_title()}</Dialog.Title>
      <Dialog.Description>{m.operational_messages_delete_desc()}</Dialog.Description>
    </Dialog.Header>
    {#if confirmDelete}
      <blockquote class="border-default text-secondary border-l-2 pl-3 text-sm break-words">
        {confirmDelete.message}
      </blockquote>
    {/if}
    {#if deleteError}
      <p class="text-destructive text-sm" role="alert">{deleteError}</p>
    {/if}
    <Dialog.Footer>
      <Button variant="outline" onclick={() => (confirmDelete = null)} disabled={isDeleting}>
        {m.cancel()}
      </Button>
      <Button variant="destructive" onclick={performDelete} disabled={isDeleting}>
        {isDeleting ? m.deleting() : m.delete()}
      </Button>
    </Dialog.Footer>
  </Dialog.Content>
</Dialog.Root>
