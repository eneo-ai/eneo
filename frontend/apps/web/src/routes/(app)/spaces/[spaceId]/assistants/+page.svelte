<script lang="ts">
  import { Page } from "$lib/components/layout";
  import { getSpacesManager } from "$lib/features/spaces/SpacesManager";
  import { onMount } from "svelte";
  import AssistantsTable from "./AssistantsTable.svelte";
  import TemplateCreateHint from "$lib/features/templates/components/TemplateCreateHint.svelte";
  import { initTemplateController } from "$lib/features/templates/TemplateController";
  import { createAssistantTemplateAdapter } from "$lib/features/templates/TemplateAdapter";
  import CreateNew from "./CreateNew.svelte";
  import { m } from "$lib/paraglide/messages";

  export let data;

  const {
    state: { currentSpace },
    refreshCurrentSpace
  } = getSpacesManager();

  initTemplateController({
    adapter: createAssistantTemplateAdapter({
      eneo: data.eneo,
      currentSpaceId: $currentSpace.id
    }),
    allTemplates: data.allTemplates
  });

  onMount(() => {
    refreshCurrentSpace();
  });
</script>

<svelte:head>
  <title
    >Eneo.ai – {$currentSpace.personal ? m.personal() : $currentSpace.name} – {m.assistants()}</title
  >
</svelte:head>

<Page.Root>
  <Page.Header>
    <Page.Title title={m.assistants()}></Page.Title>
    <!--
      Assistants and group chats have their own create permissions: the control shows when
      either may be created, and CreateNew offers only the actions the person may take
    -->
    {#if $currentSpace.hasPermission("create", "assistant") || $currentSpace.hasPermission("create", "group_chat")}
      <CreateNew {data}></CreateNew>
    {/if}
  </Page.Header>

  <Page.Main>
    {#if $currentSpace.applications.assistants.length < 1 && data.settings.using_templates && $currentSpace.hasPermission("create", "assistant")}
      <TemplateCreateHint kind="assistant" />
    {:else}
      <AssistantsTable items={$currentSpace.applications.chat}></AssistantsTable>
    {/if}
  </Page.Main>
</Page.Root>
