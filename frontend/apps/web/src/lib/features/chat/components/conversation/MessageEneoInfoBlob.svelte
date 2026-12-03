<script lang="ts">
  import { sourceIndex } from "@eneo/eneo-js/chat/citation-markers";
  import BlobPreview from "$lib/features/knowledge/components/BlobPreview.svelte";
  import McpResourceSnippetModal from "./McpResourceSnippetModal.svelte";
  import { mergeProps } from "bits-ui";
  import * as Tooltip from "$lib/components/ui/tooltip/index.js";
  import type { EneoInrefCustomComponentProps } from "$lib/components/markdown/index.js";
  import { getMessageContext } from "../../MessageContext.svelte";
  import { getFaviconUrlService } from "$lib/features/knowledge/FaviconUrlService.svelte";
  import {
    citedTextDocumentReferences,
    documentNumber,
    mergeAdjacentCitations
  } from "@eneo/eneo-js/chat/reference-documents";
  import { specialistsByReference } from "@eneo/eneo-js/chat/citation-sources";
  import { m } from "$lib/paraglide/messages";
  import { sanitizeWebHref } from "$lib/components/markdown/index.js";
  import SourceMetadataList from "$lib/features/knowledge/components/SourceMetadataList.svelte";
  import { hasSourceMetadata } from "$lib/features/knowledge/sourceMetadata";

  let { token }: EneoInrefCustomComponentProps = $props();

  const faviconService = getFaviconUrlService();
  const { current } = getMessageContext();

  const [references, mcpToolReferences] = $derived.by(() => {
    const message = current();
    return [
      message.references,
      // Same filtered list MessageTools numbers its chips over: cited-only,
      // in citation order; image references render as thumbnails and hold
      // no citation number.
      citedTextDocumentReferences(message.mcp_tool_references ?? [], message.answer ?? "")
    ];
  });

  const reference = $derived.by(() => {
    const idx = sourceIndex(
      token.id,
      references.map((ref) => ref.id)
    );
    if (idx > -1)
      return {
        ...references[idx],
        number: idx + 1
      };
  });

  // Chips whose neighbour already cites the same document: rendering them
  // would repeat a number without adding a source, so they fold into that
  // neighbour and hand it their passages.
  const citationMerge = $derived.by(() => {
    const message = current();
    return mergeAdjacentCitations(message.mcp_tool_references ?? [], message.answer ?? "");
  });

  /** Passage separator inside the snippet modal, which renders Markdown. */
  const PASSAGE_BREAK = "\n\n---\n\n";

  type MetaBag = Record<string, unknown> & {
    sourceType?: string;
    title?: string;
    pageRange?: string;
    section?: string;
    source_metadata?: unknown;
  };

  const mcpReference = $derived.by(() => {
    if (citationMerge.suppressed.has(token.id)) return;
    const idx = sourceIndex(
      token.id,
      mcpToolReferences.map((ref) => ref.id)
    );
    if (idx > -1) {
      const ref = mcpToolReferences[idx];
      const meta = (ref.meta ?? {}) as MetaBag;
      const sourceType = meta.sourceType;
      const title = meta.title ?? hostFromUri(ref.uri);
      const pageRange = meta.pageRange ?? null;
      const section = meta.section ?? null;
      const labelText = section ? `${title} → ${section}` : title;
      // The snippet carries this passage plus any the folded-away chips beside
      // it would have shown, so collapsing them costs the reader nothing.
      const passages = [ref, ...(citationMerge.absorbedBy.get(token.id) ?? [])]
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
        viaSpecialist: specialistsByReference(current().consultations).get(ref.id) ?? null,
        // Number by DOCUMENT, matching the deduped chip list in
        // MessageTools: passages from the same document share one number.
        number: documentNumber(mcpToolReferences, ref)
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
            class="hover:bg-secondary border-default !m-0 inline-block items-center overflow-clip rounded-lg border align-middle"
            aria-label="{m.favicon_for()} {mcpReference.uri}"
          >
            <span
              class="favicon-bg !m-0 inline-block h-7 w-7 align-middle"
              style:background-image="url({faviconService.getFavicon(mcpReference.uri)})"
              role="img"
              aria-label="{m.favicon_for()} {mcpReference.uri}"
            ></span>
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
