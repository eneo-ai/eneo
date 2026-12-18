<script lang="ts">
  import type { Widget } from "@eneo/eneo-js";
  import { Page } from "$lib/components/layout";
  import { Button } from "$lib/components/ui/button/index.js";
  import * as Card from "$lib/components/ui/card/index.js";
  import * as Field from "$lib/components/ui/field/index.js";
  import { Input } from "$lib/components/ui/input/index.js";
  import { toastError } from "$lib/core/errors";
  import { createAsyncState } from "$lib/core/helpers/createAsyncState.svelte";
  import { getSpacesManager } from "$lib/features/spaces/SpacesManager.js";
  import TemplatePicker from "$lib/features/widget/admin/TemplatePicker.svelte";
  import WidgetEditor from "$lib/features/widget/admin/WidgetEditor.svelte";
  import { resolve } from "$app/paths";
  import { m } from "$lib/paraglide/messages";
  import { onDestroy, tick, untrack } from "svelte";
  import type { PageData } from "./$types";

  let { data }: { data: PageData } = $props();

  const {
    state: { currentSpace }
  } = getSpacesManager();

  let widget = $state<Widget | null>(untrack(() => data.widget));
  // Widgets need a space the organisation governs: not the organisation
  // space (visitors could not read its assistants) and not a personal one.
  const unsupportedSpace = $derived(
    data.currentSpace.organization
      ? m.widget_admin_blocker_organization_space_unsupported()
      : data.currentSpace.personal
        ? m.widget_admin_blocker_personal_space_unsupported()
        : null
  );
  let name = $state(untrack(() => data.assistant.name));
  // Widgets follow a template's published release, so drafts are not offered.
  const templates = $derived(data.templates.filter((t) => t.published_at != null));
  let templateId = $state(untrack(() => templates.find((t) => t.is_default)?.id ?? ""));

  // The archive dialog's trigger goes with the editor, so the focus it would
  // return there moves to the note saying what happened.
  let archived = $state(false);
  let archivedNote = $state<HTMLElement | null>(null);
  // A route visit owns its pending actions, including when history returns
  // to the same assistant after visiting another one.
  let owner = $state.raw(untrack(routeOwner));
  let destroyed = false;
  onDestroy(() => {
    destroyed = true;
  });

  // An unavailable direct link and the create page both have no loaded widget.
  function routeOwner() {
    return {
      assistantId: data.assistant.id,
      widgetId: data.widget?.id,
      selected: data.selectedWidgetId
    };
  }

  function matchesRoute(candidate: typeof owner) {
    return (
      candidate.assistantId === data.assistant.id &&
      candidate.widgetId === data.widget?.id &&
      candidate.selected === data.selectedWidgetId
    );
  }

  $effect.pre(() => {
    if (matchesRoute(owner)) return;
    untrack(() => {
      owner = routeOwner();
      widget = data.widget;
      name = data.assistant.name;
      templateId = templates.find((t) => t.is_default)?.id ?? "";
      archived = false;
    });
  });

  function isCurrent(candidate: typeof owner) {
    return !destroyed && candidate === owner && matchesRoute(candidate);
  }

  const onReloaded = $derived.by(() => {
    const current = owner;
    return (saved: Widget) => {
      if (!isCurrent(current) || saved.id !== widget?.id) return;
      if (saved.status === "archived") void onArchived();
      else widget = saved;
    };
  });

  const onArchived = $derived.by(() => {
    const current = owner;
    return async () => {
      if (!isCurrent(current)) return;
      widget = null;
      archived = true;
      await tick();
      if (isCurrent(current)) archivedNote?.focus();
    };
  });

  const create = $derived.by(() => {
    const current = owner;
    return createAsyncState(async () => {
      try {
        const created = await data.eneo.widgets.create({
          spaceId: data.currentSpace.id,
          target_id: data.assistant.id,
          name: name.trim() || data.assistant.name,
          language: "auto",
          template_id: templateId || null
        });
        if (isCurrent(current)) {
          widget = created;
          archived = false;
        }
      } catch (error) {
        if (isCurrent(current)) toastError(error, m.widget_admin_could_not_create());
      }
    });
  });
</script>

<svelte:head>
  <title>Eneo.ai – {data.assistant.name} – {m.widget_admin_title()}</title>
</svelte:head>

<Page.Root>
  <Page.Header>
    <Page.Title
      parent={{
        title: data.assistant.name,
        href: `/spaces/${$currentSpace.routeId}/assistants/${data.assistant.id}/edit`
      }}
      title={m.widget_admin_title()}
    ></Page.Title>
  </Page.Header>

  <Page.Main>
    <div class="mx-auto flex w-full max-w-[1400px] flex-col gap-6 p-4">
      {#if data.choices?.length}
        <Card.Root class="mx-auto w-full max-w-3xl">
          <Card.Header
            ><Card.Title><h2>{m.widget_admin_choose_widget()}</h2></Card.Title></Card.Header
          >
          <Card.Content>
            <ul class="flex flex-col gap-2">
              {#each data.choices as choice (choice.id)}
                <li>
                  <a
                    class="text-accent-default inline-block py-2 underline"
                    href={resolve(
                      `/spaces/${$currentSpace.routeId}/assistants/${data.assistant.id}/widget?widget=${choice.id}`
                    )}
                  >
                    {choice.name} · {choice.status === "active"
                      ? m.widget_admin_status_active()
                      : choice.status === "paused_by_admin"
                        ? m.widget_admin_status_paused_by_admin()
                        : choice.status === "paused"
                          ? m.widget_admin_status_paused()
                          : m.widget_admin_status_draft()} · {choice.public_id}
                  </a>
                </li>
              {/each}
            </ul>
          </Card.Content>
        </Card.Root>
      {:else if widget}
        {#key widget}
          <WidgetEditor
            {widget}
            assistant={data.assistant}
            eneo={data.eneo}
            isAdmin={data.isAdmin}
            policy={data.policy}
            release={data.release}
            {templates}
            {onReloaded}
            {onArchived}
          />
        {/key}
      {:else}
        {#if archived}
          <p
            bind:this={archivedNote}
            tabindex="-1"
            class="bg-secondary mx-auto w-full max-w-3xl rounded-lg px-4 py-3 text-sm"
          >
            {m.widget_admin_archived_note()}
          </p>
        {/if}
        {#if data.selectedWidgetId !== null && data.selectedWidgetId !== undefined}
          <a
            class="text-accent-default mx-auto inline-block py-2 underline"
            href={resolve(
              `/spaces/${$currentSpace.routeId}/assistants/${data.assistant.id}/widget`
            )}>{archived ? m.widget_admin_title() : m.widget_admin_widget_missing()}</a
          >
        {:else}
          <Card.Root class="mx-auto w-full max-w-3xl">
            <Card.Header>
              <Card.Title
                ><h2>
                  {unsupportedSpace ? m.widget_admin_title() : m.widget_admin_create_title()}
                </h2></Card.Title
              >
              <Card.Description
                >{unsupportedSpace ?? m.widget_admin_create_description()}</Card.Description
              >
            </Card.Header>
            {#if !unsupportedSpace}
              <Card.Content>
                <form
                  class="flex flex-col gap-6"
                  onsubmit={(event) => {
                    event.preventDefault();
                    void create();
                  }}
                >
                  <Field.Field>
                    <Field.Label for="widget-create-name">{m.name()}</Field.Label>
                    <Input
                      id="widget-create-name"
                      maxlength={100}
                      required
                      bind:value={name}
                      aria-describedby="widget-create-name-help"
                    />
                    <Field.Description id="widget-create-name-help"
                      >{m.widget_admin_name_description()}</Field.Description
                    >
                  </Field.Field>
                  {#if templates.length > 0}
                    <Field.Field>
                      <Field.Title>{m.widget_admin_template()}</Field.Title>
                      <Field.Description>{m.widget_admin_template_create_help()}</Field.Description>
                      <TemplatePicker
                        {templates}
                        bind:value={templateId}
                        includeNone
                        legend={m.widget_admin_template()}
                        id="widget-create-template"
                      />
                    </Field.Field>
                  {/if}
                  <div>
                    <Button type="submit" disabled={create.isLoading}
                      >{m.widget_admin_create()}</Button
                    >
                  </div>
                </form>
              </Card.Content>
            {/if}
          </Card.Root>
        {/if}
      {/if}
    </div>
  </Page.Main>
</Page.Root>
