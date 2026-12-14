// @vitest-environment jsdom
import { fireEvent, screen, waitFor } from "@testing-library/react";
import { useState } from "react";
import { expect, it } from "vitest";
import { renderInApp } from "@/test/render";
import { Dialog, DialogContent, DialogTitle } from "./dialog";

/*
 * A file of its own on purpose: the focus tracking is one set of listeners per
 * page (per test file), so only a file's first dialog shows when it starts.
 */

function ControlledDialog() {
  const [open, setOpen] = useState(false);
  return (
    <>
      <button type="button" onClick={() => setOpen(true)}>
        Redigera
      </button>
      <Dialog open={open} onOpenChange={setOpen}>
        <DialogContent>
          <DialogTitle>Byt namn på samlingen</DialogTitle>
        </DialogContent>
      </Dialog>
    </>
  );
}

it("returns focus from the page's first dialog to a button the browser never focused (Safari)", async () => {
  renderInApp(<ControlledDialog />);
  const opener = screen.getByRole("button", { name: "Redigera" });
  // Safari fires the pointer events and the click but leaves focus on <body>.
  fireEvent.pointerDown(opener);
  fireEvent.click(opener);
  expect(document.activeElement).not.toBe(opener);
  const dialog = await screen.findByRole("dialog", { name: "Byt namn på samlingen" });

  fireEvent.keyDown(dialog, { key: "Escape" });

  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  expect(document.activeElement).toBe(opener);
});
