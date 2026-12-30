export class ToolError extends Error {
  constructor(
    public code: string,
    message: string,
    /** Where the failure is, as data a caller can act on; the message says the same in words. */
    public details?: unknown,
  ) {
    super(message);
  }
}
export function publicError(error: unknown): { code: string; message: string; details?: unknown } {
  return error instanceof ToolError
    ? {
        code: error.code,
        message: error.message,
        ...(error.details === undefined ? {} : { details: error.details }),
      }
    : {
        code: "INTERNAL_ERROR",
        message: "Operation failed. Retry or contact the operator with the request ID.",
      };
}
