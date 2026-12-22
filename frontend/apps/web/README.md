# SvelteKit frontend (maintenance only)

This app is being phased out. Limit changes to critical fixes, security
updates and compatibility. Build all new features in [React](../web-next).
See [the frontend development policy](../../../AGENTS.md#frontend-development).

## Architecture

The frontend consists of two parts, a server that serves the frontend, and the client that runs in the user's browser. The frontend's server handles basic authentication; once authenticated the client can make direct requests to the eneo backend, e.g. when uploading files or streaming messages.

```
Eneo Backend server <---> Frontend server  <---> Browser / Client
```

## Environment

All deployment specific settings are configured via runtime environment variables. See the sections below (Development, Deployment) to get tips on how to set them for different use cases.

| Variable                  | Description                                                                                                                                                  |
| ------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `JWT_SECRET`              | Secret to use when signing JWT tokens on the frontend, used for logging in users.                                                                            |
| `ENEO_BACKEND_URL`        | The base url of your Eneo backend instance.                                                                                                                  |
| `ENEO_BACKEND_SERVER_URL` | _Optional._ The url of the Eneo backend server, for server-side rendering. Useful when running the backend with the frontend. Defaults to `ENEO_BACKEND_URL` |

### Example config

Your environment could look something like this:

```
JWT_SECRET="abc123"
ENEO_BACKEND_URL="https://backend.example.com:1234"
```

## Local Development

From `frontend/`, copy `apps/web/.env.example` to `apps/web/.env` if needed.
Configure the variables above. You can leave `ORIGIN` unset locally.

```bash
bun run setup
bun run dev:svelte
```

This starts the UI watcher and SvelteKit on port 3000.
See [workspace commands](../../README.md#local-dev-server) for stop and restart.

## Single sign-on (OpenID Connect)

Sign-in through an identity provider is configured in the backend, with the `OIDC_*` variables or per organisation; the web app needs no variables of its own. The login page offers it when the backend reports a configuration. See the [OIDC guide](https://docs.eneo.ai/guides/oidc-federation).

Register the callback URI `https://<deployment>.<tld>/login/callback` with the identity provider, e.g. `https://app.example.com/login/callback`.

## Formatting

Prettier is configured for this project, ideally you run format on save, or

```bash
bun run format
```

before comitting a file to git.
