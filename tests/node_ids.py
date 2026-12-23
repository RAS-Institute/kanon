"""The tests that a registry or a document names, and whether each is there."""

import ast
import re
from pathlib import Path

REPOSITORY_ROOT = Path(__file__).resolve().parent.parent
_NODE_ID = re.compile(r"`(tests/[^`]+::[^`]+)`")


def named_tests(markdown: str) -> list[str]:
    """The tests the text names, each written as code: `tests/<file>.py::<function>`."""
    return _NODE_ID.findall(markdown)


def names_a_test(node_id: str) -> bool:
    path, _, function = node_id.partition("::")
    test_file = REPOSITORY_ROOT / path
    if not (path and function and test_file.is_file()):
        return False
    tree = ast.parse(test_file.read_text(encoding="utf-8"))
    return any(
        isinstance(node, ast.FunctionDef) and node.name == function for node in ast.walk(tree)
    )
