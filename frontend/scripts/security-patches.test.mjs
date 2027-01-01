import assert from "node:assert/strict";
import { createRequire } from "node:module";
import test from "node:test";
import { pathToFileURL } from "node:url";
import vm from "node:vm";
import { YAMLException } from "js-yaml";

// Exercise the patched copy reached through the actual dependency chain.
const docs = createRequire(
  new URL("../apps/docs-site/package.json", import.meta.url),
);
const nextra = createRequire(docs.resolve("nextra"));
const glob = createRequire(nextra.resolve("fast-glob"));
const match = createRequire(glob.resolve("micromatch"));
const braces = match("braces");

// Exercise the resolution used by the beta's installed query devtools.
const webNext = createRequire(
  new URL("../apps/web-next/package.json", import.meta.url),
);
const reactQueryDevtools = createRequire(
  webNext.resolve("@tanstack/react-query-devtools"),
);
const queryDevtools = createRequire(
  reactQueryDevtools.resolve("@tanstack/query-devtools"),
);
const solid = createRequire(queryDevtools.resolve("solid-js"));
const { serialize, serializeAsync } = solid("seroval");

test("Mermaid parses metadata with the audited js-yaml package", async () => {
  const diagrams = createRequire(
    docs.resolve("@theguild/remark-mermaid/package.json"),
  );
  const { default: mermaid } = await import(
    pathToFileURL(diagrams.resolve("mermaid")).href
  );
  const flow = "flowchart LR\nA --> B";
  const parsed = await mermaid.parse(
    `---\nconfig:\n  theme: forest\n---\n${flow}`,
  );
  assert.equal(parsed.config.theme, "forest");

  // The embedded parser also rejects bad YAML, but owns a different error class.
  await assert.rejects(
    mermaid.parse(`---\ntitle: [bad\n---\n${flow}`),
    (error) => error instanceof YAMLException,
  );
});

function nestedAst() {
  let ast = { type: "text", value: "a" };
  for (let depth = 0; depth < 101; depth++)
    ast = { type: "brace", nodes: [ast] };
  return { type: "root", nodes: [ast] };
}

test("ordinary build glob patterns still compile and expand", () => {
  assert.deepEqual(braces.expand("src/{a,b}.{ts,tsx}"), [
    "src/a.ts",
    "src/a.tsx",
    "src/b.ts",
    "src/b.tsx",
  ]);
  assert.deepEqual(braces("a/{b,c}/d"), ["a/(b|c)/d"]);
  assert.deepEqual(braces.expand("foo/({a,b})"), ["foo/(a)", "foo/(b)"]);
  assert.equal(
    braces.stringify(braces.parse("{a,{b,{c}}"), { escapeInvalid: true }),
    "{a,{b,{c}}",
  );
});

test("CVE-2026-93687: all string entry points reject excessive nesting before recursion", () => {
  for (const pattern of [
    "{".repeat(101) + "a,b" + "}".repeat(101),
    "(".repeat(101) + "a" + ")".repeat(101),
    "{(".repeat(51) + "a,b" + ")}".repeat(51),
  ]) {
    for (const operation of [
      braces,
      braces.parse,
      braces.compile,
      braces.expand,
    ]) {
      assert.throws(() => operation(pattern), /exceeds max depth/);
    }
  }
  assert.throws(
    () => braces.parse("{{a,b},c}", { maxDepth: 1.5 }),
    /exceeds max depth/,
  );
  assert.throws(
    () =>
      braces.parse("{".repeat(101) + "a" + "}".repeat(101), {
        maxDepth: Infinity,
      }),
    /exceeds max depth/,
  );
});

test("prebuilt ASTs cannot bypass the depth guard", () => {
  for (const operation of [braces.compile, braces.expand, braces.stringify]) {
    assert.throws(() => operation(nestedAst()), /exceeds max depth/);
  }
});

test("cyclic parent references fail instead of hanging", () => {
  const ast = { type: "paren", nodes: [{ type: "text", value: "a" }] };
  ast.parent = ast;
  assert.throws(
    () =>
      vm.runInNewContext(
        "braces.expand(ast)",
        { braces, ast },
        { timeout: 250 },
      ),
    /parent chain contains a cycle/,
  );
});

test("CVE-2026-116583: typed array data cannot supply executable constructor names", async () => {
  const input = new Uint16Array([0, 42, 65535]).subarray(1);
  Object.defineProperty(input, "constructor", {
    value: { name: "(globalThis.injected = true, Uint16Array)" },
  });

  for (const serializeValue of [serialize, serializeAsync]) {
    for (const compactArrayBufferViews of [false, true]) {
      const output = await serializeValue(input, { compactArrayBufferViews });
      const context = { injected: false, atob };
      const restored = vm.runInNewContext(output, context, { timeout: 250 });

      assert.equal(context.injected, false);
      assert.equal(
        Object.prototype.toString.call(restored),
        "[object Uint16Array]",
      );
      assert.deepEqual(Array.from(restored), [42, 65535]);
    }
  }
});

test("CVE-2026-116582: RegExp output cannot close its HTML script element", async () => {
  const input = new RegExp(
    "[</script><script>globalThis.injected=true</script>]",
    "i",
  );

  for (const serializeValue of [serialize, serializeAsync]) {
    const output = await serializeValue(input);
    assert.doesNotMatch(output, /<\/script/i);
    const restored = vm.runInNewContext(output, {}, { timeout: 250 });
    assert.equal(restored.source, input.source);
    assert.equal(restored.flags, input.flags);
  }
});

test("RegExp named groups and lookbehinds retain their behavior after serialization", async () => {
  const input = /(?<=prefix-)(?<word>[a-z]+)/gi;

  for (const serializeValue of [serialize, serializeAsync]) {
    const output = await serializeValue(input);
    const restored = vm.runInNewContext(output, {}, { timeout: 250 });
    assert.equal(restored.source, input.source);
    assert.equal(restored.flags, input.flags);
    assert.equal(restored.exec("prefix-HELLO").groups.word, "HELLO");
    assert.equal(restored.test("other-value"), false);
  }
});
