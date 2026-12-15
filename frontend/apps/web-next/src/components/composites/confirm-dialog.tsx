import { Button } from "@astryxdesign/core/Button";
import { Heading } from "@astryxdesign/core/Heading";
import { Spinner } from "@astryxdesign/core/Spinner";
import { useMediaQuery, useMergedRefs, useScrollableArea } from "@astryxdesign/core/hooks";
import { Layout, LayoutContent, LayoutFooter, Stack } from "@astryxdesign/core/Layout";
import { Text } from "@astryxdesign/core/Text";
import { useTranslations } from "use-intl";
import { revealProblems } from "@/components/composites/field-problem";
import {
  cloneElement,
  isValidElement,
  useId,
  useLayoutEffect,
  useRef,
  useState,
  type MouseEvent,
  type ReactElement,
  type ReactNode,
  type Ref,
  type RefObject
} from "react";
import { createPortal } from "react-dom";
import { Dialog } from "@/components/astryx/dialog";
import { TextInput } from "@/components/astryx/text-input";
import { KEYBOARD } from "@/components/astryx/keyboard-hints";
import { confirmationMatches } from "./confirmation-match";

/** Astryx AlertDialog's breakpoint for stacking its actions. */
const SMALL_SCREEN_QUERY = "(max-width: 640px)";

type ConfirmSurfaceProps = {
  open: boolean;
  /** Asked to close (Escape or Cancel); the owner decides. */
  onRequestClose: () => void;
  title: string;
  description: string;
  confirmLabel: string | null;
  /** The way back, when "Avbryt" would read as the action (an editor's own "Avbryt" opened it). */
  cancelLabel?: string;
  variant: "default" | "destructive";
  busy: boolean;
  onConfirm: () => void;
  dialogId: string;
  triggerRef: RefObject<HTMLElement | null>;
  /** Warnings that belong to the description: read out with it. */
  notices?: readonly string[];
  children?: ReactNode;
};

/**
 * The alert dialog both confirmations render: Astryx AlertDialog's anatomy
 * (role "alertdialog", the title and the consequence linked, no dismissal
 * from the backdrop, Escape cancels, Cancel focused on open, the destructive
 * action above Cancel on narrow screens) composed from Astryx Dialog, since
 * AlertDialog takes no field and disables its action while it loads. Busy, the
 * confirm button keeps its label with a spinner beside it (Astryx's
 * `isLoading` swaps the label for a 14 px spinner, which reads as an empty
 * button while a slow action runs), stays enabled so it keeps focus, and
 * ignores a press; Cancel waits.
 *
 * Mounted in <body> on first open and kept after it closes, so Astryx can
 * close it and return focus. The native closed dialog also keeps its content;
 * removing a focused action before close races the page's focus rescue.
 */
function ConfirmSurface({
  open,
  onRequestClose,
  title,
  description,
  confirmLabel,
  cancelLabel,
  variant,
  busy,
  onConfirm,
  dialogId,
  triggerRef,
  notices = [],
  children
}: ConfirmSurfaceProps) {
  const t = useTranslations();
  const titleId = useId();
  const descriptionId = useId();
  const isSmallScreen = useMediaQuery(SMALL_SCREEN_QUERY);
  // LayoutContent alone can leave a long explanation out of the tab order.
  // Give it a named keyboard stop only when the available height clips it.
  const { getViewportProps, getContentProps } = useScrollableArea({
    axis: "block",
    keyboardAccess: { owner: "viewport", role: "region", label: title },
    overscroll: "contain"
  });
  const [mounted, setMounted] = useState(open);
  if (open && !mounted) setMounted(true);

  // The owner can withdraw the action while it has focus. Leave one way
  // out and focus it, including when the old confirmation button went away.
  const notice = confirmLabel === null;
  const cancelRef = useRef<HTMLButtonElement>(null);
  useLayoutEffect(() => {
    if (open && notice) cancelRef.current?.focus();
  }, [open, notice]);

  if (!mounted) return null;

  const cancel = (
    <Button
      key="cancel"
      ref={cancelRef}
      variant={notice ? "primary" : "ghost"}
      label={cancelLabel ?? (notice ? t("close") : t("cancel"))}
      // The dialog is already open when a confirmation is withdrawn.
      // Give the remaining button the reason even without a dialog re-entry.
      aria-describedby={notice ? descriptionId : undefined}
      // eslint-disable-next-line eneo/no-busy-disabled-button -- the dismiss button, named by the caller; it waits while the action runs, whose own button holds the focus.
      isDisabled={busy}
      width={isSmallScreen ? "100%" : undefined}
      onClick={onRequestClose}
      // Astryx Dialog focuses [data-autofocus] after showModal(): the least
      // destructive choice, whatever the visual order.
      data-autofocus=""
    />
  );
  const action = notice ? null : (
    <Button
      key="action"
      variant={variant === "destructive" ? "destructive" : "primary"}
      label={confirmLabel}
      // Hidden from assistive tech: aria-busy carries the state, and the
      // spinner's own "Loading" would join the button's name.
      icon={busy ? <Spinner size="sm" shade="inherit" aria-hidden="true" /> : undefined}
      aria-busy={busy || undefined}
      width={isSmallScreen ? "100%" : undefined}
      onClick={() => {
        if (!busy) onConfirm();
      }}
    />
  );

  return createPortal(
    <Dialog
      id={dialogId}
      isOpen={open}
      triggerRef={triggerRef}
      onOpenChange={(next) => {
        if (!next) onRequestClose();
      }}
      // Escape closes; a click on the backdrop never does.
      purpose="form"
      role="alertdialog"
      aria-labelledby={titleId}
      aria-describedby={descriptionId}
      width={440}
    >
      <Layout
        content={
          <LayoutContent
            isScrollable={false}
            {...getViewportProps<HTMLDivElement>({
              className:
                "focus-visible:outline-ring focus-visible:outline-2 focus-visible:-outline-offset-2"
            })}
          >
            <div {...getContentProps<HTMLDivElement>({ className: "flex flex-col gap-4" })}>
              <div className="flex flex-col gap-2 wrap-anywhere">
                <Heading level={2} id={titleId}>
                  {title}
                </Heading>
                <Text type="body" color="secondary" as="p" id={descriptionId}>
                  {description}
                  {notices.map((notice) => (
                    <span
                      key={notice}
                      className="bg-ax-warning-muted text-ax-text mt-3 block rounded-lg px-3 py-2"
                    >
                      {notice}
                    </span>
                  ))}
                </Text>
              </div>
              {children}
            </div>
          </LayoutContent>
        }
        footer={
          <LayoutFooter>
            <Stack
              direction={isSmallScreen ? "vertical" : "horizontal"}
              gap={2}
              hAlign={isSmallScreen ? "stretch" : "end"}
              wrap={isSmallScreen ? "nowrap" : "wrap"}
            >
              {isSmallScreen ? [action, cancel] : [cancel, action]}
            </Stack>
          </LayoutFooter>
        }
      />
    </Dialog>,
    document.body
  );
}

/**
 * Controlled confirmation dialog without a trigger, for actions launched from
 * dropdown menus (the menu closes before the dialog opens) and every other
 * confirmation a caller opens itself. While `pending`, neither Cancel, Escape
 * nor an outside click closes it, and the confirm button stays enabled (so it
 * keeps focus) but ignores a press. `children` renders under the description
 * (an impact or risk list, a hint). `notices` are warnings that belong to the
 * description, so the dialog announces them with it. `returnFocusRef` names where
 * focus goes back when nothing focused opened it (a field whose blur asked, after
 * a click elsewhere).
 */
export function ConfirmDialogControlled({
  open,
  onOpenChange,
  title,
  description,
  confirmLabel,
  cancelLabel,
  variant = "destructive",
  pending,
  onConfirm,
  notices = [],
  children,
  returnFocusRef
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  title: string;
  description: string;
  /** Null withdraws a confirmation that no longer applies, leaving only Close. */
  confirmLabel: string | null;
  cancelLabel?: string;
  variant?: "default" | "destructive";
  pending?: boolean;
  onConfirm: () => void;
  notices?: readonly string[];
  children?: ReactNode;
  returnFocusRef?: RefObject<HTMLElement | null>;
}) {
  const dialogId = useId();
  const noTrigger = useRef<HTMLElement | null>(null);
  return (
    <ConfirmSurface
      open={open}
      onRequestClose={() => {
        if (!pending) onOpenChange(false);
      }}
      title={title}
      description={description}
      confirmLabel={confirmLabel}
      cancelLabel={cancelLabel}
      variant={variant}
      busy={pending ?? false}
      onConfirm={onConfirm}
      dialogId={dialogId}
      triggerRef={returnFocusRef ?? noTrigger}
      notices={notices}
    >
      {children}
    </ConfirmSurface>
  );
}

type TriggerProps = {
  type?: string;
  onClick?: (event: MouseEvent<HTMLElement>) => void;
  ref?: Ref<HTMLElement>;
};

/**
 * The caller's trigger (one element that passes `onClick`, `ref` and ARIA
 * attributes to its button, as Radix's `asChild` asked) wired to open the
 * dialog: type="button" unless it has its own, so it never submits a form.
 */
function DialogTrigger({
  trigger,
  open,
  dialogId,
  triggerRef,
  onOpen
}: {
  trigger: ReactNode;
  open: boolean;
  dialogId: string;
  triggerRef: RefObject<HTMLElement | null>;
  onOpen: () => void;
}) {
  const element = isValidElement<TriggerProps>(trigger) ? trigger : null;
  const ref = useMergedRefs(element?.props.ref, triggerRef);
  if (!element) return trigger;
  return cloneElement(element as ReactElement<TriggerProps & Record<string, unknown>>, {
    type: element.props.type ?? "button",
    "aria-haspopup": "dialog",
    "aria-expanded": open,
    "aria-controls": open ? dialogId : undefined,
    ref,
    onClick: (event: MouseEvent<HTMLElement>) => {
      element.props.onClick?.(event);
      if (event.defaultPrevented) return;
      // Safari does not focus a button on click: focused, it is where focus
      // returns when the dialog closes.
      event.currentTarget.focus();
      onOpen();
    }
  });
}

/**
 * Confirmation dialog for destructive actions. With `confirmValue` set, the
 * user must type it (e.g. the resource name): confirming without it says so at
 * the field, which takes focus. While the action runs it cannot be closed and
 * the confirm button keeps focus; when it fails (the caller reports the error)
 * the dialog stays open with what the user typed. `children` renders under the
 * description (what will be lost).
 */
export function ConfirmDialog({
  trigger,
  title,
  description,
  confirmLabel,
  confirmValue,
  confirmValueLabel,
  pending = false,
  onConfirm,
  children
}: {
  trigger: ReactNode;
  title: string;
  description: string;
  confirmLabel: string;
  confirmValue?: string;
  confirmValueLabel?: string;
  pending?: boolean;
  onConfirm: () => void | Promise<unknown>;
  children?: ReactNode;
}) {
  const t = useTranslations();
  const dialogId = useId();
  const triggerRef = useRef<HTMLElement | null>(null);
  const [open, setOpen] = useState(false);
  const [typed, setTyped] = useState("");
  const [running, setRunning] = useState(false);
  const [submitted, setSubmitted] = useState(false);
  const inputRef = useRef<HTMLInputElement>(null);
  const busy = pending || running;
  const blocked = confirmValue !== undefined && !confirmationMatches(typed, confirmValue);
  const problem =
    submitted && blocked ? t("form_problem_confirm_mismatch", { value: confirmValue }) : null;

  function close() {
    setOpen(false);
    setTyped("");
    setSubmitted(false);
  }

  async function confirm() {
    if (busy) return;
    if (blocked) {
      revealProblems(() => setSubmitted(true), inputRef.current);
      return;
    }
    setRunning(true);
    try {
      await onConfirm();
    } catch {
      // The caller reports the failure (a toast from its mutation); keep the
      // dialog open so the user can retry or cancel.
      return;
    } finally {
      setRunning(false);
    }
    close();
  }

  return (
    <>
      <DialogTrigger
        trigger={trigger}
        open={open}
        dialogId={dialogId}
        triggerRef={triggerRef}
        onOpen={() => setOpen(true)}
      />
      <ConfirmSurface
        open={open}
        onRequestClose={() => {
          if (!busy) close();
        }}
        title={title}
        description={description}
        confirmLabel={confirmLabel}
        variant="destructive"
        busy={busy}
        onConfirm={() => void confirm()}
        dialogId={dialogId}
        triggerRef={triggerRef}
      >
        {children}
        {confirmValue !== undefined ? (
          <TextInput
            ref={inputRef}
            label={confirmValueLabel ?? confirmValue}
            value={typed}
            placeholder={confirmValue}
            autoComplete="off"
            {...KEYBOARD.identifier}
            onChange={setTyped}
            status={problem ? { type: "error", message: problem } : undefined}
          />
        ) : null}
      </ConfirmSurface>
    </>
  );
}
