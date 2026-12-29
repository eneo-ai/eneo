"""An error on the conversation path is logged without its text.

A provider's answer, a parser or a driver can quote the question, the answer
or a document in its error. Deleting a conversation does not reach the log,
so the modules that handle one log an error with `log_error`: its kinds and
where it was raised.
"""

import ast
import re
from collections.abc import Iterator
from pathlib import Path

import eneo

SOURCE_ROOT = Path(eneo.__file__).resolve().parent
CONVERSATION_PATH = (
    "assistants",
    "completion_models/infrastructure",
    "conversations",
    "help_assistants",
    "mcp_servers/application/bundled_tools.py",
    "mcp_servers/infrastructure/tool_approval.py",
    "redis/rate_limit.py",
    "server/middleware/cors.py",
    "server/protocol",
    "server/websockets",
    "sessions",
    "widgets/application",
)
# Deletes models, never sees a conversation, and names the constraint that
# stopped a deletion.
NOT_ON_THE_PATH = "completion_models/infrastructure/model_cleanup_worker.py"
# Here only some functions: what a tool call sent can be a document, and an HTTP
# error quotes the server's address, which can hold a password. `connect` is left
# out because it logs Eneo's own reasons too: test_mcp_client_error_logs.py runs it.
MCP_SERVERS = {
    "mcp_servers/infrastructure/client/mcp_client.py": {
        "_handle_session_message",
        "call_tool",
        "list_tools",
        "log_teardown_error",
        "read_resource",
    },
    "mcp_servers/infrastructure/proxy/mcp_proxy_session.py": {
        "_discover_identity_scoped_tools",
        "call_tool",
        "call_tools_parallel",
        "approved_app_view",
        "close",
        "refresh_tools",
    },
}
# Errors whose text never quotes content: Eneo's own sentences, and base64's.
OWN_SENTENCES = {
    "FileTooLargeException",
    "GeneratedDocumentRejected",
    "binascii.Error",
}
LOG_METHODS = frozenset(
    ("debug", "info", "warning", "error", "critical", "exception", "log")
)


def _is_logger(node: ast.expr) -> bool:
    """`logger`, `self._log`, the `logging` module, or `get_logger(...)` itself."""
    if isinstance(node, ast.Call):
        node = node.func
        names = {"get_logger", "getLogger"}
    else:
        names = {"log", "logger", "logging"}
    return ast.unparse(node).rpartition(".")[2].lstrip("_") in names


def _quotes(node: ast.AST, texts: set[str]) -> bool:
    """Whether `node` can evaluate to the text of an error named in `texts`."""
    match node:
        case ast.Name():
            return node.id in texts
        case ast.Call(func=ast.Name(id="type" | "isinstance" | "error_facts")):
            return False
        case ast.Attribute(attr="code" | "status_code") | ast.Compare():
            return False
    return any(_quotes(child, texts) for child in ast.iter_child_nodes(node))


def _names_an_error(node: ast.expr | None) -> bool:
    return node is not None and any(
        isinstance(part, ast.Name | ast.Attribute)
        and ast.unparse(part).endswith(("Exception", "ExceptionGroup", "Error"))
        for part in ast.walk(node)
    )


def _errors(node: ast.AST) -> set[str]:
    """The names that hold an error in a handler or a function: the one caught,
    a parameter, and what the code itself asks whether it is an error, as it must
    with the results of `gather(..., return_exceptions=True)`."""
    match node:
        case ast.ExceptHandler(type=caught, name=str(name)):
            kinds = caught.elts if isinstance(caught, ast.Tuple) else [caught]
            own = {ast.unparse(kind) for kind in kinds if kind} <= OWN_SENTENCES
            return set() if own else {name}
        case ast.FunctionDef() | ast.AsyncFunctionDef():
            parameters = [
                *node.args.posonlyargs,
                *node.args.args,
                *node.args.kwonlyargs,
            ]
            asked = {
                part.args[0].id
                for part in ast.walk(node)
                if isinstance(part, ast.Call)
                and ast.unparse(part.func) == "isinstance"
                and isinstance(part.args[0], ast.Name)
                and _names_an_error(part.args[1])
            }
            return asked | {
                each.arg for each in parameters if _names_an_error(each.annotation)
            }
    return set()


def _texts(node: ast.AST) -> set[str]:
    """The errors held in `node` and every name assigned from their text."""
    texts = _errors(node)
    assigned = [
        (each.value, each.targets if isinstance(each, ast.Assign) else [each.target])
        for each in ast.walk(node)
        if isinstance(each, ast.Assign | ast.AnnAssign | ast.AugAssign | ast.NamedExpr)
        and each.value is not None
    ]
    while (
        added := {
            target.id
            for value, targets in assigned
            if _quotes(value, texts)
            for target in targets
            if isinstance(target, ast.Name)
        }
        - texts
    ):
        texts |= added
    return texts


def _logged_texts(node: ast.AST, texts: set[str]) -> Iterator[str]:
    """Each log call in `node` that can carry an error's text or traceback."""
    if isinstance(node, ast.ExceptHandler | ast.FunctionDef | ast.AsyncFunctionDef):
        texts = texts | _texts(node)
    if isinstance(node, ast.Call):
        helper = isinstance(node.func, ast.Name) and node.func.id == "log_error"
        method = (
            node.func.attr
            if isinstance(node.func, ast.Attribute) and _is_logger(node.func.value)
            else None
        )
        # A level is a number, whatever it was worked out from.
        before_the_message = 2 if helper else 1 if method == "log" else 0
        values = [
            *node.args[before_the_message:],
            *(
                keyword.value
                for keyword in node.keywords
                if not (helper and keyword.arg == "error")
            ),
        ]
        if (helper or method in LOG_METHODS) and (
            method == "exception"
            or any(keyword.arg == "exc_info" for keyword in node.keywords)
            or any("format_exc" in ast.unparse(value) for value in values)
            or any(_quotes(value, texts) for value in values)
        ):
            yield f"{node.lineno}: {ast.unparse(node)}"
    for child in ast.iter_child_nodes(node):
        yield from _logged_texts(child, texts)


def _conversation_code() -> Iterator[tuple[str, ast.AST]]:
    for place in CONVERSATION_PATH:
        path = SOURCE_ROOT / place
        assert path.exists(), place
        for file in [path] if path.is_file() else sorted(path.rglob("*.py")):
            name = file.relative_to(SOURCE_ROOT).as_posix()
            if name != NOT_ON_THE_PATH:
                yield name, ast.parse(file.read_text())
    for name, functions in MCP_SERVERS.items():
        found = {
            node.name: node
            for node in ast.walk(ast.parse((SOURCE_ROOT / name).read_text()))
            if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef)
            and node.name in functions
        }
        assert set(found) == functions, name
        for node in found.values():
            yield name, node


def test_no_error_text_is_logged_on_the_conversation_path():
    assert [
        f"{name}:{call}"
        for name, tree in _conversation_code()
        for call in _logged_texts(tree, set())
    ] == [], "log it with eneo.observability.error_log.log_error"


def test_no_log_line_about_an_mcp_server_has_its_address():
    """It can hold a password or a key. The server's name says which one it is."""
    assert [
        f"{file.name}:{node.lineno}: {ast.unparse(node)}"
        for file in sorted((SOURCE_ROOT / "mcp_servers").rglob("*.py"))
        for node in ast.walk(ast.parse(file.read_text()))
        if isinstance(node, ast.Call)
        and (
            ast.unparse(node.func) == "log_error"
            or isinstance(node.func, ast.Attribute)
            and node.func.attr in LOG_METHODS
            and _is_logger(node.func.value)
        )
        and any(
            re.fullmatch(r"(?:.*_)?(?:url|endpoint|address)", name)
            for part in ast.walk(node)
            for name in [getattr(part, "id", None) or getattr(part, "attr", "")]
        )
    ] == []


def test_a_refused_documents_sentence_names_only_its_type():
    """`OWN_SENTENCES` trusts it, and everything in the file is a tool's."""
    tree = ast.parse((SOURCE_ROOT / "files/generated_documents.py").read_text())
    sentences = [
        node.args[0]
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and ast.unparse(node.func) == "GeneratedDocumentRejected"
    ]
    assert sentences

    assert {
        ast.unparse(part)
        for sentence in sentences
        for part in ast.walk(sentence)
        if not isinstance(part, ast.Constant | ast.JoinedStr | ast.FormattedValue)
        and not isinstance(part, ast.expr_context)
    } == {"mime_type"}


def test_the_check_tells_an_errors_text_from_its_facts():
    """Mutant: the detector accepts any call, so the check above says nothing."""
    tree = ast.parse(
        """
try: ...
except Exception as e:
    logger.exception("a traceback")
    self._logger.warning("a traceback", exc_info=True)
    logger.error(traceback.format_exc())
    logger.info(f"in the message: {e}")
    logger.error("as an argument: %s", e)
    logger.warning("in extra", extra={"error": str(e)})
    reason = describe(e)
    message = f"Could not answer: {reason}"
    logger.error(message)
    detail: str = str(e)
    logging.error("through the module: %s", detail)
    if text := getattr(e, "message", None):
        get_logger(__name__).error("not named first: %s", text)
    log_error(logger, logging.ERROR, "beside the facts: %s", e, error=e)
    logger.log(how_serious(e), "after a level of its own: %s", e)
    approval.exception("not a log")
    logger.info("its kind: %s", type(e).__name__)
    logger.info("its code: %s", e.error.code if isinstance(e, McpError) else None)
    logger.info("its facts", extra={**error_facts(e)})
    log_error(logger, logging.ERROR, "its facts", error=e)
    log_error(logger, how_serious(e), "its facts", error=e)
    logger.log(how_serious(e), "its kind: %s", type(e).__name__)
except (GeneratedDocumentRejected, binascii.Error) as own:
    logger.warning("Eneo's sentence: %s", own)
except (GeneratedDocumentRejected, ValueError) as mixed:
    logger.warning("anyone's sentence: %s", mixed)

def report(server: str, failure: BaseException | None) -> None:
    logger.warning("a parameter: %s of %s", failure, server)
    log_error(logger, logging.ERROR, "its facts of %s", server, error=failure)
    logger.info("whether there is one: %s", failure is not None)

async def close(clients):
    results = await asyncio.gather(*clients, return_exceptions=True)
    for server, result in zip(clients, results):
        if isinstance(result, BaseException):
            logger.warning("a result: %s of %s", result, server)
            log_error(logger, logging.ERROR, "its facts of %s", server, error=result)
"""
    )

    assert [call.split(": ", 1)[1] for call in _logged_texts(tree, set())] == [
        "logger.exception('a traceback')",
        "self._logger.warning('a traceback', exc_info=True)",
        "logger.error(traceback.format_exc())",
        "logger.info(f'in the message: {e}')",
        "logger.error('as an argument: %s', e)",
        "logger.warning('in extra', extra={'error': str(e)})",
        "logger.error(message)",
        "logging.error('through the module: %s', detail)",
        "get_logger(__name__).error('not named first: %s', text)",
        "log_error(logger, logging.ERROR, 'beside the facts: %s', e, error=e)",
        "logger.log(how_serious(e), 'after a level of its own: %s', e)",
        'logger.warning("anyone\'s sentence: %s", mixed)',
        "logger.warning('a parameter: %s of %s', failure, server)",
        "logger.warning('a result: %s of %s', result, server)",
    ]
