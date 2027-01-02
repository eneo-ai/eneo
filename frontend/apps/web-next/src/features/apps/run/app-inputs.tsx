import type { InputField } from "../apps";
import { AudioRecorderInput } from "./audio-recorder-input";
import { TextInput } from "./text-input";
import type { useAppRunInputs } from "./use-app-run";
import { UploadInput } from "./upload-input";

/**
 * Renders one control per configured input field. While the app cannot be run
 * (`blocked`) no control takes in anything new, but each still shows what it
 * already holds, so the person can save or remove it.
 */
export function AppInputs({
  runActive,
  onRecordingChange,
  fields,
  inputs,
  blocked,
  onHoldsRecordingChange
}: {
  runActive: boolean;
  onRecordingChange?: (recording: boolean) => void;
  fields: InputField[];
  inputs: ReturnType<typeof useAppRunInputs>;
  blocked: boolean;
  onHoldsRecordingChange: (holds: boolean) => void;
}) {
  return (
    <div className="flex w-full flex-col items-center gap-4 empty:hidden">
      {fields.map((field, index) => {
        const description = field.description ?? undefined;
        if (field.type === "text-field") {
          return (
            <TextInput
              key={index}
              value={inputs.text}
              description={description}
              blocked={blocked}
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
              onHoldsRecordingChange={onHoldsRecordingChange}
              files={inputs.files}
              onAddFiles={inputs.addFiles}
              onRemoveFile={inputs.removeFile}
              runActive={runActive}
              onRecordingChange={onRecordingChange}
            />
          );
        }
        return (
          <UploadInput
            key={index}
            field={field}
            description={description}
            blocked={blocked}
            files={inputs.files}
            onAddFiles={inputs.addFiles}
            onRemoveFile={inputs.removeFile}
          />
        );
      })}
    </div>
  );
}
