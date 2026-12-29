"""Object storage errors that stop Eneo are logged with their own message.

`startup()` logs the message of these errors as it is, so each has to be a
sentence of Eneo's own. Another error's text can quote a driver, its query
parameters or a stored value.
"""

import ast
from collections.abc import Iterator
from pathlib import Path

import eneo

SOURCE_ROOT = Path(eneo.__file__).resolve().parent
LOGGED_ERRORS = frozenset(
    {
        "ObjectContentConfigurationError",
        "ObjectStoreConnectionError",
        # Their text becomes that of an ObjectContentConfigurationError.
        "ObjectStoreKeepsVersionsError",
        "ObjectStorePermissionError",
    }
)
# What a sentence may name besides fixed text: a bucket, a permission, a count,
# or what is wrong with a setting, without its value.
NAMED_VALUES = frozenset(
    {
        "bucket",
        "stale.bucket",
        "row.bucket",
        "permission",
        "missing",
        "expected_total",
        "problems",
    }
)


def _parsed(source: str) -> ast.Module:
    """The tree of `source`; a name imported `as` another reads as the original."""
    tree = ast.parse(source)
    originals = {
        alias.asname: alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom)
        for alias in node.names
        if alias.asname
    }
    for node in ast.walk(tree):
        if isinstance(node, ast.Name):
            node.id = originals.get(node.id, node.id)
    return tree


def _names(node: ast.expr | None) -> list[str]:
    """The class names in `except X`, `except (X, Y)` or a call's target."""
    nodes = node.elts if isinstance(node, ast.Tuple) else [node]
    return [
        getattr(item, "id", None) or getattr(item, "attr", "")
        for item in nodes
        if item is not None
    ]


def _logged_errors(trees: list[ast.Module]) -> frozenset[str]:
    """`LOGGED_ERRORS` with every class derived from one of them."""
    found = set(LOGGED_ERRORS)
    classes = [
        node
        for tree in trees
        for node in ast.walk(tree)
        if isinstance(node, ast.ClassDef)
    ]
    while added := {
        node.name
        for node in classes
        if node.name not in found
        and any(set(_names(base)) & found for base in node.bases)
    }:
        found |= added
    return frozenset(found)


def _is_own_sentence(message: ast.expr, passed_on: frozenset[str]) -> bool:
    if isinstance(message, ast.Constant):
        return isinstance(message.value, str)
    if isinstance(message, ast.JoinedStr):
        return all(
            ast.unparse(part.value) in NAMED_VALUES
            for part in message.values
            if isinstance(part, ast.FormattedValue)
        )
    return ast.unparse(message) in {f"str({name})" for name in passed_on}


def _other_texts(
    node: ast.AST, logged: frozenset[str], passed_on: frozenset[str] = frozenset()
) -> Iterator[str]:
    """Each construction of a `logged` error whose message is not Eneo's own.

    `passed_on` names the caught errors in scope that are `logged` themselves:
    their sentence may be passed on.
    """
    if isinstance(node, ast.ExceptHandler) and node.name:
        own = bool(node.type) and set(_names(node.type)) <= logged
        passed_on = passed_on | {node.name} if own else passed_on - {node.name}
    if (
        isinstance(node, ast.Call)
        and set(_names(node.func)) & logged
        and not (
            len(node.args) == 1
            and not node.keywords
            and _is_own_sentence(node.args[0], passed_on)
        )
    ):
        yield f"{node.lineno}: {ast.unparse(node)}"
    for child in ast.iter_child_nodes(node):
        yield from _other_texts(child, logged, passed_on)


def test_a_logged_object_storage_error_carries_only_eneos_own_words():
    trees = {path: _parsed(path.read_text()) for path in SOURCE_ROOT.rglob("*.py")}
    logged = _logged_errors(list(trees.values()))

    assert [
        f"{path.relative_to(SOURCE_ROOT)}:{found}"
        for path, tree in trees.items()
        for found in _other_texts(tree, logged)
    ] == []


def test_the_check_tells_a_fixed_sentence_from_a_quoted_error():
    """Mutant: the detector accepts any message, so the check above says nothing."""
    tree = _parsed(
        """
from eneo.object_content.content import ObjectContentConfigurationError as Refusal
class Derived(ObjectStoreConnectionError): ...
class Deeper(Derived): ...
def ok(bucket):
    raise ObjectContentConfigurationError(f"Bucket {bucket!r} keeps versions")
def passes_on():
    try: ...
    except (ObjectStoreKeepsVersionsError, Derived) as error:
        raise ObjectContentConfigurationError(str(error)) from error
def quotes_a_driver():
    try: ...
    except (Derived, SQLAlchemyError) as error:
        raise ObjectContentConfigurationError(str(error)) from error
def quotes_in_a_sentence(error):
    raise Deeper(f"Could not read the key: {error}")
def hides_it(error, detail):
    raise errors.Derived(detail)
def hides_behind_another_name(error):
    raise Refusal(repr(error))
"""
    )
    logged = _logged_errors([tree])

    assert {"Derived", "Deeper"} <= logged
    assert [found.split(": ", 1)[1] for found in _other_texts(tree, logged)] == [
        "ObjectContentConfigurationError(str(error))",
        "Deeper(f'Could not read the key: {error}')",
        "errors.Derived(detail)",
        "ObjectContentConfigurationError(repr(error))",
    ]
