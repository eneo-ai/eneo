/**
 * A `load` that returns a request without waiting for it. When the server renders the page
 * nothing handles such a request that fails. Node ends the process for that, unless a hook
 * steps in as `surviveFailedRequest` does in `hooks.server.ts` outside development. The page
 * would also have to tell late data apart from data for a page that is no longer open.
 *
 * SvelteKit waits for what `load` returns, but not for what is inside it. This looks inside,
 * for calls that start with `eneo`, written there or held in a variable. It does not see a
 * request that another function sends, that goes by another name than `eneo`, or that a
 * spread or a later assignment adds. It takes for granted that a handler runs, also one
 * that is added under a condition.
 */

const FUNCTIONS = new Set([
  "ArrowFunctionExpression",
  "FunctionExpression",
  "FunctionDeclaration",
]);

/** What `… as T`, `… satisfies T`, `…!` and `eneo?.…` hold. */
const withoutType = (node) => {
  let value = node;
  while (value.type.startsWith("TS") || value.type === "ChainExpression")
    value = value.expression;
  return value;
};

/** `load = (…) satisfies PageLoad` and `load = … as PageLoad` hold the function inside. */
const isLoad = (fn) => {
  let node = fn.parent;
  while (node?.type.startsWith("TS")) node = node.parent;
  const named = fn.type === "FunctionDeclaration" ? fn : node;
  return named?.id?.name === "load";
};

const enclosingFunction = (node) => {
  let current = node.parent;
  while (current && !FUNCTIONS.has(current.type)) current = current.parent;
  return current;
};

const method = (call) => call.callee.property?.name;

const handlesFailure = (call) =>
  (method(call) === "catch" && call.arguments.length > 0) ||
  (method(call) === "then" && call.arguments.length > 1);

/** @type {import("eslint").Rule.RuleModule} */
const rule = {
  meta: {
    type: "problem",
    schema: [],
    messages: {
      unawaited:
        "`load` returns this request without waiting for it, so nothing handles a failure when the server renders the page. Await it here, or send it from the page.",
    },
  },

  create(context) {
    const { sourceCode } = context;

    const variableOf = (identifier) => {
      let scope = sourceCode.getScope(identifier);
      while (scope && !scope.set.has(identifier.name)) scope = scope.upper;
      return scope?.set.get(identifier.name);
    };

    /** What a variable is declared with. Not for one of `through`, which holds itself. */
    const heldBy = (node, through) => {
      if (node.type !== "Identifier" || node.name === "eneo") return null;
      const variable = variableOf(node);
      const declared = variable?.defs[0]?.node;
      return declared?.type === "VariableDeclarator" &&
        declared.id.type === "Identifier" &&
        !through.some((earlier) => variableOf(earlier) === variable)
        ? declared.init
        : null;
    };

    /**
     * What a value may be: what a variable holds, and either part of a choice.
     * `through` are the variables on the way there, the first one first.
     */
    const possible = (node, through) => {
      const value = withoutType(node);
      const held = heldBy(value, through);
      if (held) return possible(held, [...through, value]);
      if (value.type === "ConditionalExpression")
        return [value.consequent, value.alternate].flatMap((part) =>
          possible(part, through),
        );
      if (value.type === "LogicalExpression")
        return [value.left, value.right].flatMap((part) =>
          possible(part, through),
        );
      return [{ value, through }];
    };

    /** `eneo`, and what it has: `eneo.apps`. */
    const isEneo = (node, through) =>
      possible(node, through).some((one) =>
        one.value.type === "MemberExpression"
          ? isEneo(one.value.object, one.through)
          : one.value.type === "Identifier" && one.value.name === "eneo",
      );

    /** Also what comes of one, and several in one: `Promise.all([eneo.apps.list(), spaces])`. */
    const isUnhandledRequest = (node, through) =>
      possible(node, through).some((one) => {
        const call = one.value;
        if (call.type !== "CallExpression" || handlesFailure(call))
          return false;
        const callee = withoutType(call.callee);
        if (callee.type !== "MemberExpression") return false;
        // The address of an icon, not a request for it.
        if (isEneo(callee.object, one.through)) return method(call) !== "url";
        if (callee.object.name !== "Promise")
          return isUnhandledRequest(callee.object, one.through);
        return (
          method(call) !== "allSettled" &&
          call.arguments.length > 0 &&
          possible(call.arguments[0], one.through).some(
            (many) =>
              many.value.type === "ArrayExpression" &&
              many.value.elements.some(
                (element) =>
                  element && isUnhandledRequest(element, many.through),
              ),
          )
        );
      });

    /** `request.catch(…)` on a line of its own. */
    const isHandledElsewhere = (identifier) =>
      variableOf(identifier).references.some(
        ({ identifier: { parent } }) =>
          parent.type === "MemberExpression" &&
          parent.parent.callee === parent &&
          handlesFailure(parent.parent),
      );

    /** Reports the requests in a value, each at the first variable that led to it. */
    function check(node, before = []) {
      for (const { value, through } of possible(node, before)) {
        const parts =
          value.type === "ObjectExpression"
            ? value.properties.map((property) => property.value)
            : value.type === "ArrayExpression"
              ? value.elements
              : null;
        if (parts) {
          for (const part of parts) if (part) check(part, through);
        } else if (
          isUnhandledRequest(value, through) &&
          !through.some(isHandledElsewhere)
        )
          context.report({
            node: through[0] ?? value,
            messageId: "unawaited",
          });
      }
    }

    function checkReturned(node) {
      for (const { value, through } of possible(node, []))
        if (value.type === "ObjectExpression") check(value, through);
    }

    return {
      ReturnStatement(node) {
        const fn = enclosingFunction(node);
        if (fn && isLoad(fn) && node.argument) checkReturned(node.argument);
      },
      ArrowFunctionExpression(node) {
        if (isLoad(node) && node.body.type !== "BlockStatement")
          checkReturned(node.body);
      },
    };
  },
};

export default rule;
