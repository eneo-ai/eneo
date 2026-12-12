// @vitest-environment jsdom
import { act, fireEvent, screen, waitFor } from "@testing-library/react";
import { useRef, useState } from "react";
import { describe, expect, it } from "vitest";
import { useFocusRescue } from "@/lib/focus-rescue";
import { renderInApp } from "@/test/render";
import { AlertDialog } from "./alert-dialog";
import { Dialog, DialogHeader } from "./dialog";

/**
 * A list whose rows are removed through a dialog. The list chose its heading for focus
 * (useFocusRescue); Astryx, left alone, focuses a stand-in for the removed button instead.
 */
function DeletableList({ kind }: { kind: "Dialog" | "AlertDialog" }) {
  const [rows, setRows] = useState(["Anna", "Per", "Siv"]);
  const [deleting, setDeleting] = useState<string | null>(null);
  const heading = useRef<HTMLHeadingElement>(null);
  const rescue = useFocusRescue();

  function remove() {
    setRows((current) => current.filter((row) => row !== deleting));
    setDeleting(null);
    rescue(heading.current);
  }
  function onOpenChange(open: boolean) {
    if (!open) setDeleting(null);
  }

  return (
    <>
      <h2 ref={heading} tabIndex={-1}>
        Användare
      </h2>
      <ul>
        {rows.map((row) => (
          <li key={row}>
            <button type="button" onClick={() => setDeleting(row)}>
              Radera {row}
            </button>
          </li>
        ))}
      </ul>
      {kind === "AlertDialog" ? (
        <AlertDialog
          isOpen={deleting !== null}
          onOpenChange={onOpenChange}
          title="Radera användare"
          description="Användaren tas bort."
          actionLabel="Ta bort"
          cancelLabel="Avbryt"
          onAction={remove}
        />
      ) : (
        <Dialog isOpen={deleting !== null} onOpenChange={onOpenChange} purpose="form">
          <DialogHeader title="Radera användare" />
          <button type="button" onClick={remove}>
            Ta bort
          </button>
        </Dialog>
      )}
    </>
  );
}

describe.each(["Dialog", "AlertDialog"] as const)("%s", (kind) => {
  const role = kind === "AlertDialog" ? "alertdialog" : "dialog";

  it("lets the page's own target take focus when the dialog removed what opened it", async () => {
    renderInApp(<DeletableList kind={kind} />);
    const opener = screen.getByRole("button", { name: "Radera Per" });
    opener.focus();
    fireEvent.click(opener);
    const dialog = await screen.findByRole(role, { name: "Radera användare" });

    fireEvent.click(screen.getByRole("button", { name: "Ta bort" }));

    await waitFor(() => expect(dialog.hasAttribute("open")).toBe(false));
    expect(screen.queryByRole("button", { name: "Radera Per" })).toBeNull();
    await waitFor(() =>
      expect(document.activeElement).toBe(screen.getByRole("heading", { name: "Användare" }))
    );
  });

  it("returns focus to the opener when it is still there", async () => {
    renderInApp(<DeletableList kind={kind} />);
    const opener = screen.getByRole("button", { name: "Radera Per" });
    opener.focus();
    fireEvent.click(opener);
    const dialog = await screen.findByRole(role, { name: "Radera användare" });

    fireEvent.keyDown(dialog, { key: "Escape" });

    await waitFor(() => expect(dialog.hasAttribute("open")).toBe(false));
    await waitFor(() => expect(document.activeElement).toBe(opener));
  });
});

function ProgrammaticDialog({ isOpen }: { isOpen: boolean }) {
  const trigger = useRef<HTMLButtonElement>(null);
  return (
    <>
      <button ref={trigger} type="button">
        Visa utdrag
      </button>
      <Dialog isOpen={isOpen} onOpenChange={() => {}} triggerRef={trigger}>
        <DialogHeader title="Utdrag" />
      </Dialog>
    </>
  );
}

it("returns focus to its trigger when nothing else says what opened it", async () => {
  const { rerender } = renderInApp(<ProgrammaticDialog isOpen={false} />);
  expect(document.activeElement).toBe(document.body);

  rerender(<ProgrammaticDialog isOpen />);
  const dialog = await screen.findByRole("dialog", { name: "Utdrag" });
  await act(async () => rerender(<ProgrammaticDialog isOpen={false} />));

  await waitFor(() => expect(dialog.hasAttribute("open")).toBe(false));
  await waitFor(() =>
    expect(document.activeElement).toBe(screen.getByRole("button", { name: "Visa utdrag" }))
  );
});
