# Accessibility in web-next

The accessibility standard for `frontend/apps/web-next`: the level we must
meet, the rules for building UI on this stack, how they are checked and what a
pull request needs before it merges. It applies to people and AI agents alike.
[AGENTS.md](AGENTS.md) has the short version; this file wins on detail.

## Required level

**WCAG 2.2 level A and AA, for all web-next UI.**

- **Law.** Eneo is used by public-sector organisations, so their deployments
  fall under _Lag (2018:1937) om tillgänglighet till digital offentlig service_
  (DOS-lagen), supervised by Myndigheten för digital förvaltning (Digg). Digg's
  guidance covers intranets too, and Eneo is used by municipal staff. The
  requirements are those of the harmonised standard EN 301 549, which for web
  content means WCAG 2.1 A and AA, and every service needs a published
  accessibility statement (_tillgänglighetsredogörelse_).
- **Upcoming standard.** EN 301 549 V4.1.1 (published 2 September 2026)
  aligns with WCAG 2.2. Until the European Commission cites it in the Official
  Journal (planned for October–November 2026), the legal reference stays
  V3.2.1, which is WCAG 2.1 AA.
- **Our decision.** We build to WCAG 2.2 AA. It includes everything WCAG 2.1 AA
  requires and adds, at A/AA: 2.4.11 Focus Not Obscured (Minimum), 2.5.7
  Dragging Movements, 2.5.8 Target Size (Minimum), 3.2.6 Consistent Help, 3.3.7
  Redundant Entry and 3.3.8 Accessible Authentication (Minimum). (WCAG 2.2
  retires 4.1.1 Parsing.)
- **Scope.** Every screen: public pages (login, activation, error pages), the
  app shell, chat, spaces and admin. Vendored code in `src/components/ui` and
  `src/components/ai-elements` renders in the product, so it is in scope. Both
  colour modes, both locales, desktop and touch widths.

Sources: [Digg: DOS-lagen och Diggs föreskrifter](https://www.digg.se/webbriktlinjer/lagar-och-krav/dos-lagen-och-diggs-foreskrifter),
[Digg: EN 301 549 och WCAG](https://www.digg.se/webbriktlinjer/lagar-och-krav/det-har-ar-en-301-549-och-wcag),
[AccessibleEU: EN 301 549 updated](https://accessible-eu-centre.ec.europa.eu/content-corner/news/european-accessibility-standard-en-301-549-has-been-updated-2026-09-07_en),
[European Commission: latest changes to the standard](https://digital-strategy.ec.europa.eu/en/policies/latest-changes-accessibility-standard),
[WCAG 2.2](https://www.w3.org/TR/WCAG22/).

## Definition of done

A pull request that changes UI in web-next is done when:

- [ ] `bun run check && bun run lint && bun run test` pass. They include the
      accessibility lint rules, the axe component tests and the colour contrast
      test.
- [ ] New or changed shared components (`src/components/composites`, shell,
      shared feature components) have an axe test: `expectNoAxeViolations`.
- [ ] A new route or screen is scanned in `tests/a11y.spec.ts`.
- [ ] The [manual test protocol](#manual-test-protocol) is done for the changed
      screens, and the PR's **Accessibility** section says so.
- [ ] No new suppressions or exclusions; if you fixed a baselined violation,
      the baseline was pruned ([Exceptions](#exceptions)).
- [ ] Every new string, including accessible names, exists in `sv` and `en`.

## Rules

Each rule names the WCAG success criteria it serves. Prefer Astryx components:
they implement the roles, states and keyboard patterns below. Where this file
says "Radix" it means the legacy shadcn primitives in `src/components/ui`.

### 1. Page structure and titles (1.3.1, 2.4.1, 2.4.2, 2.4.6)

- The shell renders the skip link as the first focusable element, then the
  header and navigation, then `<main id="main-content" tabIndex={-1}>`.
  `tests/a11y.spec.ts` checks the skip link. Screens render inside that main;
  never add a second `<main>`.
- One `h1` per page, from `PageHeader`. Section headings follow in order (`h2`,
  then `h3`); pick the level for the outline and style with props or classes.
  `EmptyState` takes `headingLevel`.
- Every route has a unique, translated title: `head: routeTitle("key")`
  (`src/lib/route-head.ts`) gives "Titel · Eneo".
- More than one `<nav>` on a page: give each a translated `aria-label`.
- Lists are `<ul>`/`<ol>`, tables are `<table>` with `<th scope>`, never a grid
  of divs that looks like a table.

### 2. Keyboard and focus order (2.1.1, 2.1.2, 2.4.3, 3.2.1)

- Everything that works with a pointer works with the keyboard. Use `<button>`,
  `<a href>` and Astryx controls; never `onClick` on a `div` or `span`, never a
  positive `tabIndex` (lint).
- Focus order follows the visual order. Don't reorder interactive content with
  CSS (`order`, `flex-row-reverse`).
- Composite widgets (menus, tabs, listboxes, trees, grids) follow the
  [WAI-ARIA APG](https://www.w3.org/WAI/ARIA/apg/patterns/) keyboard patterns.
  Use Astryx or Radix; don't hand-roll roving focus.
- A scrollable area without focusable content inside (code block, wide table,
  log) gets `role="region"`, a translated `aria-label` and `tabIndex={0}` so it
  can be scrolled from the keyboard.
- When the focused element disappears (row deleted, dialog closed), move focus
  somewhere logical: the next row, the list heading or the trigger. The "Try
  again" of `ListError` does it itself: give the part around it `tabIndex={-1}`,
  or focus goes to `main`.
- A button that its own press turns off ("Next" on the last page, "Stop") stays
  focusable: `aria-disabled`, never `disabled`, which drops focus to the top of
  the page. Astryx's buttons do this; turn a list's pages with its `Pagination`.
- Focus never moves by itself on page load or on input (no `autoFocus`; lint).
  Receiving focus or changing a value never navigates or submits.

### 3. Visible focus that is never hidden (2.4.7, 2.4.11, 1.4.11)

- Every focusable element shows a focus indicator with 3:1 contrast. Astryx
  draws a 2px `--color-accent` outline with a 3px offset: keep it.
- A field shows focus on its frame: the border turns accent. A field with a
  status keeps the status colour there, so it gets a 2px accent ring inside
  the border instead (`globals.css` section 11b; Astryx's own is 1.2:1).
- Custom focus styles use the full-strength ring: `focus-visible:outline-2`,
  `focus-visible:outline-offset-2`, `focus-visible:outline-ring`. Never an
  alpha ring (`ring-ring/50`, the legacy shadcn halo, is about 2:1 on white)
  and never `outline-none` without a replacement.
- The focused element is never covered by sticky or docked UI: the header, the
  docked chat composer, toolbars, toasts, cookie-style banners. Give the scroll
  container padding for them (`scroll-pt-*`, `scroll-pb-*` equal to the sticky
  element's height) so Tab and `focus()` scroll the element into the visible
  part. Check by tabbing through a long list with the sticky UI present. A
  table's pinned column is sticky UI too: the Table wrapper moves a control
  that takes focus under it out beside it. CSS cannot: the browser counts a
  control under the pinned column as visible, so `scroll-margin` never
  applies, and `scroll-padding` also moved the table when a pinned control
  took focus.
- A non-modal sheet over the page owns what it covers. The chat's activity
  sheet (where the side panel cannot sit beside the answer) hides the dock
  under it, pads the conversation's end and `scroll-padding` by its height so
  the answer can be read and focused above it, and makes the rest it covers
  `inert` (`ConversationLayout`'s `sheetOver`).
- Toasts move themselves instead: while they would cover the focused element
  they rise just above it (`src/components/ui/toast-lift.ts`). A docked group
  that should stay clear as a whole while focus is anywhere in it (the chat
  composer) carries `data-clear-of-toasts`. The page scans check it with a
  persistent error toast.

### 4. Target size (2.5.8)

- Every pointer target is at least 24×24 CSS px, or has 24 px of free space
  around it (the spacing exception). Inline links in running text are exempt.
  Astryx element sizes (28/32/36 px) and shadcn `size="icon"` (36 px) pass;
  never go below `size-6` for an icon button.
- **Design standard: 44×44 px on touch layouts** (`pointer: coarse`).
  Astryx controls get it centrally; don't add sizes for them:
  - `eneo-theme.ts` → `adaptations` sets the element sizes
    (`--size-element-sm/md/lg`) to 44 px: buttons (icon-only ones are
    square), menu triggers, tabs, nav items, inputs and selectors. Segmented
    control items and checkbox, radio and switch rows get `min-height: 44px`.
  - `globals.css` (section 6) grows the transparent native input of checkboxes,
    radios and switches to 44 × 44; the theme cannot reach it.
  - A class that fixes a size (`size-10`, `h-8`) overrides the theme; give it
    `pointer-coarse:size-11` or drop it. Custom targets (links styled as
    buttons, legacy shadcn controls) use Tailwind's `pointer-coarse:` variant
    (`pointer-coarse:min-h-11`).
- axe's `target-size` rule in `tests/a11y.spec.ts` checks the 24 px minimum on
  real pages. It does not check the 44 px touch standard: that comes from the
  theme overrides and `globals.css` (guarded by `src/styles/globals-css.test.ts`)
  and is checked by hand at phone width in the manual protocol.

### 5. Colour and contrast (1.4.1, 1.4.3, 1.4.11)

- Colours come only from theme tokens (`eneo/no-raw-color`). The theme's
  foreground/background pairs are verified in light and dark mode by
  `src/theme/eneo-theme.contrast.test.ts`: text 4.5:1, non-text 3:1.
- Text: `text-ax-text`, `-secondary` and `-tertiary` pass on every surface
  (`bg-ax-body`, `-surface`, `-card`, `-popover`, `-muted`, `-sunken`) and
  secondary also on hover, selected and pressed rows. Tertiary is not for
  pressed or stacked states (selected and hovered), muted fills, or
  hover/selected rows on the body, muted or sunken background (the sidebar);
  use secondary there. `text-ax-text-disabled` is only for disabled controls.
- Don't lighten text or icons with opacity (`opacity-60`, `text-ax-text/70`);
  the test can't see alpha modifiers. Use the next token instead.
  `src/test/a11y-source-guards.test.ts` fails on a new one; the few that stay
  are listed there with the reason.
- Form-control boundaries (inputs, selects, checkboxes, radios, switch tracks)
  use `border-ax-border-control` (3:1). Astryx controls and shadcn
  `border-input` get it from the theme. `border-ax-border` and
  `border-ax-border-strong` are decorative: dividers and container edges,
  never the only boundary of a control. A field sits on its row's plain
  surface, never on a pressed, stacked or status tint: the border drops below
  3:1 there.
  The chat composer is the one exception: it keeps the lighter decorative
  border, for a calmer page, and is told apart by its label, its send button
  and its shadow; its edge turns accent while focus is in it.
- Icons that carry meaning use `--color-icon-*` / `text-ax-*` status tokens;
  status dots come from `StatusLabel` / Astryx `StatusDot`.
- Colour is never the only signal: statuses have text (`StatusLabel`), links
  in running text are underlined, errors have text and an icon, selection has
  a check mark or shape, charts have labels or a table.
- The contrast test crosses every foreground token (found by name) with every
  surface and state stack, so a new token is checked without a new pair. A
  combination the app never paints goes in `src/theme/contrast-exemptions.ts`
  with the reason; the test fails on an entry that is no longer needed. Never
  lower a threshold; change the token.

### 6. Zoom, reflow and text spacing (1.3.4, 1.4.4, 1.4.10, 1.4.12)

- Usable at 200% zoom and at 320 CSS px width (1280 px at 400%) without
  scrolling in two directions. Only content that needs two dimensions (data
  tables, code, diagrams) may scroll, inside its own region.
- A data table scrolls; it doesn't squeeze. Give it a min width so no column
  ends up wrapping a letter per line or clipping a control (AGENTS.md →
  Tables).
- No fixed heights on containers with text (`min-h-*`, not `h-*`); sizes in
  `rem`. Never disable pinch zoom or lock orientation.
- Text survives line height 1.5, paragraph spacing 2em, letter spacing 0.12em
  and word spacing 0.16em without clipping. `truncate` / `line-clamp-*` only
  when the full text is reachable another way (detail view, expandable text).

### 7. Motion (2.2.2, 2.3.1, 2.3.3)

- `prefers-reduced-motion` is honoured app-wide (`globals.css`); don't defeat it
  with `!important` animations. Motion is decoration, never the message.
- With reduced motion nothing moves or changes size. The one thing allowed is
  an opacity-only fade of at most 200 ms: Astryx plays one on touch for its
  layers, the SideNav rail and what a disclosure moves as it opens or closes,
  and with a mouse changes at once.
  `tests/motion.spec.ts` measures both.
- Anything that moves, blinks or auto-updates for more than 5 seconds can be
  paused. Nothing flashes more than three times per second.

### 8. Forms (1.3.1, 1.3.5, 2.5.3, 3.3.1–3.3.4, 3.3.7, 3.3.8, 4.1.2)

- Every control has a visible label that is its accessible name (Astryx
  `label` prop, or `<Label htmlFor>`). The accessible name starts with the
  visible text (2.5.3): prefer naming a control by what it shows, with
  `sr-only` words around it, over an `aria-label`; an `aria-label` holds the
  shown words in their order, and words in separate spans have a space between
  them. The page scans run axe's `label-content-name-mismatch`
  (`AXE_PAGE_RULES` in `src/test/wcag.ts`); component tests use
  `expectNameToHoldVisibleText` from `src/test/axe.ts`, since jsdom cannot run
  that rule. A placeholder is a hint, never the label; controls
  without a visible label (search, the chat composer) get a translated
  `aria-label`.
- Related controls are grouped: `<fieldset>` + `<legend>` or `role="group"`
  with `aria-labelledby` (radio groups, checkbox lists).
- Instructions and formats come before the field (`description`,
  `aria-describedby`). Required is the default and unmarked; an optional field
  says "Valfritt" in its label: Astryx `isOptional` inside
  `<FormLayout defaultOptionality="required">`, which also gives every other
  field `aria-required`. Nothing is marked only with `*` or colour.
- Personal data fields have `autoComplete` tokens (`email`, `name`,
  `username`, `current-password`, `new-password`, `one-time-code`; 1.3.5).
- Errors (3.3.1, 3.3.3): on submit, show the error as text at the field (Astryx
  `status="error"` with its message, or `aria-invalid` + `aria-describedby`),
  move focus to the first invalid field or to an error summary, and say how to
  fix it ("Ange en e-postadress, till exempel namn@kommun.se"). Keep what the
  user typed. Render the error before focus moves (`flushSync`), so the field
  is read with it. For a legacy control, `FieldProblem` shows the problem and
  `fieldProblemProps(id, problem)` gives the control `aria-invalid` and the
  `aria-describedby` (`src/components/composites/field-problem.tsx`).
- The submit button stays enabled: a disabled one says nothing about what is
  missing, and a keyboard user can't reach it to find out. Check on submit
  instead. A busy button stays enabled too, so it keeps focus: `aria-busy`
  while the action runs (Astryx `isLoading` with `isInterruptible`; the legacy
  `Button` then shows a spinner), and a second press is ignored.
- Destructive or irreversible actions are confirmed (`ConfirmDialog`) or can
  be undone (3.3.4).
- Redundant entry (3.3.7): never ask for the same information twice in one
  process. Carry it over, prefill it or offer it for selection; going back
  keeps what was entered.
- Accessible authentication (3.3.8): login allows paste and password managers
  (`autoComplete="username"` / `"current-password"`, no paste blocking, no
  split code boxes without paste support) and never requires a cognitive test
  (no puzzle CAPTCHAs, no transcribing characters). SSO is fine.
- Changing a setting never navigates or submits unexpectedly (3.2.2). Autosave
  is fine when its status is announced (`SaveStatus`).

### 9. Dragging and pointer gestures (2.5.1, 2.5.2, 2.5.7)

- Every drag has a single-pointer alternative without dragging: file drop
  zones have a "Välj filer" button (`FileInput`, or a visible button that opens
  the file picker), reorderable lists have move up/down actions, resizable
  panels have buttons or keyboard resizing.
- No path-based or multi-finger gestures without a single-tap alternative.
  Actions fire on release, as native buttons do. An Astryx menu or select list
  opens as it is pressed, as the browser's own select does, and opening runs
  nothing: a row is picked on release, a finger that lifts where it pressed or
  off the rows picks none, and a press outside or Escape closes the list
  (`openMenuByTouch` in `src/test/menus.ts` checks the lift in place, and
  `create-menu.test.tsx` the slide off a row that creates at once).
  `src/test/a11y-source-guards.test.ts` keeps out the legacy Radix menu, which
  gave a finger that slid off no way to cancel.

### 10. Status messages (4.1.3)

- Results of an action that don't move focus are announced politely: saved,
  copied, "3 filer uppladdade", search result counts. Use Astryx `useAnnounce`
  (one shared live region; never a hand-rolled `aria-live`/`role="status"`
  element) or a toast from `@/lib/toast`. While a modal is open, the Toaster
  moves the live regions into it, because everything outside a modal is hidden
  from screen readers.
- An `EmptyState` that appears after load reads itself out. Where a search
  result count already says "Inga träffar", the empty state under it takes
  `isAnnounced={false}`, so the result is read once.
- Urgent errors that block the task use `role="alert"`, sparingly. Loading
  uses `LoadingState` (a `role="status"` region); don't announce every spinner.
- Toasts come only from `@/lib/toast` (`no-restricted-imports` blocks `sonner`
  elsewhere). Errors and warnings stay until closed; every toast has a
  labelled close button; success and info close after 6 s. Don't auto-hide
  information the user must act on (2.2.1).

#### AI chat

- The chat view announces short messages politely through Astryx `useAnnounce`
  (one shared live region, no hand-rolled `aria-live` elements): "Svaret är
  klart" when an answer finishes, the error when generation fails, "Verktyget …
  väntar på godkännande" when a tool needs approval. Use `useAnnounce` for other
  status messages in the app too. Never put `aria-live` on the message list or a
  streaming message: screen readers would read every token.
- The finished answer is readable in browse mode and identified as the
  assistant's message.
- While generating, the send button becomes a stop button in the same place,
  reachable by keyboard and named "Stoppa generering" (Esc may also stop, but
  not only Esc).
- Citations, sources, activity/tool steps and reasoning are real buttons or
  links in reading order, with names that say what they open ("Källa 2:
  <titel>"); expandable parts expose `aria-expanded`.
- Markdown output: tables have header cells, code blocks are named, focusable
  scroll regions with a named copy button, headings fit under the page outline
  (start at `h3`).
- Follow new tokens with scrolling only while the user is at the bottom; never
  move focus into new content. "Scroll to latest" is a named button.
- The composer has a persistent translated accessible name that starts with
  the words of its placeholder ("Fråga {namn}"). Where the primary pointer is
  a mouse or trackpad, Return sends and Shift+Return adds a line; on a touch
  screen Return adds a line, so a half-written question is never sent by a
  tap. ⌘ or Ctrl+Return and Send always send, and Return that commits an input
  method's word never does. The hint is in the field's description, and the
  keys show beside Send where there is a mouse or trackpad. Send is never disabled: what
  stops a question (an empty draft, no connection) is explained at the field
  (`aria-describedby`, `aria-invalid`), announced with `useAnnounce`, and focus stays in the
  field. An estimate that exceeds the context window is a warning, not a stop.

### 11. Images and icons (1.1.1, 4.1.2)

- lucide-react icons are `aria-hidden` by default: keep icons next to text
  decorative.
- Icon-only buttons and links get a translated name that says what happens
  ("Ta bort samling"), via `aria-label` or `sr-only` text.
- Informative images: `alt={t("…")}`. Decorative images: `alt=""`.
  User-uploaded images: the entity or file name.
- Charts have a text alternative: a summary plus the data as a table.
- `EntityAvatar` is decorative next to a visible name; pass `label` when it
  stands alone.

### 12. Language (3.1.1, 3.1.2)

- `<html lang>` follows the use-intl locale (`src/main.tsx`). All UI text,
  including accessible names, alt text, titles and placeholders, comes from
  use-intl (`eneo/no-hardcoded-text`, `eneo/no-literal-accessible-name`).
  Swedish is the default; add every key to `sv` and `en`.
- Text in another language than the page gets `lang`: language names in the
  language picker, quoted foreign text, and model output when its language is
  known.
- Astryx's own strings come from its Swedish catalog through the provider.

### 13. Consistent navigation and help (3.2.3, 3.2.4, 3.2.6)

- Navigation, the profile menu and help (help center, support contact, the
  accessibility statement) sit in the same place and order on every page. The
  shell owns them; screens don't add their own variants. On a phone (below
  768 px, or turned sideways) the drawer's profile row opens Konto, which holds what the profile menu holds
  (decision 22): the same row, in the same place, on every page.
- The same function has the same name and icon everywhere.

### 14. Dialogs, menus and popovers (1.4.13, 2.1.2, 2.4.3, 4.1.2)

- Every dialog is an Astryx `Dialog`, a native modal `<dialog>`: the browser
  makes the rest of the page inert, Esc closes (except `purpose="required"`),
  focus returns to the trigger, and the visible title is the dialog's name.
  The legacy shadcn `Dialog` and `AlertDialog` in `src/components/ui` keep
  their API but render Astryx Dialog, and return focus to the menu button
  when a menu item opened them; the legacy Radix popups inside them (Select,
  Popover, Tooltip) portal into the dialog. Toasts shown while
  any modal is open appear inside it, so they stay visible and announced.
- Let the dialog place initial focus: the title (alert dialogs: Cancel). No
  `autoFocus`; it runs before `showModal()` and does nothing.
- Menus are Astryx `DropdownMenu` or `MoreMenu`: non-modal, opened on
  release, with Enter, Space or ArrowDown, and Escape closes one back onto its
  button. Menus that select something use radio or checkbox items so the
  state is announced (see `ThemeSwitcher`).
- Tooltips only repeat or supplement; essential information is never only in
  a tooltip. Hover and focus content can be dismissed with Esc and hovered.

### 15. Time limits and session expiry (2.2.1)

- A browser session ends when its token expires (`JWT_EXPIRY_TIME`; the
  default 24 hours is beyond the 20 hours WCAG exempts, shorter deployments
  are covered too). The session check names the seconds left
  (`Eneo-Session-Expires-In`) and the seconds the session was issued for
  (`Eneo-Session-Lifetime`), and `BrowserSessionBoundary` opens
  `SessionExpiryDialog` **two minutes** before the end (WCAG asks for at least
  20 seconds; two minutes is the UK government pattern). A session issued for
  less than four minutes is warned for the last half of it, never less than
  20 seconds, so staying signed in leaves time to work before the next
  warning. A page opened with less than that left warns at once; a server
  that does not name the lifetime gets the two minutes.
- The dialog is a `purpose="form"` Astryx `Dialog`. Focus starts on
  "Fortsätt vara inloggad" (the one thing to do, an exception to rule 14's
  title focus), and Esc does the same. Staying renews the session
  (`POST /api/v1/auth/session/extend/`, audited) as often as needed, up to 30
  days after sign-in; other tabs follow the renewal. The visible countdown is
  `aria-hidden`; `useAnnounce` says the time left at 60, 30 and 10 seconds.
- If the time runs out, the page stays: the dialog says so and offers "Logga
  in igen", back to the same page (`next`); Esc puts it away so the page can
  be read and copied. Chat drafts are in `sessionStorage` and survive sign-in.
  A request refused with 401 still goes to sign-in with `next` at once.
- No other time limits on reading or acting.
- Checked by `src/components/providers/session-expiry.test.tsx`,
  `src/lib/api/refusal.test.ts`, `tests/session-expiry.spec.ts` and the open
  dialog's scan in `tests/a11y.spec.ts`.

### 16. Name, role, value (4.1.2)

- Custom controls expose their state: toggles `aria-pressed`, disclosures
  `aria-expanded` + `aria-controls`, the current page `aria-current="page"`,
  selected tabs `aria-selected` (Astryx and Radix set these).
- Ids are unique (`useId`), and `aria-*` references point at existing elements.
- Don't add ARIA that native HTML already provides.

## Phones and tablets (WCAG2Mobile)

[Guidance on Applying WCAG 2.2 to Mobile Applications](https://www.w3.org/TR/wcag2mobile-22/)
(WCAG2Mobile, a W3C draft note) is written for native apps. web-next is web
content in a mobile browser, so WCAG 2.2 applies to it as it stands; the note
is our list of what changes on a touch device. Where we stand on it:

| Criterion                          | On a phone or tablet                                                   | Here                                                                                                                                                                       |
| ---------------------------------- | ---------------------------------------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| 1.3.4 Orientation                  | All four orientations work, none is locked                             | No lock in the manifest or code; the contract checks phones turned (667 × 300, 844 × 390); at 844 × 390 a turned phone keeps its own layout (`tests/phone-turned.spec.ts`) |
| 1.4.4 Resize text, 1.4.10 Reflow   | Larger system text, 320 px wide                                        | `tests/responsive-text-size.spec.ts` (200% text), the contract at 320 px                                                                                                   |
| 1.4.12 Text spacing                | The reader's own line, letter, word and paragraph spacing              | `tests/responsive-text-size.spec.ts` applies the 1.4.12 values to every screen                                                                                             |
| 2.4.11 Focus not obscured          | A bar fixed to the screen must not hide the focused control            | `DockedActions` publishes its height and the panel reserves it; toasts lift clear (rule 3)                                                                                 |
| 2.5.1, 2.5.7 Gestures and dragging | Every swipe, pinch or drag has a single tap alternative                | Rule 9; no multi-finger or path gesture exists                                                                                                                             |
| 2.5.2 Pointer cancellation         | An action runs on release, so a finger can slide off                   | Native buttons and links; Astryx menus pick on release (rule 9); the few `pointerdown` listeners only track state (a drag handle starts a drag, keys too)                  |
| 2.5.3 Label in name                | Voice Control says what the control shows                              | Rule 8: the visible label is in the accessible name; the page scans run `label-content-name-mismatch`                                                                      |
| 2.5.4 Motion actuation             | Nothing runs on shake or tilt                                          | No device-motion API is used; one that is added needs a button and a way to turn it off                                                                                    |
| 2.5.8 Target size                  | 24 px is the AA floor                                                  | axe checks 24 px; we hold 44 px on a coarse pointer, measured by the contract                                                                                              |
| 1.3.5, 3.3.7, 3.3.8 Forms          | Typing is costly: input purpose, autofill, paste and password managers | `autocomplete`, `inputMode` and `enterKeyHint` on the fields that take typed input (`KEYBOARD` presets); paste is not blocked (rule 8)                                     |
| 4.1.3 Status messages              | A screen reader hears results without focus moving                     | Rule 10                                                                                                                                                                    |

What stays with a person on a device: VoiceOver and TalkBack, Voice Control and
Switch Control, the on-screen keyboard, and a real thumb (the manual protocol,
below).

## How it is enforced

Run from `frontend/apps/web-next`.

| Check                                                | Catches                                                                                        | Runs in                                          |
| ---------------------------------------------------- | ---------------------------------------------------------------------------------------------- | ------------------------------------------------ |
| ESLint `jsx-a11y` (strict set)                       | Static markup errors: click handlers on divs, autofocus, invalid ARIA, labels                  | `bun run lint`, CI "Frontend (web-next)"         |
| ESLint `eneo/no-literal-accessible-name`             | Literal `aria-label`, `alt`, `title`, `placeholder`, Astryx `label`/`tooltip`                  | `bun run lint`, CI "Frontend (web-next)"         |
| ESLint `eneo/no-weak-focus-indicator`                | Translucent focus rings (`ring-ring/50`), `outline-none` without replacement                   | `bun run lint`, CI "Frontend (web-next)"         |
| ESLint `eneo/no-busy-disabled-button`                | Controls that disable themselves while busy (focus drops to the page)                          | `bun run lint`, CI "Frontend (web-next)"         |
| ESLint `no-restricted-imports` (`sonner`)            | Toasts that bypass `@/lib/toast` (and its no-timeout rule for errors)                          | `bun run lint`, CI "Frontend (web-next)"         |
| ESLint `eneo/no-raw-color`, `eneo/no-hardcoded-text` | Raw colours, untranslated text                                                                 | `bun run lint`, CI "Frontend (web-next)"         |
| `src/theme/eneo-theme.contrast.test.ts`              | Any token on any surface and state stack below 4.5:1 (text) or 3:1 (non-text), light and dark  | `bun run test`, CI "Frontend (web-next)"         |
| `src/test/a11y-source-guards.test.ts`                | Text dimmed with `opacity-*` or a `text-*/NN` alpha the token test cannot see                  | `bun run test`, CI "Frontend (web-next)"         |
| Vitest + axe (`src/test/axe.ts`)                     | Component markup: names, roles, ARIA, labels, lists, landmarks                                 | `bun run test`, CI "Frontend (web-next)"         |
| Playwright + axe (`tests/a11y.spec.ts`)              | Real pages in light and dark mode, incl. contrast and target size; skip link                   | `bun run test:e2e`, CI "Frontend E2E (web-next)" |
| `tests/contrast-incomplete.baseline.json`            | More text whose contrast axe could not judge (gradients, images, overlap) per scan than before | `bun run test:e2e`, CI "Frontend E2E (web-next)" |
| `tests/contrast-probe.ts` (UI probe)                 | Text and controls under 4.5:1 or 3:1 where axe gives up, with hover, pressed and focus forced  | `bun run test:e2e`, CI "Frontend E2E (web-next)" |
| `tests/selected-probe.ts` (UI probe)                 | A selected plate darker than its track in dark mode (colour-only cues: review)                 | `bun run test:e2e`, CI "Frontend E2E (web-next)" |
| Playwright CSP fixture (`tests/csp.ts`)              | Any `securitypolicyviolation` on a page an e2e test visits                                     | `bun run test:e2e`, CI "Frontend E2E (web-next)" |
| [Manual protocol](#manual-test-protocol)             | Everything else: focus order, announcements, zoom, reading experience                          | Every PR that changes UI                         |

Both axe checks use the WCAG 2.2 A/AA tags from `src/test/wcag.ts`. Automated
tools find only part of the problems; the manual protocol is not optional.

### ESLint

`eslint.config.mjs` enables `eslint-plugin-jsx-a11y`'s strict set for all
shipped TSX in `src/` (vendored primitives included; tests and the dev-only
chat mock excluded), plus:

- **Added:** `no-aria-hidden-on-focusable`, `lang`.
- **Configured:** `label-has-associated-control` looks three levels deep for
  label text (label + description spans) and treats the shadcn form
  primitives as controls.
- **Relaxed:** `no-noninteractive-tabindex` allows `tabIndex={0}` on
  `role="region"` (named scroll areas, rule 2) and `role="tabpanel"` (the
  WAI-ARIA tabs pattern). Everything else is as strict as upstream.
- Not enabled: `control-has-associated-label` (off in strict; it misreports
  controls inside labels). Button and link names are checked by axe instead.

**Baseline.** Violations that existed when the rules were introduced are
listed in `eslint-suppressions.json` (ESLint bulk suppressions, like
`apps/web`). ESLint ignores exactly that many violations per file and rule; any
new violation fails `bun run lint`. The baseline only shrinks:

- Fix, don't suppress. Never run `eslint --suppress-all` or `--suppress-rule`
  to make a new violation pass.
- After fixing a baselined violation, `bun run lint` fails with "There are
  suppressions left that do not occur anymore". Run
  `bunx eslint --prune-suppressions` and commit the smaller file.

### Component tests (Vitest + axe)

```tsx
// @vitest-environment jsdom
import { expectNoAxeViolations } from "@/test/axe";

const { container } = render(<PageHeader title="Ytor" />);
await expectNoAxeViolations(container); // document.body for open menus and dialogs
```

jsdom has no layout, so the helper skips `color-contrast`, `link-in-text-block`
and `target-size`; the contrast test and the page scans cover those.

### Page scans (Playwright + axe)

`tests/a11y.spec.ts` opens each key route, waits for real content (no
`aria-busy` skeletons left) and fails on any violation, in light and dark
mode. Besides the WCAG 2.2 A/AA tags it enables `page-has-heading-one`,
`landmark-one-main` and `heading-order`. After axe, it fails on any table
column that collapsed to its padding, which axe does not check (rule 6). It
covers the public pages, the chat
(start state, a docked conversation, the activity panel and sheet), the shell
(catalog, collapsed rail, drawer, profile menu, ⌘K palette), spaces
(overview, knowledge, websites, a collection, a create dialog; a space and the
organisation space on a phone and an iPad either way) and admin, on desktop
and at 390 × 844 with touch. One route is skipped with the reason in
the spec: `/deactivated` (needs a suspended tenant). Add a route when you add
a screen. Every e2e spec imports `test`/`expect` from `tests/csp.ts`, so a CSP
violation fails the run. Locally, run it against a dev server with a seeded
backend (see `playwright.config.ts`); in CI it runs on the isolated e2e stack.

`tests/a11y-routes.spec.ts` runs axe on every route of the responsive route
list (phone and iPad, both colour modes), `tests/keyboard-focus.spec.ts` walks
the first 30 Tab stops of each (the skip link first; every stop must look
different focused than blurred, 2.4.7), and `tests/responsive-text-size.spec.ts`
checks 200% text and the 1.4.12 text spacing. A screen added to
`tests/responsive-routes.ts` is covered by all of them.

## Manual test protocol

For every PR that changes UI, on the screens it touches, in light and dark
mode:

1. **Keyboard only.** Unplug the mouse. Tab through everything: every control
   is reachable in a sensible order, shows a visible focus indicator that is
   never hidden behind sticky UI, and works with Enter/Space/arrows/Esc. Open
   and close every dialog and menu: focus is trapped inside and returns to the
   trigger. No keyboard traps.
2. **Screen reader smoke test.** VoiceOver on macOS (Cmd+F5, Safari) and
   iOS/iPadOS for touch layouts; NVDA on Windows (Firefox or Chrome) when you
   can. Check the page title, headings and landmarks (VoiceOver rotor, NVDA
   H/D), every control's name, role and state, and that status messages and
   errors are announced once.
3. **Zoom and reflow.** 200% and 400% browser zoom at 1280 px, and a 320 px
   wide viewport: nothing overlaps or is cut off, no horizontal scrolling
   except inside tables and code.
4. **Text spacing.** Apply the WCAG 1.4.12 spacing (a text-spacing bookmarklet
   or user stylesheet): no clipped or overlapping text.
5. **Reduced motion.** Turn on "Reduce motion" (macOS: System Settings →
   Accessibility → Display): nothing essential is lost, nothing keeps moving.
6. **Forced colours.** Windows contrast themes, or Chrome DevTools → Rendering
   → "Emulate CSS forced-colors: active": focus, control borders, icons and
   selected states stay visible. A state shown only as a background tint needs
   a `forced-colors:` fallback (border or outline). `tests/forced-colors.spec.ts`
   finds the mechanical case on every route: a control whose fill becomes the
   page's colour and that has no border, and a legacy switch with no visible
   state. Fix it once in `globals.css` section 10, not per page.

Write what you checked in the PR's **Accessibility** section.

### Real-device pass (about 30 minutes, before a release that changes touch layouts)

The simulator and emulator cannot run VoiceOver or TalkBack, and a headless browser cannot
show what a screen reader says. Use one iPhone (VoiceOver) and one Android phone (TalkBack),
in Swedish, signed in to a test tenant with a space that has an assistant, an app, a
knowledge collection and a flow.

1. **Start.** Chat start screen: swipe right through everything. Order matches the picture,
   every control says what it is ("Skicka, knapp"), the composer says it is a text field.
2. **Navigate by headings** (VoiceOver rotor → Headings; TalkBack → Headings): a space, an
   assistant editor and Settings each have one h1 and sensible h2s; no screen has two h1s.
3. **A pushed screen.** Open an assistant editor from a list: the Back link reads "Tillbaka
   till ...", focus lands on the new screen's heading, Back returns focus to the row.
4. **A form dialog.** Create a space: the dialog is announced, focus is inside, swiping does
   not reach the page behind, a required field says it is required, an error is read when
   it appears (leave the name empty and submit), Cancel returns focus to the opener.
5. **A bottom bar.** Anywhere with a docked action: it is reachable after the content, it is
   not read twice, and the last row of the page is not hidden behind it.
6. **A picker and a menu.** Open a model picker and a "More actions" menu: options are read
   with their state ("vald"), Escape/Back closes them, focus returns.
7. **Turn the phone** with a dialog open and something typed (sideways and back): the dialog
   is still there, text and focus are kept, nothing is announced twice.
8. **Text size.** Settings → Larger Text / Font size to the largest: the chat start, a
   list, a settings index and a dialog still show every control; nothing is cut off.
9. **Flows.** Start a run with the microphone: the permission prompt, "Spela in", pause and
   resume are named, and the clock is not read every second. Review a run: Godkänn/Avvisa
   are reachable at 320 px wide.
10. **Write what you heard** in the PR's **Accessibility** section: device, OS version,
    screen reader and anything that was announced wrongly, twice or not at all.

## Exceptions

Fix rather than suppress. If a violation can't be fixed in the PR (an Astryx or
Radix bug, or a fix the product owner has deferred), open an issue labelled
`a11y` and add a narrow, explained exception:

- ESLint: `// eslint-disable-next-line <rule> -- <reason> <issue link>` (in
  JSX: `{/* eslint-disable-next-line <rule> -- <reason> <issue link> */}`).
- Vitest: `expectNoAxeViolations(container, { disableRules: { "<rule>": "<reason> <issue link>" } })`.
- Playwright: the scan's `exclude` / `disableRules` options in
  `tests/a11y.spec.ts` (`{ "<selector or rule>": "<reason> <issue link>" }`).
  The helpers reject an empty reason or a missing issue link, in Vitest and
  Playwright alike (`assertDocumented` in `src/test/wcag.ts`).

Never lower a contrast threshold, add entries to `eslint-suppressions.json`, or
switch a rule off in `eslint.config.mjs` without changing this file in the
same PR and explaining why. Open `a11y` issues and the lint baseline are the
list of known deviations for the accessibility statement.

## Accessibility statement (tillgänglighetsredogörelse)

DOS-lagen and Digg's regulations require every organisation that offers a
digital service to publish an accessibility statement: its compliance status,
known deviations, how to report problems and how to contact Digg. The
organisation that deploys Eneo owns and publishes it, since each deployment is
that organisation's service.

web-next links to it when `ACCESSIBILITY_STATEMENT_URL` is set (see
[README](README.md#environment)): "Tillgänglighetsredogörelse" on the login
page and in the profile menu, and on a phone on Konto, which the drawer's
profile row opens. When the navigation changes, the link moves with it and
stays in the same place on every page.
