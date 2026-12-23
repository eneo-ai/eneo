import { useState } from "react";
import { IconField, releaseIcon } from "@/components/composites/icon-field";
import { useEditorField, useEditorUpload } from "./resource-editor";

export function EditorIconField({ iconId }: { iconId?: string | null }) {
  const [uploading, setUploading] = useState(false);
  const saving = useEditorUpload("avatar-upload", uploading);
  const icon = useEditorField({
    key: "icon",
    value: iconId ?? null,
    patch: (icon_id) => ({ icon_id }),
    onDiscard: (id) => {
      if (id) void releaseIcon(id);
    }
  });
  return (
    <IconField
      iconId={icon.value}
      disabled={saving}
      onUploading={setUploading}
      onSave={async (next) => {
        if (icon.dirty && icon.value) void releaseIcon(icon.value);
        icon.setValue(next);
      }}
    />
  );
}
