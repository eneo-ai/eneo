import { saveUrl, toastDownloadError } from "@/features/files/signed-file-url";
import { signedOriginalUrl } from "@/features/files/signed-original-url";
import type { PreviewFile } from "@/features/workspace/preview/preview-kind";
import { browserApi } from "@/lib/api/browser";
import { toast } from "@/lib/toast";
import type { SidePanelStore } from "./side-panel-store";

/**
 * Downloads `file` as the reader has it, wherever in the conversation they ask
 * for it. The panel knows which version that is: edits of the open
 * presentation are saved first, and it is the version they became that is
 * fetched. When they cannot be saved nothing older is handed over in its
 * place; the reader is told, and the panel says why.
 */
export async function downloadDocument(
  file: PreviewFile,
  panel: SidePanelStore | null,
  t: (key: string) => string
) {
  try {
    const version = panel ? await panel.settled(file) : file;
    if (!version) {
      toast.error(t("presentation_download_not_saved"));
      return;
    }
    saveUrl(await signedOriginalUrl(browserApi, version.id), version.name);
  } catch (error) {
    toastDownloadError(error, t);
  }
}
