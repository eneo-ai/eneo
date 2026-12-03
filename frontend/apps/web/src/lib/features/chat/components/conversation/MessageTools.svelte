<script lang="ts">
  import {
    copyAssistantAnswer,
    getPreferredAssistantCopyFormat,
    type AssistantCopyFormat
  } from "$lib/features/chat/copyAssistantAnswer";
  import { getAppContext } from "$lib/core/AppContext";
  import { IconCopy } from "@eneo/icons/copy";
  import { IconChevronDown } from "@eneo/icons/chevron-down";
  import { IconChevronRight } from "@eneo/icons/chevron-right";
  import * as DropdownMenu from "$lib/components/ui/dropdown-menu/index.js";
  import * as Tooltip from "$lib/components/ui/tooltip/index.js";
  import BlobPreview from "$lib/features/knowledge/components/BlobPreview.svelte";
  import LinkReference from "$lib/features/knowledge/components/LinkReference.svelte";
  import { sanitizeWebHref } from "$lib/components/markdown/index.js";
  import McpResourceSnippetModal from "./McpResourceSnippetModal.svelte";
  import { getFaviconUrlService } from "$lib/features/knowledge/FaviconUrlService.svelte";
  import { getMessageContext } from "../../MessageContext.svelte";
  import { getChatService } from "../../ChatService.svelte";
  import {
    citedTextDocumentReferences,
    dedupeByDocument
  } from "@eneo/eneo-js/chat/reference-documents";
  import { specialistsByReference } from "@eneo/eneo-js/chat/citation-sources";
  import {
    getPartnerKnowledgeMode,
    getPartnerKnowledgeSources,
    hasKnowledgeSources,
    shouldShowNoSourcesNotice
  } from "../../knowledgeSources";

  const { settings } = getAppContext();
  const { current, isLast, isLoading } = getMessageContext();
  const chat = getChatService();
  const message = $derived(current());
  const preferredCopyFormat = $derived(getPreferredAssistantCopyFormat(settings));
  const copyLabel = $derived(
    preferredCopyFormat === "richtext" ? m.copy_as_richtext() : m.copy_as_markdown()
  );

  let referencesExpanded = $state(false);
  let showCopiedMessage = $state(false);

  const faviconService = getFaviconUrlService();
  import { m } from "$lib/paraglide/messages";
  // Image references (resource_link blocks with an image mimeType) render as a
  // thumbnail strip in MessageAnswer, not as text-snippet chips here, and only
  // references the answer cites inline get a chip — uncited captures streamed
  // via TOOL_CALL events stay out of the list and the count.
  const mcpRefs = $derived(
    citedTextDocumentReferences(message.mcp_tool_references ?? [], message.answer ?? "")
  );
  // One chip per document: several passages from the same document (chunk
  // fragments of one uri) collapse to a single reference entry.
  const mcpRefDocs = $derived(dedupeByDocument(mcpRefs));
  const viaSpecialist = $derived(specialistsByReference(message.consultations));

  type MetaBag = Record<string, unknown> & {
    sourceType?: string;
    title?: string;
    pageRange?: string;
    section?: string;
    info_blob_id?: string;
  };

  function readMeta(ref: (typeof mcpRefs)[number]) {
    const meta = (ref.meta ?? {}) as MetaBag;
    let host = ref.uri;
    try {
      host = new URL(ref.uri).hostname || ref.uri;
    } catch {
      /* leave as URI */
    }
    return {
      sourceType: meta.sourceType ?? null,
      title: meta.title ?? host,
      pageRange: meta.pageRange ?? null,
      section: meta.section ?? null,
      infoBlobId: typeof meta.info_blob_id === "string" ? meta.info_blob_id : null
    };
  }

  // A reference that points at an eneo document can open the full document
  // viewer (lazy fetch by id) instead of the stored snippet capture.
  function blobForRef(infoBlobId: string, title: string) {
    return { id: infoBlobId, metadata: { title } };
  }

  const totalRefs = $derived(message.references.length + mcpRefDocs.length);
  const showNoSourcesNotice = $derived(
    shouldShowNoSourcesNotice({
      hasKnowledge: hasKnowledgeSources(getPartnerKnowledgeSources(chat.partner)),
      knowledgeMode: getPartnerKnowledgeMode(chat.partner),
      referenceCount: totalRefs,
      // isLoading is conversation-wide; only the streaming answer is undecided.
      isLoading: isLoading() && isLast()
    })
  );

  async function handleCopy(format: AssistantCopyFormat = preferredCopyFormat) {
    await copyAssistantAnswer(message.answer, format);
    showCopiedMessage = true;
    setTimeout(() => {
      showCopiedMessage = false;
    }, 2000);
  }
</script>

<div
  class:showOnHover={true}
  class:md:opacity-0={!referencesExpanded && !isLast()}
  class="mb-6 flex flex-col items-start group-hover/message:opacity-100 md:-mb-2"
>
  <div class="flex gap-2">
    <div class="flex gap-[1px]">
      <Tooltip.Root>
        <Tooltip.Trigger
          onclick={() => handleCopy()}
          class="border-default hover:bg-hover-stronger flex cursor-pointer gap-2 rounded-l-lg border p-1.5 shadow-sm"
          ><IconCopy />
          <span class="sr-only">{copyLabel}</span>
          {#if showCopiedMessage}
            <span class="pr-2">{m.copied()}</span>
          {/if}
        </Tooltip.Trigger>
        <Tooltip.Content>{copyLabel}</Tooltip.Content>
      </Tooltip.Root>
      <DropdownMenu.Root>
        <DropdownMenu.Trigger>
          {#snippet child({ props })}
            <button
              {...props}
              type="button"
              class="border-default hover:bg-hover-stronger cursor-pointer rounded-r-lg border p-1.5 shadow-sm"
              aria-label={m.copy_response_options()}
            >
              <IconChevronDown />
            </button>
          {/snippet}
        </DropdownMenu.Trigger>
        <DropdownMenu.Content align="end">
          <DropdownMenu.Item onSelect={() => handleCopy("markdown")}>
            {m.copy_as_markdown()}
          </DropdownMenu.Item>
          <DropdownMenu.Item onSelect={() => handleCopy("richtext")}>
            {m.copy_as_richtext()}
          </DropdownMenu.Item>
        </DropdownMenu.Content>
      </DropdownMenu.Root>

      {#if totalRefs > 0}
        <button
          type="button"
          class="border-default hover:bg-hover-dimmer flex cursor-pointer gap-1 rounded-lg border p-1.5 pr-2.5 shadow-sm"
          aria-expanded={referencesExpanded}
          onclick={() => {
            referencesExpanded = !referencesExpanded;
          }}
        >
          <IconChevronRight
            class={referencesExpanded ? "rotate-90 transition-all" : "transition-all"}
          />
          {totalRefs}
          {m.references()}
        </button>
      {:else if showNoSourcesNotice}
        <span class="text-muted flex items-center px-2 text-xs" role="status">
          {m.chat_no_sources_found()}
        </span>
      {/if}
    </div>
  </div>
  {#snippet docBadge(number: number)}
    <!-- Mirrors the inline citation pill so a pill's number visibly maps to
         its chip; same look as the numbered legacy reference chips. -->
    <span
      class="border-default bg-secondary min-h-6 min-w-6 rounded-md border border-b-2 text-center font-mono text-xs leading-6 font-normal"
      aria-hidden="true"
    >
      {number}
    </span>
  {/snippet}
  {#snippet via(refId: string)}
    {@const specialist = viaSpecialist.get(refId)}
    {#if specialist}
      <span class="text-muted text-xs">{m.reference_via_specialist({ name: specialist })}</span>
    {/if}
  {/snippet}
  {#if referencesExpanded}
    <div class="mb-2 flex w-full flex-wrap gap-2 pt-2 md:pb-6">
      {#each message.references as reference, index (reference.id)}
        {#if sanitizeWebHref(reference.metadata.url)}
          <LinkReference blob={reference} index={index + 1} />
        {:else}
          <BlobPreview blob={reference} index={index + 1} />
        {/if}
      {/each}

      {#each mcpRefDocs as ref, docIndex (ref.id)}
        {@const info = readMeta(ref)}
        {@const docNumber = docIndex + 1}
        {#if info.infoBlobId}
          <BlobPreview blob={blobForRef(info.infoBlobId, info.title)} let:showBlob>
            <button
              type="button"
              class="hover:bg-hover-default border-default flex items-center gap-2 rounded-md border py-1 pr-2 pl-1 text-sm"
              onclick={showBlob}
            >
              {@render docBadge(docNumber)}
              {info.title}
              {@render via(ref.id)}
            </button>
          </BlobPreview>
        {:else if (info.sourceType === "crawl-page" || info.sourceType === "web-search") && /^https?:\/\//i.test(ref.uri)}
          <!-- Web pages the answer cites: crawled pages and web-search results
               both link out to the source URL with a favicon chip. -->
          <!-- eslint-disable svelte/no-navigation-without-resolve -- external source URL from MCP reference -->
          <a class="hover:bg-hover-default flex items-center gap-2" href={ref.uri}>
            {@render docBadge(docNumber)}
            <span
              class="favicon-bg border-default inline-block h-6 w-6 rounded-md border p-0.5"
              style:background-image="url({faviconService.getFavicon(ref.uri)})"
              aria-hidden="true"
            ></span>
            {info.title}
            {@render via(ref.id)}
          </a>
          <!-- eslint-enable svelte/no-navigation-without-resolve -->
        {:else}
          <McpResourceSnippetModal
            title={info.title}
            uri={ref.uri}
            content={ref.content}
            pageRange={info.pageRange}
            section={info.section}
          >
            {#snippet children({ showSnippet }: { showSnippet: () => void })}
              <button
                type="button"
                class="hover:bg-hover-default border-default flex items-center gap-2 rounded-md border py-1 pr-2 pl-1 text-sm"
                onclick={showSnippet}
              >
                {@render docBadge(docNumber)}
                {info.title}{info.section ? ` → ${info.section}` : ""}
                {@render via(ref.id)}
              </button>
            {/snippet}
          </McpResourceSnippetModal>
        {/if}
      {/each}
    </div>
  {/if}
</div>
