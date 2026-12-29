// Playwright matches the file name between spaces in the full title.
const spec = (pattern) => ` ${pattern}[.]spec[.]ts `;

// Balance whole walks by elapsed time, keeping a single worker on each stack.
// Runs 51271036330, 51274097335 and 51283437517 put each half of layout shift at ~500s.
// Pair those with shorter walks and keep the page-level axe scans separate.
const full = [
  ["walks-1", "@a11y-routes @phone|@contract @ipad|" + spec("(account|shell-headers)")],
  ["walks-2", "@a11y-routes @ipad"],
  ["walks-3", "@layout-odd|@a11y-routes @mini"],
  ["walks-4", "@contract @phone|@forced-colors|@motion"],
  ["walks-5", "@layout-even|@turn"],
  ["walks-6", "@keyboard @desktop|@text-size|@a11y-dark|" + spec("widget-[^ ]*")],
  // walks-6 already takes the dark scans from a11y.spec.ts.
  ["screens", spec("(a11y|(admin|assistant|chat|phone|knowledge|session|skills|space)-[^ ]*)"), "@a11y-dark"],
];

// Only names from this inventory enter Playwright's regular expression.
const core = [
  "smoke", "web-app", "auth-parity", "session-expiry", "csp", "chat", "chat-draft",
  "admin-user-editor", "assistant-document-template-parity", "widget-embed", "app-result",
  "migration-contracts",
];

const related = {
  minimal: [],
  account: ["account"],
  admin: ["admin-audit", "admin-content", "admin-federation", "admin-insights-parity", "admin-models",
    "admin-overview", "admin-providers", "admin-sharepoint", "admin-users", "models-parity", "governance-parity"],
  apps: ["app-result-actions", "editor-sections"],
  assistants: ["assistant-discovery", "assistant-editor-parity", "assistant-material-parity",
    "editor-sections", "document-templates-parity"],
  chat: ["answer-presentation", "chat-dock", "chat-parity", "mcp-tool-review"],
  dashboard: ["assistant-discovery", "navigation"],
  knowledge: ["knowledge-parity", "knowledge-tables", "space-knowledge", "admin-sharepoint",
    "sharepoint-demo", "sharepoint-parity"],
  skills: ["skills-parity"],
  spaces: ["space-members", "space-settings-parity", "space-knowledge"],
  widget: ["widget-preview"],
  "whats-new": ["navigation"],
};

export function prFlowSpecs(scope) {
  const extra = scope.split(",").flatMap((area) => {
    if (!Object.hasOwn(related, area)) throw new Error(`Unknown web-next area: ${area}`);
    return related[area];
  });
  return [...new Set([...core, ...extra])];
}

export function webNextMatrix(walkScope) {
  if (walkScope) {
    // The two broad phone walks keep every route. Share the ten cold loads
    // across runners without running two throttled browsers on the same host.
    const flows = spec("(" + prFlowSpecs(walkScope).join("|") + ")");
    return { include: [
      { leg: "pr-flows", grep: flows + "|@pr-core", grep_invert: "@upload-worker", upload_worker: true },
      { leg: "pr-phone", grep: spec("(ui-probes|responsive-measure)") + "|@axe-phone-light|@size-390x844|@pr-phone-layout",
        grep_invert: "@upload-worker" },
      { leg: "pr-walks", grep: "@layout-shift|@keyboard|@text-size|@forced-colors|@axe-phone-dark|@size-667x300",
        grep_invert: "@upload-worker|@pr-phone-layout", walk_scope: walkScope },
    ] };
  }
  const include = full.map(([leg, grep, exclude]) => ({
    leg, grep, grep_invert: exclude ? `@upload-worker|${exclude}` : "@upload-worker",
  }));
  // Unclaimed specs default to rest. Upload needs its own phase after the
  // pending-result assertions, with the worker running on this stack only.
  include.push({
    leg: "rest",
    grep: ".",
    grep_invert: ["@upload-worker", ...include.map(({ grep }) => grep)].join("|"),
    upload_worker: true,
  });
  return { include };
}
