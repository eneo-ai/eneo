export type ChatAttachmentUploadFile = Pick<File, "name" | "size" | "type">;

export type ChatAttachmentUploadFormat = {
  mimetype: string;
  size: number;
};

export type ChatAttachmentRejectionReason =
  "unsupported-type" | "too-large" | "max-files" | "duplicate";

export type ChatAttachmentRejection<FileLike extends ChatAttachmentUploadFile> = {
  file: FileLike;
  reason: ChatAttachmentRejectionReason;
  limit?: number;
};

/** Fresh picks must upload their own bytes. Metadata cannot identify a file. */
export function planChatAttachmentUploads<FileLike extends ChatAttachmentUploadFile>(
  incoming: FileLike[],
  current: (FileLike | undefined)[],
  formats: ChatAttachmentUploadFormat[],
  maxFiles: number
): {
  accepted: FileLike[];
  rejected: ChatAttachmentRejection<FileLike>[];
} {
  const accepted: FileLike[] = [];
  const rejected: ChatAttachmentRejection<FileLike>[] = [];
  const held = new Set(current);

  for (const file of incoming) {
    // Some files have a codec in the type, separated by a semicolon.
    const mimetype = file.type.split(";")[0];
    const format = formats.find((candidate) => candidate.mimetype === mimetype);
    if (!format) {
      rejected.push({ file, reason: "unsupported-type" });
      continue;
    }

    if (file.size > format.size) {
      rejected.push({ file, reason: "too-large", limit: format.size });
      continue;
    }

    // A second File can differ even when its modification time also matches.
    if (held.has(file)) {
      rejected.push({ file, reason: "duplicate" });
      continue;
    }

    if (current.length + accepted.length >= maxFiles) {
      rejected.push({ file, reason: "max-files", limit: maxFiles });
      continue;
    }

    held.add(file);
    accepted.push(file);
  }

  return { accepted, rejected };
}
