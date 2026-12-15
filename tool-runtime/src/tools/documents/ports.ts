import type { ExportFormat } from "./config";

export type Cell = string | number | boolean | null;
/** A sheet as the XLSX engine renders it. */
export type SheetSpec = {
  name: string;
  columns: string[];
  rows: Cell[][];
};
/**
 * A downloaded file a render job takes as input. `index` points into the render request's
 * sources; the renderer fills in `path`, a file in its own directory.
 */
export type FileSource = { index: number; path?: string };
/** Placed in the content by `id` (an image:ID line) or by `handle` (an eneo-file: line). */
export type DocumentImage = FileSource & {
  id?: string;
  handle?: string;
  caption?: string;
  widthPercent?: number;
  /** Literal chart data including the header row. */
  table?: string[][];
};
export type DocumentSpec =
  | {
      kind: "markdown";
      title: string;
      content: string;
      /** Keep a caller-authored body unchanged while retaining document title metadata. */
      includeTitle?: boolean;
      language: "sv" | "en";
      images?: DocumentImage[];
      /** A downloaded Word document the content is rendered into (DOCX output only). */
      template?: FileSource;
      /** Values for the template's other {{placeholders}}, by name. */
      fields?: Record<string, string>;
    }
  | { kind: "sheets"; title: string; sheets: SheetSpec[] }
  /** A downloaded template whose {{placeholders}} are filled; the output keeps its format. */
  | { kind: "fill"; template: FileSource; values: Record<string, string> };

/** A sheet read from a downloaded CSV or XLSX file instead of inline rows. */
export type SheetSource = FileSource & { isXlsx: boolean; sheet?: string };
export type SheetRequest = {
  name: string;
  columns?: string[];
  rows?: Cell[][];
  source?: SheetSource;
};
/** What a render job asks for: inline content, or sheets still to be read from files. */
export type DocumentRequest =
  | Extract<DocumentSpec, { kind: "markdown" | "fill" }>
  | { kind: "sheets"; title: string; sheets: SheetRequest[] };

/** Child job: render one document and write its bytes to `outputPath` (a parent-owned file). */
export type RenderJob = {
  kind: "render_document";
  format: ExportFormat;
  document: DocumentRequest;
  outputPath: string;
  maxBytes: number;
  organisationName?: string;
  /** The deployment's IANA time zone, for the date a template takes on its own. */
  timeZone?: string;
};
export type RenderResult = { bytes: number; pages?: number };

/** What a template inspection reports to callers: serialisable, without the parsed parts. */
export type TemplateReport = {
  syntax: "controls" | "braces" | "mixed" | "none";
  placeholders: {
    name: string;
    syntax: "control" | "braces";
    kind: "rich" | "text";
    label?: string;
    hint?: string;
    location: "body" | "header" | "footer";
    section_heading?: string;
    /** The level of the nearest heading above a control (0 when there is none). */
    heading_level?: number;
    container?: "part" | "paragraph" | "other";
    in_table?: boolean;
    multiline?: boolean;
    supported: boolean;
    reason?: string;
    reason_code?: "untagged" | "nested" | "unsupported_kind" | "data_bound" | "placement";
  }[];
  checks: Record<string, { ok: boolean; detail: string }>;
  language?: string;
};
/** Child job: read the placeholders and checks of a downloaded Word template. */
export type InspectJob = { kind: "inspect_template"; templatePath: string };
export type InspectResult = { inspection: TemplateReport };
/** Child job: write Eneo's built-in template to `outputPath` (a parent-owned file). */
export type BuiltinTemplateJob = {
  kind: "builtin_template";
  language: "sv" | "en";
  outputPath: string;
};
