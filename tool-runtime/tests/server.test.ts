import { describe, expect, test } from "bun:test";
import { loadConfig } from "../src/config";
import { ToolError } from "../src/errors";
import { Scheduler } from "../src/scheduler";
import { createHandler, parseOrigin } from "../src/server";
import { parseTimeZone } from "../src/time-zone";
import { computeConfigSchema } from "../src/tools/compute/config";
import { runJavaScript } from "../src/tools/compute/engine/quickjs";
import type { ComputeJob } from "../src/tools/compute/ports";
import { computeTools } from "../src/tools/compute/tool";
import type { CallContext } from "../src/tools/types";

const TOKEN = "t".repeat(40);
const compute = computeConfigSchema.parse({ max_code_chars: 200, max_input_bytes: 1024 });
const jobs: ComputeJob[] = [];
const handler = createHandler({
  token: TOKEN,
  maxConcurrency: 4,
  endpoints: [
    {
      slug: "compute",
      toolTimeoutMs: 10_000,
      // In-process engine: the sandbox boundary has its own tests.
      tools: computeTools(compute, async (job) => {
        jobs.push(job);
        return runJavaScript(job, compute);
      }),
    },
  ],
});

let id = 0;
function rpc(method: string, params: unknown, headers: Record<string, string> = {}) {
  return handler(
    new Request("http://tool-runtime:3010/mcp/compute", {
      method: "POST",
      headers: {
        authorization: `Bearer ${TOKEN}`,
        "content-type": "application/json",
        accept: "application/json, text/event-stream",
        ...headers,
      },
      body: JSON.stringify({ jsonrpc: "2.0", id: ++id, method, params }),
    }),
  );
}
async function callTool(args: unknown) {
  const response = await rpc("tools/call", { name: "run_javascript", arguments: args });
  expect(response.status).toBe(200);
  return ((await response.json()) as { result: Record<string, unknown> }).result;
}

describe("authentication", () => {
  test("rejects missing, wrong and differently-sized tokens", async () => {
    for (const authorization of [
      "",
      "Bearer ",
      `Bearer ${TOKEN}x`,
      `Basic ${TOKEN}`,
      "Bearer nope",
    ]) {
      const response = await rpc("tools/list", {}, { authorization });
      expect(response.status).toBe(401);
    }
  });
  test("refuses browser requests", async () => {
    const response = await rpc("tools/list", {}, { origin: "https://evil.example" });
    expect(response.status).toBe(403);
  });
  test("unknown endpoints are 404 before authentication", async () => {
    const response = await handler(
      new Request("http://tool-runtime:3010/mcp/tabular", { method: "POST" }),
    );
    expect(response.status).toBe(404);
  });
  test("health needs no token", async () => {
    const response = await handler(new Request("http://tool-runtime:3010/health/ready"));
    expect(response.status).toBe(200);
  });
  test("the runtime refuses to start with a short token", () => {
    expect(() => loadConfig({ TOOL_RUNTIME_TOKEN: "short" })).toThrow();
    expect(loadConfig({ TOOL_RUNTIME_TOKEN: TOKEN }).port).toBe(3010);
    expect(loadConfig({ TOOL_RUNTIME_TOKEN: TOKEN }).tabular.allowedFileOrigins).toEqual([]);
    expect(
      loadConfig({
        TOOL_RUNTIME_TOKEN: TOKEN,
        TOOL_RUNTIME_FILE_ORIGINS: "http://localhost:8123, http://host.docker.internal:8123/",
      }).tabular.allowedFileOrigins,
    ).toEqual(["http://localhost:8123", "http://host.docker.internal:8123"]);
    expect(() =>
      loadConfig({
        TOOL_RUNTIME_TOKEN: TOKEN,
        TOOL_RUNTIME_FILE_ORIGINS: "http://backend:8000/api",
      }),
    ).toThrow();
  });
  test("the parsed-sheet lifetime is configurable but never shorter than a call", () => {
    const ttl = (seconds?: string) =>
      loadConfig({ TOOL_RUNTIME_TOKEN: TOKEN, TABULAR_CACHE_TTL_SECONDS: seconds }).tabular.config
        .cache_ttl_ms;
    expect(ttl()).toBe(30 * 60 * 1000);
    expect(ttl("60")).toBe(60_000);
    expect(() => ttl("0")).toThrow();
  });
});

describe("MCP endpoint", () => {
  test("lists run_javascript as a read-only tool", async () => {
    const response = await rpc("tools/list", {});
    expect(response.status).toBe(200);
    const body = (await response.json()) as { result: { tools: Array<Record<string, unknown>> } };
    expect(body.result.tools.map((t) => t.name)).toEqual(["run_javascript"]);
    expect(body.result.tools[0]!.annotations).toMatchObject({
      readOnlyHint: true,
      openWorldHint: false,
    });
  });
  test("computes an exact result from JSON input", async () => {
    const result = await callTool({
      code: "const s = [...input].sort((a, b) => a - b); return { sum: s.reduce((a, b) => a + b, 0), median: (s[1] + s[2]) / 2 };",
      input: [1200.5, 99.25, 450, 3000],
    });
    expect(result.structuredContent).toMatchObject({
      ok: true,
      result: { sum: 4749.75, median: 825.25 },
    });
    expect(jobs.at(-1)).toMatchObject({ kind: "compute" });
  });
  test("script failures come back as ok=false results", async () => {
    const result = await callTool({ code: "throw new Error('boom');" });
    expect(result.isError).toBeUndefined();
    expect(result.structuredContent).toMatchObject({ ok: false, error: { code: "RUNTIME_ERROR" } });
  });
  test("oversized code and input are tool errors", async () => {
    const tooLong = await callTool({ code: "x".repeat(201) });
    expect(tooLong.isError).toBe(true);
    const bigInput = await callTool({ code: "return 1;", input: "y".repeat(2000) });
    expect(bigInput.isError).toBe(true);
    expect(JSON.stringify(bigInput.content)).toContain("INPUT_TOO_LARGE");
  });
  test("rejects oversized request bodies", async () => {
    const response = await handler(
      new Request("http://tool-runtime:3010/mcp/compute", {
        method: "POST",
        headers: { authorization: `Bearer ${TOKEN}`, "content-type": "application/json" },
        body: JSON.stringify({ padding: "z".repeat(300 * 1024) }),
      }),
    );
    expect(response.status).toBe(413);
  });
});

describe("file origin header", () => {
  test("accepts only exact HTTP(S) origins", () => {
    expect(parseOrigin("http://backend:8000")).toBe("http://backend:8000");
    expect(parseOrigin("https://eneo.example/")).toBe("https://eneo.example");
    for (const bad of [null, "", "http://backend:8000/api", "ftp://x", "http://u:p@x", "junk"])
      expect(parseOrigin(bad)).toBeUndefined();
  });
});

describe("time zone header", () => {
  test("accepts only IANA zone names the runtime knows", () => {
    for (const zone of ["Europe/Stockholm", "America/Argentina/Buenos_Aires", "Etc/GMT+1", "UTC"])
      expect(parseTimeZone(zone)).toBe(zone);
    const refused = ["", "Europe/Ingenstans", "+01:00", "Europe/Stockholm\n", "../etc"];
    for (const bad of [null, ...refused, "x".repeat(65)])
      expect(parseTimeZone(bad)).toBeUndefined();
  });
  test("reaches the tool, and an unknown zone is left out", async () => {
    const seen: CallContext[] = [];
    const probe = createHandler({
      token: TOKEN,
      maxConcurrency: 1,
      endpoints: [
        {
          slug: "probe",
          toolTimeoutMs: 5_000,
          tools: [
            {
              name: "probe",
              title: "Probe",
              description: "Records what Eneo said about the call.",
              inputSchema: {},
              readOnly: true,
              execute: async (_, ctx) => {
                seen.push(ctx);
                return {};
              },
            },
          ],
        },
      ],
    });
    const call = (headers: Record<string, string>) =>
      probe(
        new Request("http://tool-runtime:3010/mcp/probe", {
          method: "POST",
          headers: {
            authorization: `Bearer ${TOKEN}`,
            "content-type": "application/json",
            accept: "application/json, text/event-stream",
            ...headers,
          },
          body: JSON.stringify({
            jsonrpc: "2.0",
            id: 1,
            method: "tools/call",
            params: { name: "probe", arguments: {} },
          }),
        }),
      );
    const sent: Record<string, string>[] = [
      { "x-eneo-time-zone": "Europe/Stockholm" },
      { "x-eneo-time-zone": "Europe/Ingenstans" },
      {},
    ];
    for (const headers of sent) expect((await call(headers)).status).toBe(200);
    expect(seen.map((ctx) => ctx.timeZone)).toEqual(["Europe/Stockholm", undefined, undefined]);
  });
});

describe("the built-in template download", () => {
  const withTemplate = createHandler({
    token: TOKEN,
    maxConcurrency: 2,
    endpoints: [],
    builtinTemplate: async (language) => Buffer.from(`PK-${language}`),
  });
  const get = (path: string, headers: Record<string, string> = {}) =>
    withTemplate(new Request(`http://tool-runtime:3010${path}`, { method: "GET", headers }));
  test("serves the template to the bearer only, in a known language", async () => {
    expect((await get("/templates/builtin.docx")).status).toBe(401);
    const response = await get("/templates/builtin.docx?language=en", {
      authorization: `Bearer ${TOKEN}`,
    });
    expect(response.status).toBe(200);
    expect(response.headers.get("content-type")).toContain("wordprocessingml.document");
    expect(response.headers.get("content-disposition")).toContain("eneo-template-en.docx");
    expect(await response.text()).toBe("PK-en");
    expect(
      (await get("/templates/builtin.docx?language=xx", { authorization: `Bearer ${TOKEN}` }))
        .status,
    ).toBe(400);
    // A handler without a template provider does not know the route.
    expect(
      (await handler(new Request("http://tool-runtime:3010/templates/builtin.docx"))).status,
    ).toBe(404);
  });
});

describe("editing a presentation", () => {
  function editor(presentation: (body: Buffer, edit: boolean) => Promise<Response>) {
    const handler = createHandler({ token: TOKEN, maxConcurrency: 4, endpoints: [], presentation });
    return (path = "edit", signal?: AbortSignal) =>
      handler(
        new Request(`http://tool-runtime:3010/presentations/${path}`, {
          method: "POST",
          headers: { authorization: `Bearer ${TOKEN}` },
          body: "{}",
          signal,
        }),
      );
  }

  test("saves made at the same moment wait their turn instead of being turned away", async () => {
    let release = () => {};
    const rendering = new Promise<void>((resolve) => (release = resolve));
    const rendered: boolean[] = [];
    const post = editor(async (_, edit) => {
      if (edit) await rendering;
      rendered.push(edit);
      return new Response("deck");
    });
    const gone = new AbortController();
    const saves = Array.from({ length: 12 }, () => post());
    const abandoned = post("edit", gone.signal);
    // Edits leave room for an administrator who uploads a template meanwhile.
    expect((await post("inspect")).status).toBe(200);
    // A save nobody waits for any more is not rendered when its turn comes.
    gone.abort();
    await abandoned;
    release();
    expect((await Promise.all(saves)).map((response) => response.status)).toEqual(
      Array(12).fill(200),
    );
    expect(rendered.filter(Boolean)).toHaveLength(12);
  });

  test("a save that is given up leaves the workers' queue too", async () => {
    const workers = new Scheduler(1);
    let release = () => {};
    const busy = workers.run(() => new Promise<void>((resolve) => (release = resolve)));
    let rendered = false;
    const post = editor(() =>
      workers.run(async () => {
        rendered = true;
        return new Response("deck");
      }),
    );
    const gone = new AbortController();
    const abandoned = post("edit", gone.signal);
    while (!workers.status.queued) await Bun.sleep(1);
    gone.abort();
    await abandoned;
    expect(workers.status.queued).toBe(0);
    release();
    await busy;
    expect(rendered).toBe(false);
  });

  test("only content at fault is refused; a failing renderer is unavailable", async () => {
    const status = async (error: Error) =>
      (await editor(() => Promise.reject(error))()).status;
    for (const code of ["INVALID_PRESENTATION", "INVALID_INPUT", "EXPORT_TOO_LARGE"])
      expect(await status(new ToolError(code, "At fault"))).toBe(422);
    for (const code of ["BUSY", "TIMEOUT", "SANDBOX_CRASH", "RENDER_FAILED"])
      expect(await status(new ToolError(code, "Try again"))).toBe(503);
    expect(await status(new Error("bug"))).toBe(500);
  });
});
