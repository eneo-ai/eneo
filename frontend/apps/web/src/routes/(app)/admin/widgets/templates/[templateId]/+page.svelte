<!--
  Edit one widget template: the house style editors copy onto new widgets.
  Autosaved like the widget page; a static preview shows the result.
-->
<script lang="ts">
  import { resolve } from "$app/paths";
  import { Page } from "$lib/components/layout";
  import { restoreWidgetFocus } from "$lib/features/widget/admin/restoreWidgetFocus";
  import WidgetPublicationDialog from "$lib/features/widget/admin/WidgetPublicationDialog.svelte";
  import { Badge } from "$lib/components/ui/badge/index.js";
  import { Button } from "$lib/components/ui/button/index.js";
  import * as Card from "$lib/components/ui/card/index.js";
  import * as Field from "$lib/components/ui/field/index.js";
  import { Input } from "$lib/components/ui/input/index.js";
  import * as Select from "$lib/components/ui/select/index.js";
  import { Switch } from "$lib/components/ui/switch/index.js";
  import * as Tabs from "$lib/components/ui/tabs/index.js";
  import { Textarea } from "$lib/components/ui/textarea/index.js";
  import { toastWidgetError, widgetErrorCode } from "$lib/features/widget/admin/errors";
  import { WidgetTemplateAutosave } from "$lib/features/widget/admin/widgetAutosave.svelte";
  import { guardAutosaveNavigation } from "$lib/features/widget/admin/guardAutosaveNavigation";
  import WidgetMockPreview from "$lib/features/widget/admin/WidgetMockPreview.svelte";
  import WidgetPersonaFields from "$lib/features/widget/admin/WidgetPersonaFields.svelte";
  import WidgetTextsFields from "$lib/features/widget/admin/WidgetTextsFields.svelte";
  import WidgetThemeFields from "$lib/features/widget/admin/WidgetThemeFields.svelte";
  import { createAsyncState } from "$lib/core/helpers/createAsyncState.svelte";
  import { LOCK_GROUPS, publicationSummary } from "@eneo/eneo-js/widgets/template-locks";
  import { collapseWhitespace, TextDraft } from "$lib/features/widget/admin/textDraft.svelte";
  import { m } from "$lib/paraglide/messages";
  import { intlLocale } from "$lib/core/formatting/dateTime";
  import FileText from "@lucide/svelte/icons/file-text";
  import Palette from "@lucide/svelte/icons/palette";
  import { onDestroy, untrack } from "svelte";

  let { data } = $props();

  const autosave = untrack(
    () =>
      new WidgetTemplateAutosave(data.template, async (update) => {
        try {
          return await data.eneo.widgets.templates.update({
            template: { id: data.template.id },
            update
          });
        } catch (error) {
          toastWidgetError(error, m.widget_admin_save_failed());
          throw error;
        }
      })
  );

  // SvelteKit reuses this component when only the id changes (history
  // navigation between two templates); the form must follow the new data,
  // and a publication begun on the previous template must not land on it.
  let owner = $state.raw({ templateId: untrack(() => data.template.id) });
  let destroyed = false;
  onDestroy(() => {
    destroyed = true;
  });
  $effect.pre(() => {
    const templateId = data.template.id;
    if (templateId === owner.templateId) return;
    untrack(() => {
      owner = { templateId };
      autosave.reload(data.template);
      resetHeaderDrafts();
      confirmPublish = false;
      publicationConflict = false;
    });
  });

  function isCurrent(candidate: typeof owner) {
    return !destroyed && candidate === owner && candidate.templateId === data.template.id;
  }

  guardAutosaveNavigation(autosave);

  const template = $derived(autosave.widget);

  const name = new TextDraft(() => autosave.widget.name);
  /** The header fields live outside the keyed subtree; a draft left in them
   * (a cleared name) would otherwise survive into the next template when
   * both save the same text, since a draft follows only a changed value. */
  function resetHeaderDrafts() {
    name.text = autosave.widget.name;
    description.text = autosave.widget.description ?? "";
  }
  // A blank name stays in the field; the editor still counts it as unsaved.
  $effect(() => {
    autosave.markDraft("name", !collapseWhitespace(name.text));
  });
  const description = new TextDraft(() => autosave.widget.description ?? "");
  const nameProblem = $derived(
    !collapseWhitespace(name.text) ? m.widget_admin_name_required() : autosave.refusals["name"]
  );
  const textErrors = $derived(
    Object.fromEntries(
      Object.entries(autosave.refusals)
        .filter(([path]) => path.startsWith("texts."))
        .map(([path, message]) => [path.slice("texts.".length), message])
    )
  );
  const personaErrors = $derived(
    Object.fromEntries(
      Object.entries(autosave.refusals)
        .filter(([path]) => path.startsWith("persona."))
        .map(([path, message]) => [path.slice("persona.".length), message])
    )
  );
  // The legal-texts lock needs a subtitle to enforce; the API refuses the
  // save otherwise, so the switch waits until there is one.
  const hasSubtitle = $derived((template.texts.subtitle ?? "").trim().length > 0);

  const statusLabel = $derived(
    autosave.status === "saving"
      ? m.widget_admin_saving()
      : autosave.status === "saved"
        ? m.widget_admin_saved()
        : autosave.status === "error"
          ? m.widget_admin_save_failed()
          : autosave.status === "refused"
            ? m.widget_admin_save_refused()
            : ""
  );

  const languageLabels = $derived({
    auto: m.widget_admin_language_auto(),
    sv: m.widget_admin_language_sv(),
    en: m.widget_admin_language_en()
  });

  const lockLabels = $derived({
    appearance: {
      label: m.widget_admin_template_lock_appearance(),
      description: m.widget_admin_template_lock_appearance_description()
    },
    language: {
      label: m.widget_admin_template_lock_language(),
      description: m.widget_admin_template_lock_language_description()
    },
    legal_texts: {
      label: m.widget_admin_template_lock_legal_texts(),
      description: m.widget_admin_template_lock_legal_texts_description()
    },
    persona: {
      label: m.widget_admin_template_lock_persona(),
      description: m.widget_admin_template_lock_persona_description()
    },
    wording: {
      label: m.widget_admin_template_lock_wording(),
      description: m.widget_admin_template_lock_wording_description()
    }
  });
  const linkedLabel = $derived(
    template.linked_widgets === 0
      ? m.widget_admin_template_linked_none()
      : template.linked_widgets === 1
        ? m.widget_admin_template_linked_count_one()
        : m.widget_admin_template_linked_count({ count: String(template.linked_widgets) })
  );

  function setLock(group: (typeof LOCK_GROUPS)[number], locked: boolean) {
    autosave.patch({
      locked_groups: LOCK_GROUPS.filter((candidate) =>
        candidate === group ? locked : template.locked_groups.includes(candidate)
      )
    });
  }

  // Saving edits the draft; publishing is the deliberate step that reaches
  // the widgets. With followers it asks first, since their values change.
  const dateFormat = new Intl.DateTimeFormat(intlLocale(), {
    dateStyle: "medium",
    timeStyle: "short"
  });
  const publicationLabel = $derived(
    template.published_at == null
      ? m.widget_admin_template_unpublished()
      : template.has_unpublished_changes
        ? m.widget_admin_template_unpublished_changes()
        : m.widget_admin_template_published_at({
            date: dateFormat.format(new Date(template.published_at))
          })
  );
  let confirmPublish = $state(false);
  let publicationConflict = $state(false);
  // The dialog names what the followers lose or regain, so an admin is not
  // confirming a count but a change.
  const summary = $derived(publicationSummary(template));
  const groupNames = (groups: (typeof LOCK_GROUPS)[number][]) =>
    groups.map((group) => lockLabels[group].label).join(", ");
  const changesNothing = $derived(
    summary.written.length === 0 &&
      summary.newlyLocked.length === 0 &&
      summary.released.length === 0
  );

  const publish = createAsyncState(async () => {
    const visit = owner;
    const reviewed = template;
    try {
      // Edits made while publishing wait for the release and are saved after it.
      await autosave.exclusive(async () => {
        if (!isCurrent(visit) || autosave.unsaved) return null;
        try {
          const published = await data.eneo.widgets.templates.publish({
            id: visit.templateId,
            publication_fingerprint: reviewed.publication_fingerprint
          });
          if (!isCurrent(visit)) return null;
          confirmPublish = false;
          publicationConflict = false;
          return published;
        } catch (error) {
          if (!isCurrent(visit)) return null;
          if (widgetErrorCode(error) !== "template_publication_conflict") throw error;
          const latest = await data.eneo.widgets.templates.get({ id: visit.templateId });
          if (!isCurrent(visit)) return null;
          confirmPublish = false;
          publicationConflict = true;
          return latest;
        }
      });
    } catch (error) {
      if (isCurrent(visit)) toastWidgetError(error, m.widget_admin_template_could_not_publish());
    }
  });

  let publishButton = $state<HTMLElement | null>(null);
  let publicationState = $state<HTMLElement | null>(null);

  async function submitPublication() {
    const visit = owner;
    const withoutDialog = !confirmPublish;
    await publish();
    if (isCurrent(visit) && withoutDialog) {
      // The button is disabled after a successful release. Its status explains why.
      await restoreWidgetFocus(publishButton, () => publicationState);
    }
  }

  function requestPublish(event: MouseEvent & { currentTarget: HTMLElement }) {
    if (template.linked_widgets > 0) {
      // Safari does not focus a button on pointer click. Give the dialog a return target.
      event.currentTarget.focus({ preventScroll: true });
      confirmPublish = true;
    } else void submitPublication();
  }
</script>

<svelte:head>
  <title>Eneo.ai – {m.admin()} – {m.widget_admin_templates()} – {template.name}</title>
</svelte:head>

<svelte:window
  onbeforeunload={(event) => {
    if (autosave.unsaved) event.preventDefault();
  }}
/>

<Page.Root>
  <Page.Header>
    <Page.Title
      parent={{
        title: m.widget_admin_templates(),
        href: `${resolve("/admin/widgets")}?tab=templates`
      }}
      title={template.name}
      truncate
    ></Page.Title>
    <Page.Flex>
      <span class="text-secondary text-sm" aria-live="polite" aria-atomic="true">{statusLabel}</span
      >
      <Badge
        id="template-publication-state"
        bind:ref={publicationState}
        tabindex={-1}
        variant={template.has_unpublished_changes ? "default" : "secondary"}
      >
        {publicationLabel}
      </Badge>
      <!-- The visible badge explains the state; a title on a disabled button would not. -->
      <Button
        bind:ref={publishButton}
        onclick={requestPublish}
        disabled={publish.isLoading || autosave.unsaved || !template.has_unpublished_changes}
        aria-describedby="template-publication-state"
      >
        {m.widget_admin_template_publish()}
      </Button>
    </Page.Flex>
  </Page.Header>
  {#if publicationConflict}
    <p role="alert" class="bg-negative-dimmer text-negative-stronger rounded-lg px-3 py-2 text-sm">
      {m.widget_admin_template_publish_conflict()}
    </p>
  {/if}
  <Page.Main>
    <div
      class="mx-auto grid w-full max-w-[1400px] gap-6 p-4 xl:grid-cols-[minmax(0,1fr)_minmax(380px,460px)]"
    >
      <div class="flex min-w-0 flex-col gap-6">
        <Card.Root>
          <Card.Header>
            <Card.Title><h2>{m.widget_admin_template_details()}</h2></Card.Title>
            <Card.Description>{m.widget_admin_template_name_description()}</Card.Description>
            <Card.Action>
              <Badge variant={template.linked_widgets > 0 ? "default" : "secondary"}>
                {linkedLabel}
              </Badge>
            </Card.Action>
          </Card.Header>
          <Card.Content>
            <p class="text-secondary text-sm">
              {template.published_at == null
                ? m.widget_admin_template_not_published_help()
                : m.widget_admin_template_publish_description()}
            </p>
          </Card.Content>
          <Card.Content>
            <Field.Group class="grid gap-6 sm:grid-cols-2">
              <Field.Field data-invalid={nameProblem ? true : undefined}>
                <Field.Label for="template-name">{m.name()}</Field.Label>
                <Input
                  id="template-name"
                  maxlength={100}
                  required
                  value={name.text}
                  aria-invalid={!!nameProblem}
                  aria-describedby={nameProblem ? "template-name-error" : undefined}
                  onfocus={name.focus}
                  onblur={name.blur}
                  oninput={(event) => {
                    name.text = event.currentTarget.value;
                    if (collapseWhitespace(name.text)) autosave.patch({ name: name.text });
                  }}
                />
                {#if nameProblem}
                  <Field.Error id="template-name-error">{nameProblem}</Field.Error>
                {/if}
              </Field.Field>
              <Field.Field>
                <Field.Label for="template-language">{m.widget_admin_language()}</Field.Label>
                <Select.Root
                  type="single"
                  value={template.language ?? "auto"}
                  onValueChange={(value) =>
                    autosave.patch({ language: value as typeof template.language })}
                >
                  <Select.Trigger id="template-language" class="w-full">
                    <span data-slot="select-value"
                      >{languageLabels[template.language ?? "auto"]}</span
                    >
                  </Select.Trigger>
                  <Select.Content>
                    {#each Object.entries(languageLabels) as [value, label] (value)}
                      <Select.Item {value} {label}>{label}</Select.Item>
                    {/each}
                  </Select.Content>
                </Select.Root>
              </Field.Field>
              <Field.Field class="sm:col-span-2">
                <Field.Label for="template-description">{m.description()}</Field.Label>
                <Textarea
                  id="template-description"
                  maxlength={500}
                  rows={2}
                  value={description.text}
                  aria-describedby="template-description-help"
                  onfocus={description.focus}
                  onblur={description.blur}
                  oninput={(event) => {
                    description.text = event.currentTarget.value;
                    autosave.patch({ description: description.text });
                  }}
                />
                <Field.Description id="template-description-help"
                  >{m.widget_admin_template_description_description()}</Field.Description
                >
              </Field.Field>
              <Field.Field orientation="horizontal" class="sm:col-span-2">
                <Field.Content>
                  <Field.Label for="template-default"
                    >{m.widget_admin_template_default()}</Field.Label
                  >
                  <Field.Description id="template-default-help"
                    >{m.widget_admin_template_default_description()}</Field.Description
                  >
                </Field.Content>
                <Switch
                  id="template-default"
                  aria-describedby="template-default-help"
                  checked={template.is_default}
                  onCheckedChange={(checked) => autosave.patch({ is_default: checked })}
                />
              </Field.Field>
            </Field.Group>
          </Card.Content>
        </Card.Root>

        <Card.Root>
          <Card.Header>
            <Card.Title><h2>{m.widget_admin_template_locks()}</h2></Card.Title>
            <Card.Description>{m.widget_admin_template_locks_description()}</Card.Description>
          </Card.Header>
          <Card.Content>
            <Field.Group class="grid gap-4">
              {#each LOCK_GROUPS as group (group)}
                <Field.Field orientation="horizontal">
                  <Field.Content>
                    <Field.Label for={`template-lock-${group}`}
                      >{lockLabels[group].label}</Field.Label
                    >
                    <Field.Description id={`template-lock-${group}-help`}
                      >{lockLabels[group].description}</Field.Description
                    >
                    {#if group === "legal_texts" && !hasSubtitle && !template.locked_groups.includes(group)}
                      <Field.Description
                        id="template-lock-legal-texts-blocked"
                        class="text-warning-stronger"
                        >{m.widget_admin_template_lock_needs_subtitle()}</Field.Description
                      >
                    {/if}
                  </Field.Content>
                  <Switch
                    id={`template-lock-${group}`}
                    checked={template.locked_groups.includes(group)}
                    disabled={group === "legal_texts" &&
                      !hasSubtitle &&
                      !template.locked_groups.includes(group)}
                    aria-describedby={group === "legal_texts" && !hasSubtitle
                      ? `template-lock-${group}-help template-lock-legal-texts-blocked`
                      : `template-lock-${group}-help`}
                    onCheckedChange={(checked) => setLock(group, checked)}
                  />
                </Field.Field>
              {/each}
            </Field.Group>
          </Card.Content>
        </Card.Root>

        <!-- Field state (a held blank disclosure, a late avatar upload) belongs
             to one visit: the next template starts its fields afresh. -->
        {#key owner}
          <Tabs.Root value="content" class="gap-6">
            <Tabs.List
              class="h-auto w-full flex-wrap gap-1 p-1 sm:w-auto"
              aria-label={m.widget_admin_template_details()}
            >
              <Tabs.Trigger value="content" class="h-9 px-3">
                <FileText aria-hidden="true" />
                {m.widget_admin_tab_content()}
              </Tabs.Trigger>
              <Tabs.Trigger value="appearance" class="h-9 px-3">
                <Palette aria-hidden="true" />
                {m.widget_admin_tab_appearance()}
              </Tabs.Trigger>
            </Tabs.List>
            <Tabs.Content value="content">
              <Card.Root>
                <Card.Header>
                  <Card.Title><h2>{m.widget_admin_texts()}</h2></Card.Title>
                  <Card.Description>{m.widget_admin_template_texts_description()}</Card.Description>
                </Card.Header>
                <Card.Content>
                  <WidgetTextsFields
                    texts={template.texts}
                    showSuggestions={false}
                    idPrefix="template"
                    errors={textErrors}
                    subtitleRequired={template.locked_groups.includes("legal_texts")
                      ? m.widget_admin_blocker_legal_texts_lock_subtitle()
                      : undefined}
                    onLinkHeld={(held) => autosave.markDraft("texts.footer_link_url", held)}
                    onSubtitleHeld={(held) => autosave.markDraft("texts.subtitle", held)}
                    onChange={(change) =>
                      autosave.patch({ texts: { ...template.texts, ...change } })}
                  />
                </Card.Content>
              </Card.Root>
              <Card.Root class="mt-6">
                <Card.Header>
                  <Card.Title><h2>{m.widget_admin_persona()}</h2></Card.Title>
                  <Card.Description
                    >{m.widget_admin_template_persona_description()}</Card.Description
                  >
                </Card.Header>
                <Card.Content>
                  <WidgetPersonaFields
                    persona={template.persona ?? {}}
                    title={template.texts.title}
                    idPrefix="template"
                    errors={personaErrors}
                    onHeld={(held) => autosave.markDraft("persona.name", held)}
                    onChange={(persona) => autosave.patch({ persona })}
                  />
                </Card.Content>
              </Card.Root>
            </Tabs.Content>
            <Tabs.Content value="appearance">
              <Card.Root>
                <Card.Header>
                  <Card.Title><h2>{m.widget_admin_appearance()}</h2></Card.Title>
                  <Card.Description>{m.widget_admin_appearance_description()}</Card.Description>
                </Card.Header>
                <Card.Content>
                  <WidgetThemeFields
                    theme={template.theme}
                    idPrefix="template"
                    onHeld={(held) => autosave.markDraft("theme", held)}
                    onChange={(change) =>
                      autosave.patch({ theme: { ...template.theme, ...change } })}
                  />
                </Card.Content>
              </Card.Root>
            </Tabs.Content>
          </Tabs.Root>
        {/key}
      </div>
      <aside class="min-w-0 self-start xl:sticky xl:top-4">
        <WidgetMockPreview
          name={template.name}
          texts={template.texts}
          theme={template.theme}
          persona={template.persona}
        />
      </aside>
    </div>
  </Page.Main>
</Page.Root>

<WidgetPublicationDialog
  open={confirmPublish}
  title={template.linked_widgets === 1
    ? m.widget_admin_template_publish_confirm_title_one()
    : m.widget_admin_template_publish_confirm_title({ count: String(template.linked_widgets) })}
  description={m.widget_admin_template_publish_confirm_description()}
  confirmLabel={m.widget_admin_template_publish()}
  loading={publish.isLoading}
  focusAfterClose={() => (publishButton?.matches(":disabled") ? publicationState : publishButton)}
  close={() => (confirmPublish = false)}
  confirm={() => void submitPublication()}
>
  <ul
    class="flex list-disc flex-col gap-1 pl-5 text-sm"
    aria-label={m.widget_admin_template_publish_changes_label()}
  >
    {#if summary.written.length > 0}
      <li>{m.widget_admin_template_publish_writes({ parts: groupNames(summary.written) })}</li>
    {/if}
    {#if summary.newlyLocked.length > 0}
      <li>
        {m.widget_admin_template_publish_new_locks({ parts: groupNames(summary.newlyLocked) })}
      </li>
    {/if}
    {#if summary.released.length > 0}
      <li>
        {m.widget_admin_template_publish_released_locks({ parts: groupNames(summary.released) })}
      </li>
    {/if}
    {#if summary.changedUnlocked.length > 0}
      <li>
        {m.widget_admin_template_publish_unlocked_changes({
          parts: groupNames(summary.changedUnlocked)
        })}
      </li>
    {/if}
    {#if changesNothing}
      <li>{m.widget_admin_template_publish_no_widget_changes()}</li>
    {/if}
  </ul>
</WidgetPublicationDialog>
