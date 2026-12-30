/**
 * @typedef {Object} Client
 * @property {import('../types/fetch').EneoFetchFunction} fetch Typed fetch function for the Eneo backend.
 * @property {import('../types/fetch').EneoStreamFunction} stream Fetch function specifically for streaming answers from an assistant.
 * @property {import('../types/fetch').EneoXhrFunction} xhr
 * @property {import('../types/fetch').EneoDownloadFunction} download Typed request whose answer is a file, returned as a Blob.
 * @property {URL} baseUrl Base url this client uses
 * @property {string} version Version of the Api this client was created for
 */

import { readEvents } from "./stream.js";
import { xhr } from "./xhr.js";

/**
 * Creates a client to request eneo resources over a typesafe interface.
 * Accepts an API key, a user token, or both when an endpoint requires dual credentials.
 * @param {Object} args
 * @param  {string} args.baseUrl Base URL of the Eneo backend
 * @param  {string} [args.apiKey] Eneo API key
 * @param  {string} [args.apiKeyHeaderName] API-key header configured by the backend, defaults to X-API-Key
 * @param  {string} [args.token] Eneo auth token obtained through logging in
 * @param {(input: RequestInfo | URL, init?: RequestInit) => Promise<Response>} [args.fetch] Alternative fetch function to use, defaults to native fetch
 * @param {(error: EneoError) => void} [args.onError] Observe normalized request failures before they are thrown, across all transports.
 * @returns {Client}
 */

export function createClient(args) {
  const version = "DEV"; // # Client version auto-updates when running the updater, do not edit this line.
  const baseUrl = args.baseUrl;
  const _fetch = args.fetch ?? fetch;
  const apiKeyHeaderName = args.apiKeyHeaderName?.trim() || "X-API-Key";

  /** @type {Record<string, string>} */
  const auth = {};
  if (args.apiKey !== undefined) {
    auth[apiKeyHeaderName] = args.apiKey;
  }
  if (args.token !== undefined) {
    auth.Authorization = `Bearer ${args.token}`;
  }

  return {
    fetch: async (endpoint, { method, params, requestBody, signal }) => {
      const url = parseUrl(baseUrl, endpoint, params);
      const payload = parsePayload(requestBody);
      const httpMethod = String(method).toUpperCase();

      try {
        const response = await _fetch(url, {
          method: httpMethod,
          headers: {
            ...auth,
            ...payload.header
          },
          body: payload.body,
          ...(signal ? { signal } : {}),
          credentials: "include" // Required for cookies (audit sessions, etc.)
        });
        /** @type {any} We need to cast this through any – we just got to hope for the correctness of the schema... */
        const parsed = await parseResponse(response);
        return parsed;
      } catch (error) {
        EneoError.throw(error, { endpoint: `${httpMethod}@${url}` }, args.onError);
      }
    },

    stream: async (endpoint, { params, requestBody }, callbacks, abortController) => {
      const url = parseUrl(baseUrl, endpoint, params);
      const payload = parsePayload(requestBody);
      const headers = { ...auth, ...payload.header, accept: "text/event-stream" };
      const body = payload.body;

      const controller = abortController ?? new AbortController();
      /** @type {(ev: {id: string; event: string; data: string;}) => void} */
      const onMessage = (ev) => {
        callbacks.onMessage?.(ev, controller);
      };

      try {
        const response = await _fetch(url, {
          body,
          headers,
          method: "POST",
          signal: controller.signal,
          credentials: "include" // Required for cookies
        });

        await readEvents(response, {
          onOpen: callbacks.onOpen,
          onClose: callbacks.onClose,
          onMessage
        });
      } catch (error) {
        EneoError.throw(error, { endpoint: `STREAM@${url}` }, args.onError);
      }
    },

    xhr: async (endpoint, { method, params, requestBody }, callbacks, abortController) => {
      const url = parseUrl(baseUrl, endpoint, params);
      const payload = parsePayload(requestBody);
      const httpMethod = String(method).toUpperCase();

      try {
        const response = await xhr(
          url,
          {
            method: httpMethod,
            headers: {
              ...auth,
              ...payload.header
            },
            body: payload.body
          },
          callbacks,
          abortController
        );
        /** @type {any} We need to cast this through any – we just got to hope for the correctness of the schema... */
        const parsed = await parseResponse(response);
        return parsed;
      } catch (error) {
        EneoError.throw(error, { endpoint: `${httpMethod}@${url}` }, args.onError);
      }
    },

    download: async (endpoint, { method, params, requestBody }) => {
      const url = parseUrl(baseUrl, endpoint, params);
      const payload = parsePayload(requestBody);
      const httpMethod = String(method).toUpperCase();

      try {
        const response = await _fetch(url, {
          method: httpMethod,
          headers: {
            ...auth,
            ...payload.header
          },
          body: payload.body,
          credentials: "include"
        });
        // A refusal is the usual JSON error; only a success carries the file.
        if (!response.ok) await parseResponse(response);
        /** @type {any} As in `fetch`: the failure path below always throws. */
        const file = await response.blob();
        return file;
      } catch (error) {
        EneoError.throw(error, { endpoint: `${httpMethod}@${url}` }, args.onError);
      }
    },

    version,
    baseUrl: new URL(baseUrl)
  };
}

/**
 * Expand parameters and endpoint into a full url
 * @param baseUrl {string} Base Url of the eneo instance
 * @param endpoint {string} An endpoint with {param} placeholdes
 * @param params {{query?: Record<string, string>, path?: Record<string, string>} | undefined} A dictionary of {params} to replace with their respective values
 * @returns {string} Returns the fully expanded url
 */
function parseUrl(baseUrl, endpoint, params) {
  const url = new URL(baseUrl);

  if (params?.path) {
    Object.entries(params.path).forEach(([param, value]) => {
      if (value === undefined || value === null || value === "undefined" || value === "null") {
        throw new Error(
          `Missing path parameter "${param}" for endpoint "${endpoint}" (got ${value === undefined ? "undefined" : JSON.stringify(value)}).`
        );
      }
      // Encoded, so a value with "/" (a route parameter SvelteKit has
      // already decoded) stays one path segment and cannot address another
      // endpoint once the pathname setter normalises the path. A value that
      // is itself a dot segment is resolved by that setter encoded or not.
      if (String(value) === "." || String(value) === "..") {
        throw new Error(
          `Path parameter "${param}" for endpoint "${endpoint}" cannot be ${JSON.stringify(value)}.`
        );
      }
      endpoint = endpoint.replace(`{${param}}`, encodeURIComponent(value));
    });
  }

  url.pathname = endpoint;

  if (params?.query) {
    Object.entries(params.query).forEach(([param, value]) => {
      if (value !== undefined && value !== null) {
        url.searchParams.append(param, value);
      }
    });
  }

  return url.toString();
}

/**
 * Parse a requestbody into a payload
 * @param requestBody {Record<string, any> | undefined} Object of Content-Type and payload, e.g. {"application/json": {...}}
 * @returns Returns appropriate header and serialized payload
 */
function parsePayload(requestBody = undefined) {
  if (requestBody === undefined) {
    return { header: undefined, body: undefined };
  }

  // We only support one type of payload
  const [contentType, payload] = Object.entries(requestBody)[0];

  // Multipart sets its own header, so bail here:
  if (contentType === "multipart/form-data") {
    return { header: undefined, body: payload };
  }

  /** @type {Record<string, (value: any) => string>} */
  const serializers = {
    "application/json": JSON.stringify
  };

  const serialize = Object.hasOwn(serializers, contentType)
    ? serializers[contentType]
    : (/** We assume this is already serialised @type {string} */ body) => body;
  return { header: { "Content-Type": contentType }, body: serialize(payload) };
}

/** What an error says to a log when the backend had nothing to say to the user. */
const LOG_MESSAGES = {
  /**
   * The answer was cut off, or is the HTML page of a proxy in front of the backend. Its
   * text belongs neither on the user's screen nor in a log.
   */
  unreadable: "The answer could not be read as JSON.",
  serverError: "Upstream server error",
  empty: "See details for more info."
};

/**
 * Parse the Resposes body
 *  - will return parsed json if body is present
 *  - will return undefined if body is empty
 * Throws error if body is returned but cannot be parsed or reponse is not ok
 * @param response {Response} `Response` from fetch
 * @returns {Promise<object | undefined>}
 * @throws {PartialError}
 */
async function parseResponse(response) {
  let parsed;
  try {
    const text = await response.text(); // Parse it as text
    if (text !== "") {
      parsed = JSON.parse(text); //
    }
  } catch {
    throw new PartialError(
      "RESPONSE",
      response.status,
      { message: LOG_MESSAGES.unreadable, eneo_error_code: 0 },
      response.headers
    );
  }

  if (response.ok) {
    return parsed;
  }

  throw new PartialError("RESPONSE", response.status, parsed, response.headers);
}

/**
 * Response headers this client reads off responses, lowercased.
 *
 * SvelteKit refuses header reads on responses fetched inside a load function
 * unless the header is permitted by the `filterSerializedResponseHeaders`
 * option — see `headerFilterHandle` in the web app's `hooks.server.ts`, which
 * allows exactly this list. Add a header here when the client starts reading
 * it, or SSR loses the value.
 *
 * @type {readonly string[]}
 */
export const ENEO_RESPONSE_HEADERS = ["x-trace-id", "x-correlation-id", "x-error-code"];

/**
 * Read a response header, yielding `undefined` instead of throwing.
 *
 * Every header this client reads is diagnostic metadata attached to an error
 * that is already being reported. A throw here would replace that error with a
 * confusing one about header access — which is exactly what SvelteKit's load
 * fetch does for headers missing from `filterSerializedResponseHeaders`.
 *
 * @param {Headers | undefined} headers
 * @param {string} name Lowercased header name
 * @returns {string | undefined}
 */
function readResponseHeader(headers, name) {
  try {
    return headers?.get(name) ?? undefined;
  } catch {
    return undefined;
  }
}

/**
 * Read the backend trace id off a response.
 *
 * Prefers ``X-Trace-Id`` (set by TraceIdResponseMiddleware on every response,
 * including 4xx/5xx) and falls back to the legacy ``X-Correlation-ID`` during
 * the migration period when both headers are emitted in parallel.
 *
 * @param {Headers | undefined} headers Response headers
 * @returns {string | undefined} 32-char hex trace id, or undefined if no span
 *   was active when the response was produced.
 */
export function readTraceId(headers) {
  return (
    readResponseHeader(headers, "x-trace-id") ?? readResponseHeader(headers, "x-correlation-id")
  );
}

/** An intermediate error that is throw during running a request on the client. Needs to be finalised into an EneoError */
export class PartialError extends Error {
  /**
   * Construct a new ServerError
   * @param {"CONNECTION" | "SERVER" | "RESPONSE"} stage On what stage the error was thrown, during connection, on the server on while processing the response
   * @param {number} status
   * @param {{[x: string]: any } & {message?: string, eneo_error_code: import("../types/resources").EneoErrorCode}} [parsedResponse] Parsed json response from server
   * @param {Headers} [headers] Response headers
   */
  constructor(stage, status, parsedResponse, headers) {
    // Structured 4xx responses use `detail: {code, message}` (see
    // require_user_for_creation / require_user_identity in the backend).
    // Validation errors use `detail: [...]`. Fall back to string detail for
    // older shapes.
    const detailRaw = parsedResponse?.detail;
    const detailObjectMessage =
      detailRaw && typeof detailRaw === "object" && !Array.isArray(detailRaw)
        ? detailRaw.message
        : undefined;
    const detailString = typeof detailRaw === "string" ? detailRaw : undefined;
    const message =
      status === 500
        ? LOG_MESSAGES.serverError
        : (parsedResponse?.message ?? detailObjectMessage ?? detailString ?? LOG_MESSAGES.empty);
    super(message);
    /** @type {any | undefined} Server response parsed as JSON object (if possible). */
    this.detail = parsedResponse;
    this.status = status;
    this.stage = stage;

    // `code` is compared against the numeric ErrorCodes enum, so only the body
    // may set it. The audit endpoints send a symbolic X-Error-Code
    // (AUDIT_SESSION_REQUIRED) which would never match one of those codes;
    // read it off `headers` if a call site ever needs it.
    this.code = parsedResponse?.eneo_error_code || 0;

    /** @type {Headers | undefined} */
    this.headers = headers;
  }
}

// A fetch adapter can include the request in either the message or the code.
// Only these exact codes may cross the transport boundary into diagnostics.
const NETWORK_CODES = new Set([
  "ECONNREFUSED",
  "ECONNRESET",
  "ENOTFOUND",
  "EAI_AGAIN",
  "ETIMEDOUT",
  "EPIPE",
  "ENETUNREACH",
  "EHOSTUNREACH",
  "UND_ERR_SOCKET",
  "UND_ERR_CONNECT_TIMEOUT",
  "UND_ERR_HEADERS_TIMEOUT",
  "UND_ERR_BODY_TIMEOUT"
]);

/** An error thrown by the eneo.js client */
export class EneoError extends Error {
  /** @type {string | undefined} */
  #networkCode;

  get networkCode() {
    return this.#networkCode;
  }

  /**
   * Construct a new EneoError
   * @param {string} message Error message
   * @param {"CONNECTION" | "SERVER" | "RESPONSE" | "UNKNOWN"} stage On what stage the error was thrown, during connection, on the server on while processing the response
   * @param {number} status HTTP status
   * @param {import("../types/resources").EneoErrorCode | 0} code The backend will return an error code in most cases that can give additional info
   * @param {Object} [response] Parsed json response from server
   * @param {{endpoint: string;}} request
   * @param {Headers} [headers] Response headers
   */
  constructor(message, stage, status, code, response, request = { endpoint: "" }, headers) {
    super(message);
    /** @type {"CONNECTION" | "SERVER" | "RESPONSE" | "UNKNOWN"} During what stage the error happened. */
    this.stage = stage;
    /** @type {number} If this was a server error, this is the status code returned by the server. */
    this.status = status;
    /** @type {import("../types/resources").EneoErrorCode | 0} The backend will return an error code in most cases */
    this.code = code;
    /** @type {any | undefined} Server response parsed as JSON object. */
    this.response = response;
    /** @type {{endpoint: string;}} Info about the request during which the error occured. */
    // Keep request bodies and credentials out of errors and diagnostic logs.
    this.request = { endpoint: request.endpoint };
    /** @type {Headers | undefined} */
    this.headers = headers;
  }

  /**
   * Get a message that can be presented to users, ie. in an alert. Empty when the backend
   * did not answer or gave no reason: the caller then says in the user's language that it failed.
   */
  getReadableMessage() {
    if (this.stage === "CONNECTION" || this.stage === "UNKNOWN") return "";
    // FastAPI says in this array what is wrong with a request. Eneo's own 422 has a message
    // instead, and one from a gateway has neither.
    const detail = this.status === 422 ? this.response?.detail : undefined;
    const invalid = Array.isArray(detail) ? detail[0] : undefined;
    const reason = invalid?.ctx?.reason ?? invalid?.msg;
    if (reason) return reason;
    return Object.values(LOG_MESSAGES).includes(this.message) ? "" : this.message;
  }

  /**
   * Return the backend trace ID for this error, suitable for support reports.
   *
   * @returns {string | undefined} See {@link readTraceId}. Undefined as well
   *   when the header could not be read.
   */
  getTraceId() {
    return readTraceId(this.headers);
  }

  /**
   * Rethrow an error as an EneoError
   * @param {unknown} error
   * @param {{endpoint: string;}} requestInfo
   * @param {(error: EneoError) => void} [onError]
   */
  static throw(error, requestInfo, onError) {
    let normalized;
    // A stream callback reports a failed answer as an EneoError already;
    // wrapping it again would drop its reason code.
    if (error instanceof EneoError) {
      if (!error.request.endpoint) error.request = { endpoint: requestInfo.endpoint };
      normalized = error;
    } else if (error instanceof PartialError) {
      normalized = new EneoError(
        error.message,
        error.stage,
        error.status,
        /** @type {import("../types/resources").EneoErrorCode | 0} */ (error.code),
        error.detail,
        requestInfo,
        error.headers
      );
    } else if (error instanceof Error) {
      normalized = new EneoError(
        "Connection failed",
        "CONNECTION",
        0,
        0,
        "No response text",
        requestInfo
      );
      const { cause } = error;
      if (cause && typeof cause === "object" && "code" in cause) {
        const { code } = cause;
        if (typeof code === "string" && NETWORK_CODES.has(code)) normalized.#networkCode = code;
      }
    } else {
      normalized = new EneoError("UNKNOWN ERROR", "UNKNOWN", 0, 0, "No response text", requestInfo);
    }
    onError?.(normalized);
    throw normalized;
  }
}
