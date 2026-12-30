import { building, dev } from "$app/environment";
import { env as privateEnv } from "$env/dynamic/private";
import { env as publicEnv } from "$env/dynamic/public";
import { DASHBOARD_URL } from "$lib/core/constants";
import { assertDeploymentEnv } from "$lib/core/deploymentEnv.server";
import { detectMobile } from "$lib/core/detectMobile";
import { getFeatureFlags } from "$lib/core/flags.server";
import { authenticateUser } from "$lib/features/auth/auth.server";
import { ENEO_RESPONSE_HEADERS, EneoError } from "@eneo/eneo-js";
import { toAppError } from "$lib/core/errors";
import {
  redirect,
  type Handle,
  type HandleFetch,
  type HandleServerError,
  type ServerInit
} from "@sveltejs/kit";
import { EMBED_ROUTE_PREFIX, WIDGET_LOADER_ROUTE_PREFIX, withFramePolicy } from "$lib/core/csp";
import {
  getEnvironmentConfig,
  getBackendUrl,
  getBackendServerUrl
} from "./lib/core/environment.server";
import { fetchWithTransientRetry } from "./lib/core/transientFetch.server";
import { sequence } from "@sveltejs/kit/hooks";
import { paraglideMiddleware } from "$lib/paraglide/server";

export const init: ServerInit = () => {
  // Builds and prerendering run without the deployment environment.
  if (building) return;
  assertDeploymentEnv({ ...privateEnv, ...publicEnv });
  // Not in development, where the missing handling should be noticed.
  if (!dev) process.on("unhandledRejection", surviveFailedRequest);
};

/**
 * Node ends the process for a rejection that nothing handles, and with it the web
 * app for everyone. A request to the backend that failed concerns only the page
 * that did not wait for it, so the server goes on. Anything else ends the process
 * as before: nothing is known about the state it leaves behind.
 */
function surviveFailedRequest(reason: unknown) {
  if (!(reason instanceof EneoError)) throw reason;
  // Not what was searched for, and not the message, which opens the stack: that is what
  // the backend answered. Only the SDK's recognised network code is safe to log.
  const opening = String(reason);
  console.error("unhandled request failure", {
    endpoint: reason.request.endpoint.split("?")[0],
    stage: reason.stage,
    status: reason.status,
    code: reason.code,
    traceId: reason.getTraceId(),
    stack: reason.stack?.startsWith(opening) ? reason.stack.slice(opening.length) : undefined,
    cause: reason.networkCode
  });
}

function routeRequiresLogin(route: { id: string | null }): boolean {
  const routeIsPublic = route.id?.includes("(public)") ?? false;
  return !routeIsPublic;
}

export const authHandle: Handle = async ({ event, resolve }) => {
  // Load feature flags and environment BEFORE authentication check
  // This ensures login page has access to federation configuration flags
  // Pass event.fetch so URL rewriting in handleFetch works correctly.
  // The widget embed page and loader script never show a login, so they
  // skip the federation-status call to the backend on every request.
  const routeId = event.route.id ?? "";
  const isWidgetSurface =
    routeId.startsWith(EMBED_ROUTE_PREFIX) || routeId.startsWith(WIDGET_LOADER_ROUTE_PREFIX);
  event.locals.featureFlags = await getFeatureFlags(event.fetch, {
    checkFederation: !isWidgetSurface
  });
  event.locals.environment = getEnvironmentConfig();

  const tokens = authenticateUser(event);
  const isLoggedIn = tokens.id_token != undefined;

  if (routeRequiresLogin(event.route)) {
    if (!isLoggedIn) {
      const redirectUrl = encodeURIComponent(event.url.pathname + event.url.search);
      redirect(302, `/login?next=${redirectUrl}`);
    }

    const isDashboard = event.url.pathname.startsWith("/dashboard");

    if (!isDashboard) {
      const userAgent = event.request.headers.get("user-agent");
      const isMobileOrTablet = userAgent ? detectMobile(userAgent) : false;
      if (isMobileOrTablet) {
        redirect(302, DASHBOARD_URL);
      }
    }
  }

  event.locals.id_token = tokens.id_token ?? null;
  event.locals.access_token = tokens.access_token ?? null;

  return resolve(event);
};

const paraglideHandle: Handle = ({ event, resolve }) =>
  paraglideMiddleware(event.request, ({ request: localizedRequest, locale }) => {
    event.request = localizedRequest;
    return resolve(event, {
      transformPageChunk: ({ html }) => {
        return html.replace("%lang%", locale);
      }
    });
  });

/**
 * Answer 400 to a request whose path is not valid percent-encoding (`/%ZZ`).
 * SvelteKit's own decoding fails on such a path, and the request then reaches
 * `handle` outside SvelteKit's error handling. SvelteKit decodes with
 * `decodeURI` too, so exactly the paths it cannot decode are rejected.
 */
export const malformedPathHandle: Handle = ({ event, resolve }) => {
  try {
    decodeURI(event.url.pathname);
  } catch {
    return new Response("Bad Request: the URL path is not valid percent-encoding", {
      status: 400
    });
  }
  return resolve(event);
};

export const headerFilterHandle: Handle = async ({ event, resolve }) => {
  const response = await resolve(event, {
    // SvelteKit's default predicate: preload the page's JS and CSS so the
    // browser fetches everything the page needs in parallel instead of
    // discovering it import by import. With the "preload-mjs" strategy
    // (svelte.config.js) the preloads are emitted as tags in the HTML; the
    // same list is also set as a Link response header, which grew past what
    // the reverse proxy accepts (#112) and is removed below.
    preload: ({ type }) => type === "js" || type === "css",
    // Responses fetched inside a load function have their headers stripped
    // unless listed here. The Eneo client reads the trace id and error code off
    // failed responses (see ENEO_RESPONSE_HEADERS); without this, every API
    // failure during SSR turns into a "Failed to get response header" error
    // that hides the real one.
    filterSerializedResponseHeaders: (name) => ENEO_RESPONSE_HEADERS.includes(name)
  });
  response.headers.delete("link");
  return response;
};

/**
 * Deny framing everywhere except the widget embed page, which sets
 * `locals.frameAncestors` from the widget's allowed origins in its load.
 * SvelteKit's own CSP header (script-src nonces) is merged, not replaced.
 */
export const framePolicyHandle: Handle = async ({ event, resolve }) => {
  const isEmbed = event.route.id?.startsWith(EMBED_ROUTE_PREFIX) ?? false;
  const response = await resolve(event, {
    // The embed page decides its own scheme (widget setting, then the host
    // page); lock it so app.html's theme bootstrap leaves it alone.
    transformPageChunk: isEmbed
      ? ({ html }) =>
          html.replace(
            'data-theme="system">',
            `data-theme="${event.locals.embedScheme ?? "system"}" data-theme-locked>`
          )
      : undefined
  });
  const frameAncestors = isEmbed ? event.locals.frameAncestors : undefined;
  response.headers.set(
    "content-security-policy",
    withFramePolicy(response.headers.get("content-security-policy"), {
      frameAncestors: frameAncestors ?? "'none'",
      allowWorkers: isEmbed,
      harden: isEmbed,
      embedSources: isEmbed ? (event.locals.embedSources ?? { img: [], connect: [] }) : undefined
    })
  );
  if (!frameAncestors) {
    response.headers.set("x-frame-options", "DENY");
  }
  return response;
};

// malformedPathHandle must stay first. For a path SvelteKit cannot decode, an
// error thrown by any later hook (the login redirect, for one) is not caught
// and ends the server process; the app then stops answering until restarted.
export const handle = sequence(
  malformedPathHandle,
  paraglideHandle,
  authHandle,
  framePolicyHandle,
  headerFilterHandle
);

export const handleError: HandleServerError = async ({ error, event, status, message }) => {
  const appError = toAppError(error, { status, message });

  // SvelteKit stops logging errors itself once this hook exists, so without
  // this a production 500 leaves nothing behind on the server. Log what ties
  // the failure to the backend — never the request payload or response body.
  const report = {
    route: event.route.id ?? event.url.pathname,
    ...appError,
    stack: error instanceof Error ? error.stack : undefined
  };
  console.error("server error", dev ? { ...report, error } : report);

  return appError;
};

/**
 * The URL the server calls for a request aimed at the backend, or `null` when
 * the request goes elsewhere (identity provider, external service).
 *
 * Origins are compared through `URL`, so `https://Eneo.Example.com` or
 * `https://eneo.example.com:443` in ENEO_BACKEND_URL still match the
 * normalised request URL. Without ENEO_BACKEND_SERVER_URL the public URL is
 * called as is.
 */
export function resolveBackendServerUrl(
  requestUrl: string,
  backendUrl: string | undefined = getBackendUrl(),
  serverUrl: string | undefined = getBackendServerUrl()
): string | null {
  if (!backendUrl) return null;
  let target: URL;
  let base: URL;
  try {
    target = new URL(requestUrl);
    base = new URL(backendUrl);
  } catch {
    return null;
  }
  const basePath = base.pathname.replace(/\/+$/, "");
  if (target.origin !== base.origin) return null;
  if (basePath && target.pathname !== basePath && !target.pathname.startsWith(`${basePath}/`)) {
    return null;
  }
  if (!serverUrl) return target.href;
  let server: URL;
  try {
    server = new URL(serverUrl);
  } catch {
    return target.href;
  }
  const serverPath = server.pathname.replace(/\/+$/, "");
  return `${server.origin}${serverPath}${target.pathname.slice(basePath.length)}${target.search}`;
}

export const handleFetch: HandleFetch = async ({ event, request, fetch }) => {
  const serverUrl = resolveBackendServerUrl(request.url);
  if (serverUrl === null) {
    return fetchWithTransientRetry(request, fetch);
  }
  const serverRequest = serverUrl === request.url ? request : new Request(serverUrl, request);

  if (new URL(request.url).origin === event.url.origin) {
    // The backend is served under the app's own origin (the documented
    // single-host setup). SvelteKit's fetch would hand the request to this app
    // instead of the network, and it adds `Origin: <app origin>`, which the
    // backend's CORS allowlist then has to contain (400 `disallowed_cors_origin`
    // when PUBLIC_ORIGIN was never registered). A browser never sends a CORS
    // request for its own origin, so neither does the server: plain fetch.
    return fetchWithTransientRetry(serverRequest, globalThis.fetch);
  }

  // Another origin (dev and E2E stacks, split-host deployments): keep
  // SvelteKit's fetch. It sends the app origin, and the backend answers with
  // the CORS header that universal `load` functions require on the server,
  // exactly as the browser will require it for the same call.
  return fetchWithTransientRetry(serverRequest, fetch);
};
