type LibraryTemplate = { is_default: boolean; family?: string; filename?: string };

/**
 * The organisation's Word templates, out of the library the API returns. It
 * holds PowerPoint templates too, with a default of their own. They are managed
 * and chosen in the React app; here they would pass for Word templates.
 */
export function wordTemplates<T extends LibraryTemplate>(templates: T[]): T[] {
  return templates.filter(
    ({ family, filename }) =>
      // The admin's list names no family; there the file tells.
      (family ?? "word") === "word" && !/\.(pptx|potx)$/i.test(filename ?? "")
  );
}
