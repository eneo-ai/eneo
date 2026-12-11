<script lang="ts">
  import BlobPreview from "$lib/features/knowledge/components/BlobPreview.svelte";
  import McpResourceSnippetModal from "./McpResourceSnippetModal.svelte";
  import { mergeProps } from "bits-ui";
  import * as Tooltip from "$lib/components/ui/tooltip/index.js";
  import type { EneoInrefCustomComponentProps } from "$lib/components/markdown/index.js";
  import { getMessageContext } from "../../MessageContext.svelte";
  import { getFaviconUrlService } from "$lib/features/knowledge/FaviconUrlService.svelte";
  import { specialistsByReference } from "@eneo/eneo-js/chat/citation-sources";
  import { toolReferencePageRange } from "@eneo/eneo-js/chat/reference-documents";
  import { m } from "$lib/paraglide/messages";
  import { sanitizeWebHref } from "$lib/components/markdown/index.js";
  import SourceMetadataList from "$lib/features/knowledge/components/SourceMetadataList.svelte";
  import { hasSourceMetadata } from "$lib/features/knowledge/sourceMetadata";

  let { token }: EneoInrefCustomComponentProps = $props();

  const faviconService = getFaviconUrlService();
  const message = getMessageContext();
  const hit = $derived(message.citations.find(token.id));
  const reference = $derived(
    hit?.source.kind === "knowledge" ? { ...hit.source.ref, number: hit.index + 1 } : undefined
  );

  /** Passage separator inside the snippet modal, which renders Markdown. */
  const PASSAGE_BREAK = "\n\n---\n\n";

  type MetaBag = Record<string, unknown> & {
    sourceType?: string;
    title?: string;
    section?: string;
    source_metadata?: unknown;
  };

  const mcpReference = $derived.by(() => {
    if (hit?.source.kind === "mcp") {
      const ref = hit.source.ref;
      const meta = (ref.meta ?? {}) as MetaBag;
      const sourceType = meta.sourceType;
      const title = meta.title ?? hostFromUri(ref.uri);
      const pageRange = toolReferencePageRange(ref);
      const section = meta.section ?? null;
      const labelText = section ? `${title} → ${section}` : title;
      // The snippet carries this passage plus any the folded-away chips beside
      // it would have shown, so collapsing them costs the reader nothing.
      const passages = [ref, ...(message.citations.absorbedBy.get(token.id) ?? [])]
        .map((passage) => passage.content)
        .filter((content): content is string => !!content);
      return {
        id: ref.id,
        uri: ref.uri,
        content: passages.length ? passages.join(PASSAGE_BREAK) : null,
        title,
        labelText,
        sourceType: sourceType ?? null,
        pageRange,
        section,
        source_metadata: meta.source_metadata,
        viaSpecialist: specialistsByReference(message.current().consultations).get(ref.id) ?? null,
        number: hit.index + 1
      };
    }
  });

  function hostFromUri(uri: string): string {
    try {
      return new URL(uri).hostname || uri;
    } catch {
      return uri;
    }
  }
</script>

{#snippet label(number: number, title: string | null | undefined)}
  {number}<span>: {title}</span>
{/snippet}

{#if reference}
  <!-- A stored url is whatever its editor wrote: only http(s) links out, anything
       else opens the document's preview. -->
  {@const href = sanitizeWebHref(reference.metadata.url)}
  {#if href}
    <Tooltip.Root>
      <Tooltip.Trigger>
        {#snippet child({ props })}
          <!-- eslint-disable svelte/no-navigation-without-resolve -- external reference URL from message metadata -->
          <a {...props} {href} target="_blank" rel="noreferrer" class={["reference", token.level]}>
            {@render label(reference.number, reference.metadata.title)}
          </a>
          <!-- eslint-enable svelte/no-navigation-without-resolve -->
        {/snippet}
      </Tooltip.Trigger>
      <Tooltip.Content class="flex-col items-start break-all">
        <span>{reference.metadata.url}</span>
        {#if hasSourceMetadata(reference)}
          <SourceMetadataList entries={reference.source_metadata} variant="inline" />
        {/if}
      </Tooltip.Content>
    </Tooltip.Root>
  {:else}
    {@const title = reference.metadata.title}
    <BlobPreview blob={reference} let:showBlob>
      {#if title}
        <Tooltip.Root>
          <Tooltip.Trigger>
            {#snippet child({ props })}
              <button
                {...mergeProps(props, { onclick: showBlob })}
                class={["reference", token.level]}
              >
                {@render label(reference.number, title)}
              </button>
            {/snippet}
          </Tooltip.Trigger>
          <Tooltip.Content class="flex-col items-start">
            <span>{title}</span>
            {#if hasSourceMetadata(reference)}
              <SourceMetadataList entries={reference.source_metadata} variant="inline" />
            {/if}
          </Tooltip.Content>
        </Tooltip.Root>
      {:else}
        <button type="button" onclick={showBlob} class={["reference", token.level]}>
          {@render label(reference.number, title)}
        </button>
      {/if}
    </BlobPreview>
  {/if}
{/if}
{#if mcpReference}
  {#if (mcpReference.sourceType === "crawl-page" || mcpReference.sourceType === "web-search") && /^https?:\/\//i.test(mcpReference.uri)}
    <Tooltip.Root>
      <Tooltip.Trigger>
        {#snippet child({ props })}
          <!-- Web pages the answer cites: crawled pages and web-search results
               both render as an external favicon chip linking to the source. -->
          <!-- eslint-disable svelte/no-navigation-without-resolve -- external source URL from MCP reference -->
          <a
            {...props}
            href={mcpReference.uri}
            target="_blank"
            rel="noreferrer"
            class={["reference", token.level]}
          >
            <i
              class="favicon-bg inline-block h-4 w-4 align-middle"
              style:background-image="url({faviconService.getFavicon(mcpReference.uri)})"
              aria-hidden="true"
            ></i>
            {@render label(mcpReference.number, mcpReference.title)}
          </a>
          <!-- eslint-enable svelte/no-navigation-without-resolve -->
        {/snippet}
      </Tooltip.Trigger>
      <Tooltip.Content>{mcpReference.title}</Tooltip.Content>
    </Tooltip.Root>
  {:else}
    <McpResourceSnippetModal
      title={mcpReference.title}
      uri={mcpReference.uri}
      content={mcpReference.content}
      pageRange={mcpReference.pageRange}
      section={mcpReference.section}
    >
      {#snippet children({ showSnippet }: { showSnippet: () => void })}
        <Tooltip.Root>
          <Tooltip.Trigger>
            {#snippet child({ props })}
              <button
                {...mergeProps(props, { onclick: showSnippet })}
                class={["reference", token.level]}
              >
                {@render label(mcpReference?.number ?? 0, mcpReference?.labelText ?? "")}
              </button>
            {/snippet}
          </Tooltip.Trigger>
          <Tooltip.Content class="flex-col items-start">
            <span>{mcpReference?.title}</span>
            {#if mcpReference?.viaSpecialist}
              <span class="text-xs">
                {m.reference_via_specialist({ name: mcpReference.viaSpecialist })}
              </span>
            {/if}
            {#if hasSourceMetadata(mcpReference)}
              <SourceMetadataList entries={mcpReference.source_metadata} variant="inline" />
            {/if}
          </Tooltip.Content>
        </Tooltip.Root>
      {/snippet}
    </McpResourceSnippetModal>
  {/if}
{/if}

<style lang="postcss">
  @reference "@eneo/ui/styles";
  .block {
    @apply border-b-4 px-3 py-1;
  }

  .inline {
    span {
      @apply hidden;
    }
  }

  .reference {
    @apply border-default bg-secondary hover:bg-hover-stronger ml-1.5 inline-block min-h-7 min-w-7 rounded-lg border border-b-2 px-2 text-center font-mono text-base font-normal no-underline shadow hover:cursor-pointer;
  }

  /* Favicons render as background-image on a span instead of an <img>.
     The Markdown component re-lexes on every streamed token, which causes
     every inref chip to unmount + remount. An <img> remount triggers a
     visible blank/load flash even when the URL is in the browser cache;
     a background-image painted on a fresh element repaints from cache
     synchronously, with no flash. */
  :global(span.favicon-bg) {
    background-repeat: no-repeat;
    background-position: center;
    background-size: 1.25rem 1.25rem;
  }
</style>
