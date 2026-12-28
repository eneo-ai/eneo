import type { App } from "../apps";
import { AudioRecorderInput } from "./audio-recorder-input";
import { TextInput } from "./text-input";
import type { useAppRunInputs } from "./use-app-run";
import { UploadInput } from "./upload-input";

/**
 * Renders one control per configured input field. While the app cannot be run
 * (`blocked`) nothing new is asked for, but a typed text and a recording stay:
 * the person may have them nowhere else.
 */
export function AppInputs({
  app,
  inputs,
  blocked
}: {
  app: App;
  inputs: ReturnType<typeof useAppRunInputs>;
  blocked: boolean;
}) {
  return (
    <div className="flex w-full flex-col items-center gap-4 empty:hidden">
      {app.input_fields.map((field, index) => {
        const description = field.description ?? undefined;
        if (field.type === "text-field") {
          if (blocked && !inputs.text) return null;
          return (
            <TextInput
              key={index}
              value={inputs.text}
              description={description}
              readOnly={blocked}
              onChange={inputs.setText}
            />
          );
        }
        if (field.type === "audio-recorder") {
          return (
            <AudioRecorderInput
              key={index}
              field={field}
              description={description}
              blocked={blocked}
              files={inputs.files}
              onAddFiles={inputs.addFiles}
              onRemoveFile={inputs.removeFile}
            />
          );
        }
        if (blocked) return null;
        return (
          <UploadInput
            key={index}
            field={field}
            description={description}
            files={inputs.files}
            onAddFiles={inputs.addFiles}
            onRemoveFile={inputs.removeFile}
          />
        );
      })}
    </div>
  );
}
