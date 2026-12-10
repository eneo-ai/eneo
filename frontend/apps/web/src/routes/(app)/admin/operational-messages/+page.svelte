<!--
    Copyright (c) 2026 Sundsvalls Kommun
-->

<script lang="ts">
  import { invalidate } from "$app/navigation";
  import { Page } from "$lib/components/layout";
  import OperationalMessagesManager from "$lib/features/operational-messages/components/OperationalMessagesManager.svelte";
  import type { OperationalMessageWrite } from "$lib/features/operational-messages/operationalMessageForm";
  import { m } from "$lib/paraglide/messages";

  const { data } = $props();

  // The banners in the shell come from the app layout, which loads on "global:state".
  async function refresh() {
    await Promise.all([invalidate("admin:operational-messages"), invalidate("global:state")]);
  }

  async function save(payload: OperationalMessageWrite, id: string | null) {
    const body = { "application/json": payload };
    if (id) {
      await data.eneo.client.fetch("/api/v1/admin/operational-messages/{id}/", {
        method: "put",
        params: { path: { id } },
        requestBody: body
      });
    } else {
      await data.eneo.client.fetch("/api/v1/admin/operational-messages/", {
        method: "post",
        requestBody: body
      });
    }
    await refresh();
  }

  async function remove(id: string) {
    await data.eneo.client.fetch("/api/v1/admin/operational-messages/{id}/", {
      method: "delete",
      params: { path: { id } }
    });
    await refresh();
  }
</script>

<svelte:head>
  <title>Eneo.ai – {m.admin()} – {m.operational_messages()}</title>
</svelte:head>

<Page.Root>
  <Page.Header>
    <Page.Title title={m.operational_messages()} tour="operational-messages"></Page.Title>
  </Page.Header>
  <Page.Main>
    <div class="mx-auto w-full max-w-[1100px] px-6 py-6">
      <p class="text-secondary mb-6 max-w-2xl text-sm">
        {m.operational_messages_intro()}
      </p>
      <OperationalMessagesManager
        messages={data.messages}
        targets={{ kind: "admin", models: data.models }}
        splitByReach
        emptyTitle={m.operational_messages_empty_title()}
        emptyDescription={m.operational_messages_empty_desc()}
        {save}
        {remove}
      />
    </div>
  </Page.Main>
</Page.Root>
