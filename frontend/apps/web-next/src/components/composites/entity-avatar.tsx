import { useState } from "react";
import { entityAccent, ENTITY_TONE_CLASSES, type EntityTone } from "@/lib/entity-accent";
import { cn } from "@/lib/utils";

const SIZE_CLASSES = {
  sm: "size-6 rounded-ax-inner text-[0.625rem] [&_svg]:size-3.5",
  md: "size-8 rounded-ax-inner text-xs [&_svg]:size-4",
  lg: "size-10 rounded-ax-element text-sm [&_svg]:size-5",
  xl: "size-16 rounded-ax-container text-xl [&_svg]:size-7"
} as const;

export type EntityAvatarSize = keyof typeof SIZE_CLASSES;

export type EntityAvatarProps = {
  /** Display name; its initials are the fallback content. */
  name: string;
  /** Stable key for the colour (entity id). Falls back to `name`. */
  id?: string;
  /** Force a tone instead of deriving it from `id`. */
  tone?: EntityTone;
  /**
   * Image URL (e.g. an uploaded assistant icon); covers the tile. An image on
   * another origin, which production's CSP blocks, is never requested, and one
   * that fails to load gives way to the fallback content.
   */
  src?: string | null;
  /** Fallback glyph instead of initials, e.g. `<Bot />`. */
  icon?: React.ReactNode;
  size?: EntityAvatarSize;
  /**
   * Accessible name. Omit when the name is visible next to the tile (the
   * usual case): the tile is then decorative and hidden from screen readers.
   */
  label?: string;
  className?: string;
};

// Production's CSP loads images only from this origin, data: and blob: (img-src in
// backend/src/eneo/server/web_app.py). Anything else would be blocked and reported, and
// a relative value resolves against the page, so a broken one is a request to the app.
// The same policy upgrades insecure requests, so an http URL of another origin is judged,
// and rendered, as the https URL the browser would fetch: on an https page that can be
// this origin (the page's own host, stored with http).
function loadableImage(src: string | null | undefined): string | null {
  if (!src) return null;
  try {
    const url = new URL(src, window.location.href);
    if (url.protocol === "data:" || url.protocol === "blob:") return src;
    if (url.origin === window.location.origin) return src;
    if (url.protocol !== "http:") return null;
    url.protocol = "https:";
    return url.origin === window.location.origin ? url.href : null;
  } catch {
    return null;
  }
}

/**
 * Up to two initials: first letters of the first two words that start with a
 * letter or digit, so "Mötesanteckningar (2)" gives "M", not "M(".
 */
export function entityInitials(name: string): string {
  const words = name.split(/\s+/).filter((word) => /^[\p{L}\p{N}]/u.test(word));
  return words
    .slice(0, 2)
    .map((word) => Array.from(word)[0] ?? "")
    .join("")
    .toUpperCase(); // locale-independent: identical on server and client
}

/**
 * Coloured tile for a space, assistant or other entity: an image, an icon or
 * initials on the entity's deterministic categorical tone.
 *
 * @example
 * <EntityAvatar id={space.id} name={space.name} icon={<Users />} size="lg" />
 */
export function EntityAvatar({
  name,
  id,
  tone,
  src,
  icon,
  size = "md",
  label,
  className
}: EntityAvatarProps) {
  const [failedSrc, setFailedSrc] = useState<string | null>(null);
  const loadable = loadableImage(src);
  // A failure covers one stay at a source: leaving it forgets the failure, so the same
  // URL is tried again when it comes back (an icon field cleared and typed again).
  if (failedSrc !== null && failedSrc !== loadable) setFailedSrc(null);
  const image = loadable && loadable !== failedSrc ? loadable : null;
  const toneClasses = tone ? ENTITY_TONE_CLASSES[tone] : entityAccent(id ?? name);
  const content = image ? null : (icon ?? entityInitials(name));
  // Initials are drawn by CSS, not written as text: axe reads hidden text as part of the visible
  // label of a control around the tile, which its name then has to repeat (WCAG 2.5.3).
  const initials = typeof content === "string" ? content : undefined;

  return (
    <span
      {...(label ? { role: "img", "aria-label": label } : { "aria-hidden": true })}
      data-initials={initials}
      className={cn(
        "inline-flex shrink-0 items-center justify-center overflow-hidden leading-none font-semibold select-none",
        initials && "before:content-[attr(data-initials)]",
        toneClasses,
        SIZE_CLASSES[size],
        className
      )}
    >
      {image ? (
        <img
          src={image}
          alt=""
          className="size-full object-cover"
          onError={() => setFailedSrc(image)}
        />
      ) : initials ? null : (
        content
      )}
    </span>
  );
}
