import type { Element, ElementContent, Root } from "hast";
import { FileText, Globe2 } from "lucide-react";
import { useTranslations } from "use-intl";
import {
  createContext,
  useContext,
  useMemo,
  useRef,
  type ComponentProps,
  type ReactNode
} from "react";

import { SourceMetadataList, type SourceMetadataEntry } from "@/features/knowledge/source-metadata";
import { Tooltip } from "@astryxdesign/core/Tooltip";
import { RESOLVED_INREF } from "@/lib/chat/inref";
import { hostOf } from "@/lib/chat/metadata";
import { answerControl, controlMarker, linkAnswerText } from "./answer-markdown";

/**
 * Inline citations. A rehype plugin rewrites private markers generated from
 * validated `<inref>` tags (N a 1-based source index) into `#<prefix>-cite-N`
 * control markers, and the `a` component override renders exactly those (the
 * message's own prefix, N within its sources) as small numbered chips named
 * "Källa N: <titel>". Other links stay plain links. Code blocks and existing links stay untouched.
 *
 * Real backend answers cite via `<inref id="…"/>` tags; lib/chat/inref.ts
 * rewrites those to private render markers before the text reaches this plugin.
 *
 * The chip is a real button (keyboard reachable, WCAG 2.1.1): it opens the
 * source in the activity panel instead of navigating. It has the look of the
 * Astryx `Citation` number badge but is not that component, which renders a
 * link that forces `target="_blank"` and a native `title`.
 */

function splitCitations(
  value: string,
  sourceCount: number,
  prefix: string
): ElementContent[] | undefined {
  if (!value.includes("\uE000")) return;
  const out: ElementContent[] = [];
  const regex = new RegExp(RESOLVED_INREF);
  let last = 0;
  let match: RegExpExecArray | null;
  while ((match = regex.exec(value)) !== null) {
    const n = Number(match[1]);
    if (match.index > last) out.push({ type: "text", value: value.slice(last, match.index) });
    out.push(
      n < 1 || n > sourceCount
        ? { type: "text", value: `[${n}]` }
        : answerControl(`#${prefix}-cite-${n}`, String(n))
    );
    last = match.index + match[0].length;
  }
  if (out.length === 0) return;
  if (last < value.length) out.push({ type: "text", value: value.slice(last) });
  return out;
}

type CitationRehypeOptions = { sourceCount: number; prefix: string };

function citationRehype({ sourceCount, prefix }: CitationRehypeOptions) {
  return (tree: Root) => {
    if (sourceCount > 0)
      linkAnswerText(tree, (value) => splitCitations(value, sourceCount, prefix));
  };
}

/** Rewrites resolved inref markers (1 ≤ N ≤ sourceCount) into citation links. */
export function rehypeCitations(
  sourceCount: number,
  prefix: string
): [typeof citationRehype, CitationRehypeOptions] {
  // Streamdown caches processors by plugin name and serialized options. Passing
  // sourceCount/prefix as options keeps different messages' numbering separate.
  return [citationRehype, { sourceCount, prefix }];
}

/**
 * The citation rehype plugin list for a message, stable while the source count
 * and prefix stay the same (MessageResponse re-parses every block when its
 * plugin list changes identity).
 */
export function useCitationRehypePlugins(sourceCount: number, prefix: string) {
  return useMemo(() => [rehypeCitations(sourceCount, prefix)], [sourceCount, prefix]);
}

/** The minimal source shape a citation needs to name and preview itself. */
export type CitationSource = {
  title: string;
  url?: string;
  mcpSnippet?: { excerptNumber?: number };
  infoBlob?: { properties: readonly SourceMetadataEntry[] };
};

type CitationContextValue = {
  sources: CitationSource[];
  /** The message's citation link prefix (the `prefix` given to rehypeCitations). */
  prefix: string;
  /**
   * Opens source `index` (0-based), e.g. in the activity panel's source list.
   * `trigger` is the citation chip, for returning focus when that view closes.
   */
  onOpenSource: (index: number, trigger: HTMLElement) => void;
};

const CitationSourcesContext = createContext<CitationContextValue | null>(null);

/** Provides the message's ordered sources so inline citations can name and open them. */
export function CitationSourcesProvider({
  value,
  prefix,
  onOpenSource,
  children
}: {
  value: CitationSource[];
  prefix: string;
  onOpenSource: (index: number, trigger: HTMLElement) => void;
  children: ReactNode;
}) {
  const context = useMemo(
    () => ({ sources: value, prefix, onOpenSource }),
    [value, prefix, onOpenSource]
  );
  return (
    <CitationSourcesContext.Provider value={context}>{children}</CitationSourcesContext.Provider>
  );
}

/**
 * Only accept a marker for this message and an existing source.
 */
export function citationNumber(
  marker: string | undefined,
  prefix: string,
  sourceCount: number
): number | null {
  const start = `#${prefix}-cite-`;
  if (!marker?.startsWith(start)) return null;
  const digits = marker.slice(start.length);
  if (!/^\d{1,3}$/.test(digits)) return null;
  const number = Number(digits);
  return number >= 1 && number <= sourceCount ? number : null;
}

const CHIP_CLASS =
  "border-ax-border bg-ax-accent-muted text-ax-text-accent hover:bg-ax-accent hover:text-ax-on-accent focus-visible:outline-ring mx-0.5 inline-flex min-h-6 min-w-6 cursor-pointer items-center justify-center gap-1 rounded-full border px-1.5 align-middle font-sans text-xs leading-none font-bold tabular-nums transition-colors focus-visible:outline-2 focus-visible:outline-offset-2 pointer-coarse:min-h-11";

function CitationChip({
  number,
  source,
  onOpen,
  children
}: {
  number: number;
  source: CitationSource;
  onOpen: (index: number, trigger: HTMLElement) => void;
  children: ReactNode;
}) {
  const t = useTranslations();
  const ref = useRef<HTMLButtonElement>(null);
  const host = hostOf(source.url);
  const Icon = source.url ? Globe2 : FileText;
  const excerpt = source.mcpSnippet?.excerptNumber;
  const label = excerpt
    ? `${source.title} · ${t("chat_source_excerpt", { number: excerpt })}`
    : source.title;
  return (
    <>
      <button
        ref={ref}
        type="button"
        aria-label={t("chat_citation_label", { number, title: label })}
        onClick={(event) => onOpen(number - 1, event.currentTarget)}
        className={CHIP_CLASS}
      >
        <Icon aria-hidden="true" className="size-3.5 shrink-0" />
        {children}
      </button>
      {/* Sibling mode: the tooltip portals out, so nothing block-level lands
          inside the answer's <p>. */}
      <Tooltip
        anchorRef={ref}
        content={
          <div className="flex max-h-[50dvh] max-w-xs flex-col gap-0.5 overflow-y-auto">
            <span className="font-medium">{label}</span>
            {host && <span className="text-ax-text-secondary text-xs">{host}</span>}
            {source.infoBlob && <SourceMetadataList entries={source.infoBlob.properties} inline />}
          </div>
        }
      />
    </>
  );
}

function CitationLink({
  href,
  children,
  node,
  ...props
}: ComponentProps<"a"> & { node?: Element }) {
  const citations = useContext(CitationSourcesContext);
  const number = citations
    ? citationNumber(controlMarker(node), citations.prefix, citations.sources.length)
    : null;

  if (citations && number !== null) {
    return (
      <CitationChip
        number={number}
        source={citations.sources[number - 1]!}
        onOpen={citations.onOpenSource}
      >
        {children}
      </CitationChip>
    );
  }

  return (
    <a
      href={href}
      target="_blank"
      rel="noreferrer"
      className="text-ax-text-accent underline underline-offset-2"
      {...props}
    >
      {children}
    </a>
  );
}

/** Render citation markers as chips and leave authored links as links. */
export const citationComponents = { a: CitationLink };
