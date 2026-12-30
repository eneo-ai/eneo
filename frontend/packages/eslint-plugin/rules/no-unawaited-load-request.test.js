import { RuleTester } from "eslint";
import tsParser from "@typescript-eslint/parser";

import rule from "./no-unawaited-load-request.js";

const ruleTester = new RuleTester({
  languageOptions: { parser: tsParser, sourceType: "module" },
});

/** A `load` with this body, as the routes write it. */
const load = (body) =>
  `export const load = async (event) => { const { eneo } = await event.parent(); ${body} };`;
const errors = [{ messageId: "unawaited" }];

ruleTester.run("no-unawaited-load-request", rule, {
  valid: [
    load(`return { app: await eneo.apps.get({ id }) };`),
    load(
      `const [app, runs] = await Promise.all([eneo.apps.get({ id }), eneo.apps.runs.list({ app: { id } })]); return { app, runs };`,
    ),
    load(
      `const request = eneo.apps.get({ id }); return { app: await request };`,
    ),
    // Handled: the page renders without it, on the server too.
    load(`return { news: eneo.whatsNew.getState().catch(() => null) };`),
    load(`return { news: eneo.whatsNew.getState().then(sort, () => null) };`),
    load(
      `const adoption = eneo.skills.getAdoption({ id }); adoption.catch(() => {}); return { adoption };`,
    ),
    load(
      `return { all: Promise.allSettled([eneo.apps.list(), eneo.spaces.list()]) };`,
    ),
    load(
      `const all = Promise.all([eneo.apps.list(), eneo.spaces.list()]); return { all: await all };`,
    ),
    load(
      `return { all: Promise.all([eneo.apps.list(), eneo.spaces.list()]).catch(() => []) };`,
    ),
    load(
      `const all = Promise.all([eneo.apps.list(), eneo.spaces.list()]); all.catch(() => {}); return { all };`,
    ),
    load(
      `return { all: Promise.all([eneo.apps.list().catch(() => []), user]) };`,
    ),
    load(
      `const apps = eneo.apps.list(); const spaces = eneo.spaces.list(); return { all: await Promise.all([apps, spaces]) };`,
    ),
    load(
      `const requests = [eneo.apps.list(), eneo.spaces.list()] as const; return { all: await Promise.all(requests) };`,
    ),
    load(
      `const apps = eneo.apps.list().catch(() => []); return { apps: apps.then(sort) };`,
    ),
    load(
      `const app = await eneo.apps.get({ id }); return { runs: app.runs.slice(1) };`,
    ),
    load(`return { app: await eneo?.apps.get({ id }) };`),
    // SvelteKit waits for what `load` returns, only not for what is inside it.
    load(`return eneo.apps.get({ id });`),
    load(`const request = eneo.apps.get({ id }); return request;`),
    load(`return isAdmin ? eneo.apps.get({ id }) : { app: null };`),
    `export const load = ({ eneo }) => eneo.apps.get({ id });`,
    // Not requests.
    load(`return { eneo, icon: eneo.icons.url({ id }) };`),
    load(`const icons = eneo.icons; return { icon: icons.url({ id }) };`),
    load(`return { store: createStore(eneo), user };`),
    load(`const all = Promise.all([all]); return { all };`),
    load(`const all = [Promise.all(all)]; return { all: Promise.all(all) };`),
    // Sent when the page calls it.
    load(`return { more: () => eneo.apps.runs.list({ app: { id } }) };`),
    load(`const more = () => eneo.apps.list(); return { more };`),
    // A function that `load` calls and waits for.
    load(
      `const read = async () => { return { app: eneo.apps.get({ id }) }; }; return { read: (await read()).app };`,
    ),
    `export const query = (eneo) => ({ apps: eneo.apps.list() });`,
  ],
  invalid: [
    { code: load(`return { results: eneo.apps.runs.list({ id }) };`), errors },
    { code: load(`return { app: eneo?.apps.get({ id }) };`), errors },
    {
      code: load(
        `const results = eneo.apps.runs.list({ id }); return { results };`,
      ),
      errors,
    },
    {
      code: load(`return { spaces: eneo.usage.listSpaces().then(sort) };`),
      errors,
    },
    {
      code: load(`return { figures: { tokens: eneo.usage.getSummary() } };`),
      errors,
    },
    {
      code: load(
        `return { app: isAdmin ? eneo.apps.get({ id }) : null, news: isNew && eneo.whatsNew.getState() };`,
      ),
      errors: [...errors, ...errors],
    },
    {
      code: load(
        `return { all: Promise.all([eneo.apps.list(), eneo.spaces.list()]) };`,
      ),
      errors,
    },
    {
      code: load(
        `const all = Promise.all([eneo.apps.list(), eneo.spaces.list()]); return { all };`,
      ),
      errors,
    },
    {
      code: load(
        `return { all: Promise.all([eneo.apps.list(), eneo.spaces.list()]).then(sort) };`,
      ),
      errors,
    },
    {
      code: load(
        `const apps = eneo.apps.list(); const spaces = eneo.spaces.list(); return { all: Promise.all([apps, spaces]) };`,
      ),
      errors,
    },
    // `all` fails with `apps`, and nothing handles that.
    {
      code: load(
        `const apps = eneo.apps.list(); apps.catch(() => {}); return { all: Promise.all([apps, user]) };`,
      ),
      errors,
    },
    {
      code: load(
        `const apps = eneo.apps.list(); return { sorted: apps.then(sort) };`,
      ),
      errors,
    },
    {
      code: load(
        `const apps = isAdmin ? eneo.apps.list() : null; return { apps };`,
      ),
      errors,
    },
    {
      code: load(`const data = { apps: eneo.apps.list() }; return data;`),
      errors,
    },
    {
      code: load(
        `const requests = [eneo.apps.list(), eneo.spaces.list()] as const; return { all: Promise.all(requests) };`,
      ),
      errors,
    },
    {
      code: load(
        `return { all: Promise.all([eneo.apps.list(), eneo.spaces.list()] as const) };`,
      ),
      errors,
    },
    {
      code: load(
        `return { all: Promise.all(isAdmin ? [user, eneo.apps.list()] : []) };`,
      ),
      errors,
    },
    {
      code: load(
        `const apps = isAdmin ? eneo.apps.list() : null; return { all: Promise.all([apps ?? [], user]) };`,
      ),
      errors,
    },
    {
      code: load(
        `return { all: [eneo.apps.list(), await eneo.spaces.list()] };`,
      ),
      errors,
    },
    {
      code: load(
        `return { apps: eneo.apps.list() as Promise<App[]>, spaces: (eneo.spaces.list() satisfies Request)! };`,
      ),
      errors: [...errors, ...errors],
    },
    {
      code: load(
        `return isAdmin ? { apps: (eneo.apps.list() as Request).then(sort) } : {};`,
      ),
      errors,
    },
    {
      code: load(`return { apps: eneo.apps.list() ?? [] };`),
      errors,
    },
    // Without a function, `catch` handles nothing.
    { code: load(`return { apps: eneo.apps.list().catch() };`), errors },
    {
      code: load(
        `const apps = eneo.apps.list(); apps.catch(); return { apps };`,
      ),
      errors,
    },
    {
      code: `export const load = ({ data, eneo }) => ({ ...data, apps: eneo.apps.list() });`,
      errors,
    },
    {
      code: `export async function load({ parent }) { const { eneo } = await parent(); return { apps: eneo.apps.list() }; }`,
      errors,
    },
    {
      code: `export const load = (async (event) => { const { eneo } = await event.parent(); return { apps: eneo.apps.list() }; }) satisfies PageLoad;`,
      errors,
    },
  ],
});
