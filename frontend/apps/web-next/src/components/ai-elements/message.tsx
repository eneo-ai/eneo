import { cn } from "@/lib/utils";
import { sanitizeImageSrc, sanitizeLinkHref } from "@/lib/safe-url";
import { toast } from "@/lib/toast";
import { cjk } from "@streamdown/cjk";
import type { ComponentProps, ComponentType } from "react";
import { useTranslations } from "use-intl";
import { lazy, memo, Suspense, useCallback, useEffect, useMemo, useSyncExternalStore } from "react";
import { CodeBlock, Streamdown, type CustomRendererProps, type UrlTransform } from "streamdown";
import { answerRehypePlugins, answerRemarkPlugins } from "./answer-markdown";
import { code, preloadCodeHighlighter } from "./code-highlighter";
import { katexStore, mathPlugin, mayContainMath } from "./math";
import "./message.css";
import {
  markdownComponents,
  rehypeCodeBlockRegions,
  useStreamdownTranslations
} from "./markdown-components";

export type MessageResponseProps = Omit<ComponentProps<typeof Streamdown>, "urlTransform">;

// Streamdown sanitizes HTML; content URL schemes follow the app's shared policy.
const sanitizeMarkdownUrl: UrlTransform = (url, key, node) => {
  // The default image component renders this sentinel as an inert loading placeholder.
  if (key === "src" && node.tagName === "img" && url === "streamdown:incomplete-image") {
    return url;
  }
  return key === "src" ? sanitizeImageSrc(url) : sanitizeLinkHref(url);
};

/**
 * Typography of assistant answers (and quoted source snippets): the app's
 * sans (Figtree, `font-sans`) at 16px with a roomier line height than the UI
 * chrome, so answers read as prose without changing voice mid-screen. The
 * serif voice is still one token away: swap `font-sans` for `font-voice`
 * (Source Serif 4, `--font-voice` in globals.css) and nothing else moves.
 */
export const ANSWER_TEXT_CLASS = "font-sans text-ax-text text-base leading-[1.7]";

function DiagramSource({ code }: CustomRendererProps) {
  return <CodeBlock code={code} language="mermaid" isIncomplete />;
}

// Mermaid loads with the first finished diagram, not with every page that shows
// an answer. Until then the fence shows as code, as it does while it streams. A
// failed load also leaves the code, and the next diagram rendered tries again.
const lazyDiagram = (): ComponentType<CustomRendererProps> =>
  lazy(() =>
    import("./diagram").then(
      (module) => ({ default: module.AnswerDiagram }),
      () => {
        LazyAnswerDiagram = lazyDiagram();
        return { default: DiagramSource };
      }
    )
  );
let LazyAnswerDiagram = lazyDiagram();

function AnswerDiagram(props: CustomRendererProps) {
  if (props.isIncomplete) return <DiagramSource {...props} />;
  return (
    <Suspense fallback={<DiagramSource {...props} />}>
      <LazyAnswerDiagram {...props} />
    </Suspense>
  );
}

const renderers = [{ language: "mermaid", component: AnswerDiagram }];
// Formulas keep their TeX until KaTeX has loaded (with the first answer that
// can hold math); then each answer that can hold math switches to the
// typesetting set once. The others render the same either way, so they are not
// parsed again.
const untypesetPlugins = { cjk, code, math: mathPlugin(null), renderers };
let typesetPlugins: typeof untypesetPlugins | null = null;
function answerPlugins(typeset: ReturnType<typeof katexStore.typeset>) {
  if (!typeset) return untypesetPlugins;
  typesetPlugins ??= { cjk, code, math: mathPlugin(typeset), renderers };
  return typesetPlugins;
}

// Streamdown closes an unfinished `$$` while text streams in; math stays as
// written until the model closes it, the same as in the web app.
const REMEND_OPTIONS = { katex: false };

// It also hides everything from a "<b" to the ">" that is still to come. In a
// text that is finished none comes, so the rest of it would never be shown.
const FINISHED_REMEND_OPTIONS = { ...REMEND_OPTIONS, htmlTags: false };

/**
 * Assistant markdown (Streamdown) with Eneo defaults: GFM always on, accessible
 * tables/headings/lists/code regions (markdown-components.tsx) and Streamdown's
 * UI strings in the user's language. `remarkPlugins`, `rehypePlugins` and
 * `components` ADD to those defaults; memoize them in the caller so blocks are
 * not re-parsed on every render. Streamdown otherwise replaces its defaults:
 * dropping those loses GFM tables and the sanitize/harden pipeline.
 */
export const MessageResponse = memo(
  ({ className, remarkPlugins, rehypePlugins, components, ...props }: MessageResponseProps) => {
    const t = useTranslations();
    const translations = useStreamdownTranslations();
    const copyFeedback = useMemo(
      () => ({
        onCopy: () => toast.success(t("copied")),
        onError: () => toast.error(t("copy_failed"))
      }),
      [t]
    );
    const controls = useMemo(
      () => ({
        table: false,
        code: { copy: copyFeedback, download: true },
        mermaid: { copy: copyFeedback, download: true, fullscreen: true, panZoom: true }
      }),
      [copyFeedback]
    );
    const codeRegionLabel = useCallback(
      (language: string | null) =>
        language ? t("chat_md_code_label", { language }) : t("chat_md_code_label_plain"),
      [t]
    );
    const remark = useMemo(
      () => [...answerRemarkPlugins, ...(remarkPlugins ?? [])],
      [remarkPlugins]
    );
    const rehype = useMemo(
      () => [
        ...answerRehypePlugins,
        rehypeCodeBlockRegions(codeRegionLabel),
        ...(rehypePlugins ?? [])
      ],
      [rehypePlugins, codeRegionLabel]
    );
    const mergedComponents = useMemo(
      () => ({ ...markdownComponents, ...components }),
      [components]
    );
    const typeset = useSyncExternalStore(katexStore.subscribe, katexStore.typeset);
    const canHoldMath = typeof props.children === "string" && mayContainMath(props.children);
    useEffect(() => {
      if (canHoldMath && !typeset) katexStore.load();
    }, [canHoldMath, typeset]);
    useEffect(() => {
      katexStore.preload();
      preloadCodeHighlighter();
    }, []);

    return (
      <Streamdown
        className={cn(
          "eneo-answer size-full min-w-0 [&>*:first-child]:mt-0 [&>*:last-child]:mb-0",
          className
        )}
        plugins={answerPlugins(canHoldMath ? typeset : null)}
        controls={controls}
        // Streamdown's default is a 400 px box with a scroll of its own. Code shows in
        // full instead, with its toolbar sticky (message.css).
        codeBlockMaxHeight="none"
        remend={props.isAnimating ? REMEND_OPTIONS : FINISHED_REMEND_OPTIONS}
        remarkPlugins={remark}
        rehypePlugins={rehype}
        components={mergedComponents}
        urlTransform={sanitizeMarkdownUrl}
        translations={translations}
        {...props}
      />
    );
  },
  (prevProps, nextProps) =>
    prevProps.children === nextProps.children &&
    prevProps.isAnimating === nextProps.isAnimating &&
    prevProps.remarkPlugins === nextProps.remarkPlugins &&
    prevProps.rehypePlugins === nextProps.rehypePlugins &&
    prevProps.components === nextProps.components &&
    prevProps.className === nextProps.className
);

MessageResponse.displayName = "MessageResponse";
