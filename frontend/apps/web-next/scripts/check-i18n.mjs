// These flat use-intl catalogs belong to web-next. Dynamic lookups need
// focused tests at their call sites in addition to the literal check below.
import { readdirSync, readFileSync, statSync } from "node:fs";
import path from "node:path";

const appRoot = path.resolve(import.meta.dirname, "..");
const srcRoot = path.join(appRoot, "src");
const messagesDir = path.join(srcRoot, "lib", "i18n", "messages");
const locales = ["sv", "en"];

function readCatalog(locale) {
  const file = path.join(messagesDir, locale + ".json");
  const source = readFileSync(file, "utf8");
  const messages = JSON.parse(source);
  if (!messages || typeof messages !== "object" || Array.isArray(messages)) {
    throw new Error(file + " must contain a message object");
  }
  for (const [key, value] of Object.entries(messages)) {
    if (!key || key.includes(".") || typeof value !== "string") {
      throw new Error(file + " needs a flat key and a string value for " + JSON.stringify(key));
    }
  }

  // JSON.parse keeps only the last occurrence. Scan all JSON string tokens,
  // including values with escaped quotes. Decode keys before comparing them.
  const seen = new Set();
  for (const [, token, colon] of source.matchAll(/("(?:[^"\\]|\\.)*")\s*(:)?/g)) {
    if (!colon) continue;
    const key = JSON.parse(token);
    if (seen.has(key)) throw new Error("Duplicate i18n key in " + file + ": " + key);
    seen.add(key);
  }
  return messages;
}

const catalogs = Object.fromEntries(locales.map((locale) => [locale, readCatalog(locale)]));

function walk(dir, files = []) {
  for (const entry of readdirSync(dir)) {
    const file = path.join(dir, entry);
    const stat = statSync(file);
    if (stat.isDirectory()) {
      if (entry === "messages" && file === messagesDir) continue;
      walk(file, files);
      continue;
    }
    if (/\.(ts|tsx)$/.test(entry)) files.push(file);
  }
  return files;
}

function compareKeyParity(records) {
  const [baseLocale, ...otherLocales] = locales;
  const baseKeys = new Set(Object.keys(records[baseLocale] ?? {}));
  const failures = [];

  for (const locale of otherLocales) {
    const keys = new Set(Object.keys(records[locale] ?? {}));
    for (const key of baseKeys) {
      if (!keys.has(key)) failures.push(`"${key}" exists in ${baseLocale} but not ${locale}`);
    }
    for (const key of keys) {
      if (!baseKeys.has(key)) failures.push(`"${key}" exists in ${locale} but not ${baseLocale}`);
    }
  }

  return failures;
}

const parityFailures = compareKeyParity(catalogs);

const literalCallPattern = /\bt\(\s*["'`]([A-Za-z0-9_.-]+)["'`]/g;
const missing = [];

for (const file of walk(srcRoot)) {
  const source = readFileSync(file, "utf8");
  for (const match of source.matchAll(literalCallPattern)) {
    const key = match[1];
    const missingLocales = locales.filter((locale) => !Object.hasOwn(catalogs[locale], key));
    if (missingLocales.length > 0) {
      missing.push({
        file: path.relative(appRoot, file),
        key,
        locales: missingLocales
      });
    }
  }
}

if (parityFailures.length > 0 || missing.length > 0) {
  if (parityFailures.length > 0) {
    console.error("web-next i18n locale parity failed:");
    for (const failure of parityFailures) console.error(`  ${failure}`);
    console.error("");
  }

  if (missing.length > 0) {
    console.error("Missing web-next i18n keys for literal t(...) calls:");
    for (const item of missing) {
      console.error(`  ${item.file}: "${item.key}" missing in ${item.locales.join(", ")}`);
    }
  }
  console.error("Update src/lib/i18n/messages/{sv,en}.json together.");
  process.exit(1);
}

console.log("web-next i18n keys OK");
