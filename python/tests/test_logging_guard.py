"""No project code may log an exception object: the log keeps a sanitised summary instead.

The template's structlog pipeline renders a traceback's frame locals (a bearer token, a
private note), so exc_info, stack_info and logger.exception are banned in project code; use
review_sessions.problem.unexpected().
Upstream: https://github.com/Richard-Lynch/template-core/issues/224#issuecomment-7973986927
"""

import ast
from pathlib import Path

import review_sessions

SOURCE = Path(review_sessions.__file__).parent
BANNED_KEYWORDS = frozenset({"exc_info", "stack_info"})
BANNED_METHODS = frozenset({"exception", "exc_info"})
# Template-owned: it configures the pipeline itself and logs nothing.
TEMPLATE_OWNED = frozenset({SOURCE / "observability.py"})


def violations(tree: ast.AST) -> list[int]:
    found: list[int] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        keyword = any(k.arg in BANNED_KEYWORDS for k in node.keywords)
        method = isinstance(node.func, ast.Attribute) and node.func.attr in BANNED_METHODS
        if keyword or method:
            found.append(node.lineno)
    return found


def test_no_project_code_logs_an_exception_object() -> None:
    files = sorted(set(SOURCE.rglob("*.py")) - TEMPLATE_OWNED)
    assert files
    found = {
        str(path.relative_to(SOURCE)): lines
        for path in files
        if (lines := violations(ast.parse(path.read_text(), filename=str(path))))
    }
    assert found == {}, f"log a sanitised summary via problem.unexpected(): {found}"


def test_the_guard_sees_each_banned_form() -> None:
    code = "log.error('x', exc_info=e)\nlog.exception('x')\nlog.info('x', stack_info=True)\n"
    assert violations(ast.parse(code)) == [1, 2, 3]
    assert violations(ast.parse("log.error('x', error_id=i)\n")) == []
