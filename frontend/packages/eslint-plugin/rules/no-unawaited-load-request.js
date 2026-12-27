/**
 * A `load` that returns a request without waiting for it. When the server renders the page
 * nothing handles such a request that fails, and Node ends the process for everyone. The
 * page would also have to tell late data apart from data for a page that is no longer open.
 *
 * SvelteKit waits for what `load` returns, but not for what is inside it. This looks inside,
 * for calls that start with `eneo`, written there or held in a variable. It does not see a
 * request that another function sends, that goes by another name than `eneo`, or that a
 * spread or a later assignment adds.
 */

const FUNCTIONS = new Set([
  "ArrowFunctionExpression",
  "FunctionExpression",
  "FunctionDeclaration",
]);

/** What `… as T`, `… satisfies T` and `…!` hold. */
const withoutType = (node) => {
  let value = node;
  while (value.type.startsWith("TS")) value = value.expression;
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

/** What `eneo.apps.list().then(sort)` starts with, `eneo`, and its calls, last one first. */
const chainOf = (node) => {
  const calls = [];
  let current = withoutType(node);
  while (
    current.type === "CallExpression" ||
    current.type === "MemberExpression"
  ) {
    if (current.type === "CallExpression") calls.push(current);
    current = withoutType(
      current.type === "CallExpression" ? current.callee : current.object,
    );
  }
  return { start: current.type === "Identifier" && current.name, calls };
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
        "`load` returns this request without waiting for it, and on the server a failure would end the process. Await it here, or send it from the page.",
    },
  },

  create(context) {
    const { sourceCode } = context;

    const variableOf = (identifier) => {
      let scope = sourceCode.getScope(identifier);
      while (scope && !scope.set.has(identifier.name)) scope = scope.upper;
      return scope?.set.get(identifier.name);
    };

    /** Also several in one, as in `Promise.all([eneo.apps.list(), eneo.spaces.list()])`. */
    const isUnhandledRequest = (node) => {
      const { start, calls } = chainOf(node);
      if (calls.length === 0 || calls.some(handlesFailure)) return false;
      const first = calls.at(-1);
      // The address of an icon, not a request for it.
      if (start === "eneo") return method(first) !== "url";
      const [many] = first.arguments;
      return (
        start === "Promise" &&
        method(first) !== "allSettled" &&
        many?.type === "ArrayExpression" &&
        many.elements.some((element) => element && isUnhandledRequest(element))
      );
    };

    /** `request.catch(…)` on a line of its own. */
    const isHandledElsewhere = (variable) =>
      variable.references.some(
        ({ identifier: { parent } }) =>
          parent.type === "MemberExpression" &&
          parent.parent.callee === parent &&
          handlesFailure(parent.parent),
      );

    function check(node) {
      const value = withoutType(node);
      switch (value.type) {
        case "ObjectExpression":
          for (const property of value.properties)
            if (property.type === "Property") check(property.value);
          break;
        case "ArrayExpression":
          for (const element of value.elements) if (element) check(element);
          break;
        case "ConditionalExpression":
          check(value.consequent);
          check(value.alternate);
          break;
        case "LogicalExpression":
          check(value.left);
          check(value.right);
          break;
        case "Identifier": {
          const variable = variableOf(value);
          const declared = variable?.defs[0]?.node;
          if (
            declared?.type === "VariableDeclarator" &&
            declared.id.type === "Identifier" &&
            declared.init &&
            isUnhandledRequest(declared.init) &&
            !isHandledElsewhere(variable)
          )
            context.report({ node: value, messageId: "unawaited" });
          break;
        }
        case "CallExpression":
          if (isUnhandledRequest(value))
            context.report({ node: value, messageId: "unawaited" });
      }
    }

    function checkReturned(node) {
      const value = withoutType(node);
      if (value.type === "ConditionalExpression") {
        checkReturned(value.consequent);
        checkReturned(value.alternate);
      } else if (value.type === "ObjectExpression") check(value);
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
