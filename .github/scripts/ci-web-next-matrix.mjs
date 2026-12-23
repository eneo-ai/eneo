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

const focused = [
  ["pr-walks", spec("(a11y-routes|forced-colors|keyboard-focus|layout-shift|responsive-contract|responsive-text-size|turn-and-resize)")],
  ["pr-pages", spec("(a11y|motion|shell-headers)")],
  ["pr-screens", spec("(admin|assistant|document|editor|knowledge|resource|sharepoint|skills|space)-[^ ]*")],
];

export function webNextMatrix(walkScope) {
  const groups = walkScope ? focused : full;
  const include = groups.map(([leg, grep, exclude]) => ({
    leg, grep, grep_invert: exclude ? `@upload-worker|${exclude}` : "@upload-worker",
  }));
  // Unclaimed specs default to rest. Upload needs its own phase after the
  // pending-result assertions, with the worker running on this stack only.
  include.push({
    leg: walkScope ? "pr-rest" : "rest",
    grep: ".",
    grep_invert: ["@upload-worker", ...include.map(({ grep }) => grep)].join("|"),
    upload_worker: true,
  });
  return { include };
}
