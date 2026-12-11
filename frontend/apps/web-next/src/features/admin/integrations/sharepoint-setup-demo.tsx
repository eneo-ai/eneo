import { useState } from "react";
import { SharePointAppConfigDialog } from "./sharepoint-app-config-dialog";
import { SharePointAppDeleteDialog } from "./sharepoint-app-delete-dialog";
import type { SetupScenario } from "@/features/integrations/sharepoint-demo";

export function SharePointSetupDemo({ onClose }: { onClose: () => void }) {
  const [scenario, setScenario] = useState<SetupScenario>("fresh");
  const [deleting, setDeleting] = useState(false);
  return (
    <>
      <SharePointAppConfigDialog
        key={scenario}
        open={!deleting}
        onOpenChange={(next) => {
          if (!next) onClose();
        }}
        demo={{ scenario, setScenario }}
        onRequestDelete={() => setDeleting(true)}
      />
      {deleting && (
        <SharePointAppDeleteDialog
          simulate
          open
          onOpenChange={() => setDeleting(false)}
          onDeleted={onClose}
        />
      )}
    </>
  );
}
