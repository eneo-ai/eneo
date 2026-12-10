import {
  AppShellMobileContext,
  type AppShellMobileContextValue
} from "@astryxdesign/core/AppShell";
import { useHotkeys, useMediaQuery } from "@astryxdesign/core/hooks";
import { usePathname } from "@/lib/navigation";
import { useTranslations } from "use-intl";
import { AnimatedLayoutScope } from "@/components/astryx/collapsible";
import { lazy, Suspense, useCallback, useEffect, useId, useMemo, useRef, useState } from "react";
import { OperationalMessagesBanner } from "@/features/operational-messages/operational-messages-banner";
import { CreateSpaceDialog } from "@/features/spaces/create-space-dialog";
import { PHONE_SCREEN_QUERY, useTouchTablet } from "@/lib/hooks/use-media-match";
import { cn } from "@/lib/utils";
import { ConnectionAnnouncer, ConnectionBanner } from "./connection-banner";
import { MobileTopBar } from "./mobile-top-bar";
import { isAdminRoute, OPEN_NAV_EVENT, sideNavKind, type NavVariant } from "./routes";
import { isOtherDialogOpen, ShellContext, type ShellContextValue } from "./shell-context";
import { DesktopSideNav, MobileNavDrawer, useSideNavRail } from "./side-nav";
import { TopBar } from "./top-bar";

// Loaded the first time the palette opens: nothing of it ships with page loads.
const ShellCommandPalette = lazy(() => import("./command-palette"));

// On a phone's layout (below 768 px, or a phone turned sideways) the SideNav
// becomes a drawer. The markup mirrors it with the `phone:` and `wide:` variants.

/**
 * The app frame: skip link (first tab stop), the SideNav (from 768 px; an
 * icon rail by default below 1280 px) or the top bar + drawer (phones, held
 * either way: a phone turned sideways is too short for the rail's pages), and
 * the page panel `main#main-content` that pages scroll inside. Also hosts the
 * ⌘K palette and the "Skapa yta" dialog.
 *
 * Not Astryx AppShell: it fixes its own main landmark id and skip link, and
 * web-next's contract is `main#main-content` (ACCESSIBILITY.md rule 1,
 * tests/a11y.spec.ts). Its parts (SideNav, MobileNav, MobileNavToggle and the
 * AppShell mobile context they share) are used as they are.
 *
 * Contract with the chat and pushed screens: their header (the chat's, a
 * `PageBar`) carries `OWN_MOBILE_HEADER` and the top bar gives way to it in
 * CSS; the chat's opens the drawer by dispatching `OPEN_NAV_EVENT` on the
 * window.
 *
 * The mobile navigation context wraps navigation only. The top bar's
 * visibility follows the page header in CSS, including while a page loads.
 */
export function AppShellFrame({
  children,
  sideNavCollapsed
}: {
  children: React.ReactNode;
  /** The stored SideNav choice, read from its cookie by the layout; undefined when none was made. */
  sideNavCollapsed?: boolean;
}) {
  const t = useTranslations();
  const pathname = usePathname();
  const isMobile = useMediaQuery(PHONE_SCREEN_QUERY);
  // A tablet keeps the touch shell: no top bar, the SideNav on every page.
  const tablet = useTouchTablet();
  // A tablet's space header is a chunk of its own (space-frame.tsx): fetch it
  // before the first space page asks for it.
  useEffect(() => {
    if (tablet) void import("@/features/spaces/frame/space-header");
  }, [tablet]);
  const navId = useId();
  const drawerId = useId();
  const rail = useSideNavRail(sideNavCollapsed);
  const variant: NavVariant = isAdminRoute(pathname) ? "admin" : "main";
  // From 768 px the sidebar holds the place the page is in, as in Svelte; some pages have none.
  const sideNav = sideNavKind(pathname);

  const [navOpen, setNavOpen] = useState(false);
  const [paletteOpen, setPaletteOpen] = useState(false);
  const [paletteMounted, setPaletteMounted] = useState(false);
  const [createSpaceOpen, setCreateSpaceOpen] = useState(false);

  // Navigating (from any link, not only nav items) or leaving the phone
  // layout closes the drawer. A palette result can stay on the same path
  // (another conversation): the palette closes the drawer itself (onNavigate).
  const [seen, setSeen] = useState({ pathname, isMobile });
  if (seen.pathname !== pathname || seen.isMobile !== isMobile) {
    setSeen({ pathname, isMobile });
    setNavOpen(false);
  }
  const drawerOpen = isMobile && navOpen;

  // Leaving the phone layout (an iPad's split window grown past 768 px) unmounts the
  // drawer or hides the top bar, and with them the focused element: the page
  // takes the focus instead of the document body.
  const mainRef = useRef<HTMLElement>(null);
  const wasMobile = useRef(isMobile);
  useEffect(() => {
    if (wasMobile.current && !isMobile && document.activeElement === document.body) {
      mainRef.current?.focus({ preventScroll: true });
    }
    wasMobile.current = isMobile;
  }, [isMobile]);

  useEffect(() => {
    if (!isMobile) return;
    const openFromChat = () => setNavOpen(true);
    window.addEventListener(OPEN_NAV_EVENT, openFromChat);
    return () => window.removeEventListener(OPEN_NAV_EVENT, openFromChat);
  }, [isMobile]);

  const openPalette = useCallback(() => {
    setPaletteMounted(true);
    setPaletteOpen(true);
  }, []);
  const openFromShortcut = () => {
    if (!isOtherDialogOpen()) openPalette();
  };
  const closePalette = () => setPaletteOpen(false);
  // ⌘K and Ctrl+K toggle the palette. useHotkeys leaves text fields alone,
  // except for closing the palette from its own search field.
  useHotkeys([
    { keys: "meta+k", onPress: openFromShortcut, isDisabled: paletteOpen },
    { keys: "ctrl+k", onPress: openFromShortcut, isDisabled: paletteOpen },
    { keys: "meta+k", onPress: closePalette, isDisabled: !paletteOpen, allowInInputs: true },
    { keys: "ctrl+k", onPress: closePalette, isDisabled: !paletteOpen, allowInInputs: true }
  ]);

  const openCreateSpace = useCallback(() => setCreateSpaceOpen(true), []);
  const closeNav = useCallback(() => setNavOpen(false), []);
  const shell = useMemo<ShellContextValue>(
    () => ({ openPalette, openCreateSpace }),
    [openPalette, openCreateSpace]
  );

  // Astryx's mobile-nav context: MobileNavToggle opens the drawer, SideNavItems
  // in it close it, and SideNav's collapse control stays away on phones.
  const mobileNav = useMemo<AppShellMobileContextValue>(
    () => ({
      isMobile,
      isMobileNavOpen: drawerOpen,
      mobileNavId: drawerId,
      toggleMobileNav: () => setNavOpen((open) => !open),
      openMobileNav: () => setNavOpen(true),
      closeMobileNav: () => setNavOpen(false),
      isMobileNavEnabled: isMobile,
      hasAutoToggle: false
    }),
    [isMobile, drawerOpen, drawerId]
  );

  return (
    <ShellContext value={shell}>
      {/* The page runs under the notch and the home indicator
          (viewport-fit=cover): the frame keeps the top and the sides clear,
          main#main-content the bottom. On phones the surface fills the
          frame, so the strip under the status bar continues the top bar;
          otherwise (wide:) the page panel floats on the body colour. group/shell: the
          top bar hides while the page has its own header. */}
      <div className="group/shell bg-ax-surface wide:bg-ax-body wide:pt-[max(0.5rem,env(safe-area-inset-top,0px))] wide:pr-[max(0.5rem,env(safe-area-inset-right,0px))] wide:pb-[max(0.5rem,env(safe-area-inset-bottom,0px))] wide:pl-[max(0.5rem,env(safe-area-inset-left,0px))] flex h-svh flex-col pt-[env(safe-area-inset-top,0px)] pr-[env(safe-area-inset-right,0px)] pl-[env(safe-area-inset-left,0px)]">
        <a
          href="#main-content"
          className="focus:bg-ax-surface focus:text-ax-text focus:rounded-ax-element focus:border-ax-border-strong focus:shadow-ax-med focus-visible:outline-ring sr-only focus:not-sr-only focus:absolute focus:top-3 focus:left-3 focus:z-50 focus:border focus:px-3 focus:py-2 focus-visible:outline-2 focus-visible:outline-offset-2"
        >
          {t("skip_to_content")}
        </a>
        <AppShellMobileContext value={mobileNav}>
          <MobileTopBar />
        </AppShellMobileContext>
        {/* From 768 px with a mouse, as in the Svelte app: one card holding the
            top bar above the SideNav and the page panel. A tablet keeps the
            SideNav on the body colour beside the page panel, its own card. */}
        <div
          className={
            tablet
              ? "flex min-h-0 flex-1 gap-2"
              : "wide:rounded-ax-page wide:shadow-ax-low wide:border wide:border-ax-border wide:overflow-hidden flex min-h-0 flex-1 flex-col"
          }
        >
          {isMobile || tablet ? null : (
            <TopBar railCollapsed={rail.collapsed} hasSideNav={sideNav !== null} />
          )}
          <div className={tablet ? "contents" : "flex min-h-0 flex-1"}>
            <AppShellMobileContext value={mobileNav}>
              {sideNav === null && !tablet ? null : (
                <div
                  // Pages read the icon rail in CSS (`group-has-[[data-side-nav-rail]]/shell`).
                  // A tablet's rail lists every space: its pages name theirs in their header.
                  data-side-nav-rail={rail.collapsed && !tablet ? "" : undefined}
                  className={cn(
                    "wide:flex wide:flex-col hidden min-h-0 shrink-0",
                    !tablet && "border-ax-border border-e"
                  )}
                >
                  <DesktopSideNav kind={sideNav} navId={navId} rail={rail} />
                </div>
              )}
            </AppShellMobileContext>
            {/* tabIndex -1: the skip link moves focus here, not just the scroll
            position (WCAG 2.4.1); tests/a11y.spec.ts checks it. relative:
            the panel contains what is absolutely positioned in it (visually
            hidden text), which otherwise escapes its scroll box and makes
            the document taller, so the whole shell scrolls. scroll-pt-14:
            while a PageBar sticks to its top, focus and scrollIntoView stop
            below the bar instead of under it (WCAG 2.4.11). The bottom
            likewise keeps clear of a phone's docked action bar
            (DockedActions), which it reserves room for. A disclosure in the
            page glides what follows it inside this panel
            (AnimatedLayoutScope). */}
            <main
              ref={mainRef}
              id="main-content"
              tabIndex={-1}
              className={cn(
                tablet && "rounded-ax-page shadow-ax-low",
                "bg-ax-surface phone:has-[[data-docked-actions]]:scroll-pb-[var(--docked-actions-height,calc(4.5rem+env(safe-area-inset-bottom,0px)))] phone:has-[[data-docked-actions]]:pb-[var(--docked-actions-height,calc(4.5rem+env(safe-area-inset-bottom,0px)))] phone:has-[[data-phone-page-bar]]:scroll-pt-14 wide:pb-0 relative flex min-h-0 min-w-0 flex-1 flex-col overflow-y-auto pb-[env(safe-area-inset-bottom,0px)] focus:outline-none max-lg:has-[[data-page-bar]]:scroll-pt-14"
              )}
            >
              {/* Under the top bar; a page with its own header shows its own
              under that header, and this one gives way. */}
              <ConnectionBanner className="phone:group-has-[[data-own-phone-header]]/shell:hidden group-has-[[data-own-mobile-header]]/shell:hidden" />
              {/* The organisation's operational messages, on every page above its content. */}
              <OperationalMessagesBanner className="shrink-0" />
              <AnimatedLayoutScope containerRef={mainRef}>{children}</AnimatedLayoutScope>
            </main>
          </div>
        </div>
        <ConnectionAnnouncer />
        {isMobile && (
          <AppShellMobileContext value={mobileNav}>
            <MobileNavDrawer variant={variant} isOpen={drawerOpen} onOpenChange={setNavOpen} />
          </AppShellMobileContext>
        )}
        {paletteMounted && (
          <Suspense fallback={null}>
            <ShellCommandPalette
              isOpen={paletteOpen}
              onOpenChange={setPaletteOpen}
              onCreateSpace={openCreateSpace}
              onNavigate={closeNav}
            />
          </Suspense>
        )}
        <CreateSpaceDialog open={createSpaceOpen} onOpenChange={setCreateSpaceOpen} />
      </div>
    </ShellContext>
  );
}
