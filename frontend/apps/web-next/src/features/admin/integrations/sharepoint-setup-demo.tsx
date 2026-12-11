import { useState } from "react";
import { SharePointAppConfigDialog } from "./sharepoint-app-config-dialog";
import { SharePointAppDeleteDialog } from "./sharepoint-app-delete-dialog";
import { SharePointDemoButton, type SetupScenario } from "@/features/integrations/sharepoint-demo";
import {
  demoSourceHref,
  useSharePointDemoSource
} from "@/features/integrations/sharepoint-demo-source";
import { useSearchParams } from "@/lib/navigation";

export function SharePointSetupDemoLauncher() {
  const params = useSearchParams();
  const [open, setOpen] = useState(params.get("sharepoint_fixture") === "recovery");
  return (
    <>
      <SharePointDemoButton setup onClick={() => setOpen(true)} />
      {open && (
        <SharePointSetupDemo
          sourceHref={demoSourceHref(params.get("space"))}
          onClose={() => setOpen(false)}
        />
      )}
    </>
  );
}

function SharePointSetupDemo({ onClose, sourceHref }: { onClose: () => void; sourceHref: string }) {
  const source = useSharePointDemoSource();
  const [scenario, setScenario] = useState<SetupScenario>(
    source.state === "needs-setup" ? "fresh" : "configured"
  );
  const [deleting, setDeleting] = useState(false);
  return (
    <>
      <SharePointAppConfigDialog
        key={scenario}
        open={!deleting}
        onOpenChange={(next) => {
          if (!next) onClose();
        }}
        demo={{ scenario, setScenario, onConnected: source.connect, sourceHref }}
        onRequestDelete={() => setDeleting(true)}
      />
      {deleting && (
        <SharePointAppDeleteDialog
          simulate
          open
          onOpenChange={() => setDeleting(false)}
          onDeleted={() => {
            source.reset();
            onClose();
          }}
        />
      )}
    </>
  );
}
