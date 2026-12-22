// Keep the stack count unchanged for a full develop PR. Separate slow-phone
// layout measurements from the two page-level axe scans. The grouping uses
// case durations from runs 51032186850, 51124887408 and 51133208785.
const spec = (pattern) => ` ${pattern}[.]spec[.]ts `;
const full = [
  ["odd", "@layout-odd|@a11y-routes @mini|@motion"],
  ["even", "@layout-even|@turn|" + spec("widget-[^ ]*")],
  ["tablet", "@contract @ipad|@a11y-routes @phone|" + spec("account")],
  ["phone", "@contract @phone|@text-size|" + spec("shell-headers")],
  ["axe", "@a11y-routes @ipad"],
  ["keyboard", "@keyboard @desktop|@forced-colors|@a11y-dark"],
  // The keyboard stack owns the dark scans in a11y.spec.ts.
  ["screens", spec("(a11y|(admin|assistant|chat|phone|knowledge|session|space)-[^ ]*)"), "@a11y-dark"],
];

const focused = [
  ["walks", spec("(a11y-routes|forced-colors|keyboard-focus|layout-shift|responsive-contract|responsive-text-size|turn-and-resize)")],
  ["pages", spec("(a11y|motion|shell-headers)")],
  ["screens", spec("(admin|assistant|document|editor|knowledge|resource|sharepoint|skills|space)-[^ ]*")],
];

export function webNextPrMatrix(walkScope) {
  const groups = walkScope ? focused : full;
  const include = groups.map(([name, grep, exclude]) => ({
    leg: `pr-${name}`, grep, grep_invert: exclude ? `@upload-worker|${exclude}` : "@upload-worker",
  }));
  // Unclaimed specs default to rest. Upload needs its own phase after the
  // pending-result assertions, with the worker running on this stack only.
  include.push({
    leg: "pr-rest",
    grep: ".",
    grep_invert: ["@upload-worker", ...include.map(({ grep }) => grep)].join("|"),
    upload_worker: true,
  });
  return { include };
}
