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

    /** What a variable is declared with, once: `path` ends one that holds itself. */
    const heldBy = (node, path) => {
      if (node.type !== "Identifier" || node.name === "eneo") return null;
      const declared = variableOf(node)?.defs[0]?.node;
      return declared?.type === "VariableDeclarator" &&
        declared.id.type === "Identifier" &&
        !path.includes(declared.init)
        ? declared.init
        : null;
    };

    /**
     * What `eneo.apps.list().then(sort)` starts with, `eneo`, and its calls, last one first.
     * A variable stands for what it holds, but not for a function that is called.
     */
    const chainOf = (node, path) => {
      const calls = [];
      let current = withoutType(node);
      for (;;) {
        if (current.type === "CallExpression") {
          calls.push(current);
          current = withoutType(current.callee);
          if (current.type === "Identifier") break;
        } else if (current.type === "MemberExpression") {
          current = withoutType(current.object);
        } else {
          const held = heldBy(current, path);
          if (!held) break;
          path = [...path, held];
          current = withoutType(held);
        }
      }
      return {
        start: current.type === "Identifier" && current.name,
        calls,
        path,
      };
    };

    /** Also several in one, which fails with any of them: `Promise.all([eneo.apps.list(), spaces])`. */
    const isUnhandledRequest = (node, path) => {
      const chain = chainOf(node, path);
      if (chain.calls.length === 0 || chain.calls.some(handlesFailure))
        return false;
      const first = chain.calls.at(-1);
      // The address of an icon, not a request for it.
      if (chain.start === "eneo") return method(first) !== "url";
      const [many] = first.arguments;
      return (
        chain.start === "Promise" &&
        method(first) !== "allSettled" &&
        many?.type === "ArrayExpression" &&
        many.elements.some(
          (element) => element && isUnhandledRequest(element, chain.path),
        )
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

    /** Reports the requests in a value. One that a variable holds is reported at `place`. */
    function check(node, place, path = []) {
      const value = withoutType(node);
      const checkPart = (part) => part && check(part, place, path);
      switch (value.type) {
        case "ObjectExpression":
          for (const property of value.properties)
            if (property.type === "Property") checkPart(property.value);
          break;
        case "ArrayExpression":
          value.elements.forEach(checkPart);
          break;
        case "ConditionalExpression":
          checkPart(value.consequent);
          checkPart(value.alternate);
          break;
        case "LogicalExpression":
          checkPart(value.left);
          checkPart(value.right);
          break;
        case "Identifier": {
          const held = heldBy(value, path);
          if (held && !isHandledElsewhere(variableOf(value)))
            check(held, place ?? value, [...path, held]);
          break;
        }
        case "CallExpression":
          if (isUnhandledRequest(value, path))
            context.report({ node: place ?? value, messageId: "unawaited" });
      }
    }

    function checkReturned(node, place, path = []) {
      const value = withoutType(node);
      const held = heldBy(value, path);
      if (held) {
        checkReturned(held, place ?? value, [...path, held]);
      } else if (value.type === "ConditionalExpression") {
        checkReturned(value.consequent, place, path);
        checkReturned(value.alternate, place, path);
      } else if (value.type === "ObjectExpression") check(value, place, path);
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
