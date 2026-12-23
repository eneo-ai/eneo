// @vitest-environment jsdom
import { ResourceEditor, EditorSaveBar } from "@/features/spaces/resource-editor";
import { act, cleanup, fireEvent, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { renderInApp } from "@/test/render";
import { expectNoAxeViolations } from "@/test/axe";
import { DESKTOP_VIEWPORT, PHONE_VIEWPORT, setViewport } from "@/test/setup-dom";
import { ResourceAttachmentsSection } from "./resource-attachments-section";

vi.mock("@/lib/navigation", () => import("@/test/navigation"));
const api = vi.hoisted(() => ({ POST: vi.fn(), DELETE: vi.fn() }));
vi.mock("@/lib/api/browser", () => ({ browserApi: api }));
const toastErrors = vi.hoisted(() => vi.fn());
vi.mock("@/lib/api/toast", () => ({ toastApiError: toastErrors }));

afterEach(() => {
  cleanup();
  api.POST.mockReset();
  api.DELETE.mockReset();
  toastErrors.mockReset();
  vi.restoreAllMocks();
});

function Files({
  onSave,
  ...props
}: React.ComponentProps<typeof ResourceAttachmentsSection> & {
  onSave: (files: unknown) => Promise<unknown>;
}) {
  return (
    <ResourceEditor save={(changes) => onSave(changes.attachments)}>
      <ResourceAttachmentsSection {...props} />
      <EditorSaveBar />
    </ResourceEditor>
  );
}

const first = {
  id: "first",
  name: "First.txt",
  mimetype: "text/plain",
  size: 10,
  inline_text: false
};
const second = {
  id: "second",
  name: "Second.txt",
  mimetype: "text/plain",
  size: 10,
  inline_text: true
};
const restrictions = { accepted_file_types: [], limit: { max_files: 10, max_size: 1000 } };
const attachmentMode = {
  fileReferencesEnabled: true,
  selectedModel: { id: "model", supports_tool_calling: true }
};

it("retains a failed change to a reading mode for explicit retry", async () => {
  const save = vi.fn().mockRejectedValueOnce(new Error("save failed")).mockResolvedValue({});
  renderInApp(
    <Files
      attachments={[first]}
      allowedAttachments={restrictions}
      description="Files"
      attachmentMode={attachmentMode}
      onSave={save}
    />
  );
  expect(screen.getByText("Öppnas vid behov")).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Ändra hur First.txt används" }));
  const inline = screen.getByRole("radio", { name: "Läs in inför varje svar" });
  fireEvent.click(inline);
  expect(save).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", { name: "Spara" }));
  await screen.findByText("Kunde inte spara ändringarna");
  expect(screen.getByText("Läses in inför varje svar")).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Spara" }));
  await waitFor(() => expect(save).toHaveBeenCalledTimes(2));
  expect(save).toHaveBeenLastCalledWith([{ id: "first", inline_text: true }]);
});

it.each([true, false])(
  "new uploads use the owning resource's reading default (assistant=%s)",
  async (assistant) => {
    const save = vi.fn().mockResolvedValue({});
    api.POST.mockResolvedValue({
      data: {
        id: "uploaded",
        name: "new.txt",
        mimetype: "text/plain",
        size: 4,
        has_download_reference: true
      },
      response: new Response("{}")
    });
    const { container } = renderInApp(
      <Files
        attachments={[]}
        allowedAttachments={{
          accepted_file_types: [{ mimetype: "text/plain", size_limit: 1000, extensions: [".txt"] }],
          limit: restrictions.limit
        }}
        description="Files"
        attachmentMode={
          assistant
            ? {
                fileReferencesEnabled: true,
                selectedModel: { id: "model", supports_tool_calling: true }
              }
            : undefined
        }
        onSave={save}
      />
    );
    fireEvent.change(container.querySelector('input[type="file"]')!, {
      target: { files: [new File(["test"], "new.txt", { type: "text/plain" })] }
    });
    fireEvent.click(await screen.findByRole("button", { name: "Spara" }));
    await waitFor(() =>
      expect(save).toHaveBeenCalledWith([
        assistant ? { id: "uploaded", inline_text: false } : { id: "uploaded" }
      ])
    );
  }
);

it("blocks save during upload and only cleans up newly uploaded files on discard", async () => {
  const save = vi.fn();
  const upload = Promise.withResolvers<unknown>();
  api.POST.mockReturnValueOnce(upload.promise);
  vi.spyOn(window, "confirm").mockReturnValue(true);
  const { container } = renderInApp(
    <Files
      attachments={[first, second]}
      allowedAttachments={{
        ...restrictions,
        accepted_file_types: [{ mimetype: "text/plain", extensions: [".txt"], size_limit: 1000 }]
      }}
      description="Files"
      onSave={save}
    />
  );
  fireEvent.click(screen.getByRole("button", { name: "Ta bort Second.txt" }));
  const saveButton = screen.getByRole("button", { name: "Spara" });
  fireEvent.change(container.querySelector('input[type="file"]')!, {
    target: { files: [new File(["test"], "new.txt", { type: "text/plain" })] }
  });
  fireEvent.click(saveButton);
  await act(async () =>
    upload.resolve({
      data: { id: "new", name: "new.txt", mimetype: "text/plain", size: 4 },
      response: new Response("{}")
    })
  );
  expect(screen.getByText("new.txt")).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Kassera" }));
  expect(save).not.toHaveBeenCalled();
  expect(screen.queryByText("new.txt")).toBeNull();
  expect(screen.getByText("Second.txt")).toBeTruthy();
  expect(api.DELETE).toHaveBeenCalledExactlyOnceWith("/api/v1/files/{id}/", {
    params: { path: { id: "new" } }
  });
});

it("formats compact token counts in the UI language", () => {
  renderInApp(
    <Files
      attachments={[{ ...first, token_count: 1200 }]}
      allowedAttachments={restrictions}
      description="Files"
      onSave={vi.fn()}
    />
  );
  expect(screen.getByText(/1,2\s+tn/)).toBeTruthy();
});

it("preserves an existing on-demand read mode when another attachment is removed", async () => {
  const save = vi.fn().mockResolvedValue({});
  renderInApp(
    <Files
      attachments={[first, second]}
      allowedAttachments={restrictions}
      description="Files"
      onSave={save}
    />
  );
  fireEvent.click(screen.getByRole("button", { name: "Ta bort Second.txt" }));
  expect(save).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", { name: "Spara" }));
  await waitFor(() => expect(save).toHaveBeenCalledWith([{ id: "first", inline_text: false }]));
});

it("adopts a read mode changed in the other frontend before the next save", async () => {
  const save = vi.fn().mockResolvedValue({});
  const props = { allowedAttachments: restrictions, description: "Files", onSave: save };
  const view = renderInApp(
    <Files {...props} attachments={[{ ...first, inline_text: true }, second]} />
  );
  view.rerender(<Files {...props} attachments={[first, second]} />);
  fireEvent.click(screen.getByRole("button", { name: "Ta bort Second.txt" }));
  expect(save).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", { name: "Spara" }));
  await waitFor(() => expect(save).toHaveBeenCalledWith([{ id: "first", inline_text: false }]));
});

it.each([
  [
    "image",
    { ...first, mimetype: "image/png" },
    attachmentMode,
    /Den här filtypen läses in direkt/
  ],
  [
    "original",
    { ...first, has_download_reference: false },
    attachmentMode,
    /saknar ett lagrat original/
  ],
  [
    "deployment",
    first,
    { ...attachmentMode, fileReferencesEnabled: false },
    /Filåtkomst vid behov är inte tillgänglig/
  ],
  ["model", first, { ...attachmentMode, selectedModel: null }, /Välj en modell med verktygsstöd/],
  [
    "tools",
    first,
    { ...attachmentMode, selectedModel: { id: "model", supports_tool_calling: false } },
    /Den valda modellen saknar verktygsstöd/
  ]
] as const)(
  "explains the effective inline fallback and unavailable on-demand mode: %s",
  async (_name, file, mode, reason) => {
    const { container } = renderInApp(
      <Files
        attachments={[{ ...file, inline_text: true }]}
        allowedAttachments={restrictions}
        description="Files"
        attachmentMode={mode}
        onSave={vi.fn()}
      />
    );
    expect(screen.getByText("Läses in inför varje svar")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Ändra hur First.txt används" }));
    expect(screen.getByText(reason)).toBeTruthy();
    expect(
      (screen.getByRole("radio", { name: "Öppna vid behov" }) as HTMLInputElement).disabled
    ).toBe(true);
    if (_name === "tools") await expectNoAxeViolations(container);
  }
);

it("drops rapid opposite changes without a request", async () => {
  const save = vi.fn();
  renderInApp(
    <Files
      attachments={[first]}
      allowedAttachments={restrictions}
      description="Files"
      attachmentMode={attachmentMode}
      onSave={save}
    />
  );
  fireEvent.click(screen.getByRole("button", { name: "Ändra hur First.txt används" }));
  fireEvent.click(screen.getByRole("radio", { name: "Läs in inför varje svar" }));
  fireEvent.click(screen.getByRole("radio", { name: "Öppna vid behov" }));
  await waitFor(() =>
    expect(
      (screen.getByRole("radio", { name: "Öppna vid behov" }) as HTMLInputElement).checked
    ).toBe(true)
  );
  expect(save).not.toHaveBeenCalled();
  expect(screen.queryByRole("button", { name: "Spara" })).toBeNull();
});

it("blocks add, remove and drop during a mode save, then retries with the pending files", async () => {
  let fail!: (error: Error) => void;
  const save = vi
    .fn()
    .mockReturnValueOnce(
      new Promise((_, reject) => {
        fail = reject;
      })
    )
    .mockResolvedValue({});
  api.POST.mockResolvedValue({
    data: { id: "new", name: "new.txt", mimetype: "text/plain", size: 4 },
    response: new Response("{}")
  });
  const { container } = renderInApp(
    <Files
      attachments={[first]}
      allowedAttachments={{
        ...restrictions,
        accepted_file_types: [{ mimetype: "text/plain", extensions: [".txt"], size_limit: 1000 }]
      }}
      description="Files"
      attachmentMode={attachmentMode}
      onSave={save}
    />
  );
  fireEvent.click(screen.getByRole("button", { name: "Ändra hur First.txt används" }));
  fireEvent.click(screen.getByRole("radio", { name: "Läs in inför varje svar" }));
  fireEvent.click(screen.getByRole("button", { name: "Spara" }));
  fireEvent.click(screen.getByRole("button", { name: "Ta bort First.txt" }));
  const input = container.querySelector('input[type="file"]')!;
  const file = new File(["test"], "new.txt", { type: "text/plain" });
  fireEvent.change(input, { target: { files: [file] } });
  fireEvent.drop(screen.getByText("Släpp filer här").parentElement!, {
    dataTransfer: { types: ["Files"], files: [file], items: [] }
  });
  expect(save).toHaveBeenCalledTimes(1);
  expect(api.POST).not.toHaveBeenCalled();
  expect(screen.getByText("First.txt")).toBeTruthy();
  await act(async () => fail(new Error("save failed")));
  fireEvent.change(input, { target: { files: [file] } });
  await screen.findByText("new.txt");
  fireEvent.click(screen.getByRole("button", { name: "Spara" }));
  await waitFor(() => expect(save).toHaveBeenCalledTimes(2));
  expect(save).toHaveBeenLastCalledWith([
    { id: "first", inline_text: true },
    { id: "new", inline_text: false }
  ]);
});

it("keeps existing files unchanged while a native upload is pending", async () => {
  let finish!: (value: unknown) => void;
  api.POST.mockReturnValue(
    new Promise((resolve) => {
      finish = resolve;
    })
  );
  const save = vi.fn().mockResolvedValue({});
  const { container } = renderInApp(
    <Files
      attachments={[first]}
      allowedAttachments={{
        ...restrictions,
        accepted_file_types: [{ mimetype: "text/plain", extensions: [".txt"], size_limit: 1000 }]
      }}
      description="Files"
      attachmentMode={attachmentMode}
      onSave={save}
    />
  );
  fireEvent.click(screen.getByRole("button", { name: "Ändra hur First.txt används" }));
  fireEvent.change(container.querySelector('input[type="file"]')!, {
    target: { files: [new File(["test"], "new.txt", { type: "text/plain" })] }
  });
  fireEvent.click(screen.getByRole("radio", { name: "Läs in inför varje svar" }));
  fireEvent.click(screen.getByRole("button", { name: "Ta bort First.txt" }));
  expect(save).not.toHaveBeenCalled();
  expect((screen.getByRole("radio", { name: "Öppna vid behov" }) as HTMLInputElement).checked).toBe(
    true
  );
  await act(async () =>
    finish({
      data: { id: "new", name: "new.txt", mimetype: "text/plain", size: 4 },
      response: new Response("{}")
    })
  );
  fireEvent.click(await screen.findByRole("button", { name: "Spara" }));
  await waitFor(() =>
    expect(save).toHaveBeenCalledWith([
      { id: "first", inline_text: false },
      { id: "new", inline_text: false }
    ])
  );
});

it("names the file whose upload failed, since the server's message does not", async () => {
  api.POST.mockRejectedValue(new Error("The file is corrupted or malformed"));
  const { container } = renderInApp(
    <Files
      attachments={[first]}
      allowedAttachments={{
        ...restrictions,
        accepted_file_types: [{ mimetype: "text/plain", extensions: [".txt"], size_limit: 1000 }]
      }}
      description="Files"
      attachmentMode={attachmentMode}
      onSave={vi.fn()}
    />
  );
  fireEvent.change(container.querySelector('input[type="file"]')!, {
    target: { files: [new File(["test"], "new.txt", { type: "text/plain" })] }
  });

  await waitFor(() =>
    expect(toastErrors).toHaveBeenCalledExactlyOnceWith(expect.any(Error), expect.any(Function), {
      fileName: "new.txt"
    })
  );
});

it("names the second file when the first uploads and the second fails", async () => {
  api.POST.mockResolvedValueOnce({
    data: { id: "new", name: "first.txt", mimetype: "text/plain", size: 4 },
    response: new Response("{}")
  }).mockRejectedValueOnce(new Error("The file is corrupted or malformed"));
  api.DELETE.mockResolvedValue({ response: new Response(null, { status: 204 }) });
  const { container } = renderInApp(
    <Files
      attachments={[first]}
      allowedAttachments={{
        ...restrictions,
        accepted_file_types: [{ mimetype: "text/plain", extensions: [".txt"], size_limit: 1000 }]
      }}
      description="Files"
      attachmentMode={attachmentMode}
      onSave={vi.fn()}
    />
  );
  fireEvent.change(container.querySelector('input[type="file"]')!, {
    target: {
      files: [
        new File(["test"], "first.txt", { type: "text/plain" }),
        new File(["test"], "second.txt", { type: "text/plain" })
      ]
    }
  });

  await waitFor(() =>
    expect(toastErrors).toHaveBeenCalledExactlyOnceWith(expect.any(Error), expect.any(Function), {
      fileName: "second.txt"
    })
  );
});

it("says 'drop files here' for a mouse and 'attach files from your device' for a touch screen", () => {
  const props = { attachments: [], allowedAttachments: restrictions, description: "Files" };
  setViewport(DESKTOP_VIEWPORT);
  const view = renderInApp(<Files {...props} onSave={vi.fn()} />);
  expect(screen.getByText("Släpp filer här")).toBeTruthy();
  view.unmount();

  setViewport(PHONE_VIEWPORT);
  renderInApp(<Files {...props} onSave={vi.fn()} />);
  expect(screen.getByText("Bifoga filer från din enhet")).toBeTruthy();
  expect(screen.queryByText("Släpp filer här")).toBeNull();
});
