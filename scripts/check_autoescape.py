"""The gate's check that Python code never switches autoescaping off (docs/ARCHITECTURE.md
section 8).

Ruff's banned-API rule refuses `mark_safe` and its relatives by name. Two routes it cannot see
are refused here, outside `kanon/web/safe.py`, which a reviewer reads in full:

- `__html__`: Django trusts any object with this attribute as already escaped (what the banned
  `html_safe` adds). Any mention of the name is refused, so that a method, an assignment,
  `setattr(cls, "__html__", ...)` and `type(name, bases, {"__html__": ...})` all fail.
- `autoescape`: given to a template `Context` or `Engine`, anything but `True` switches escaping
  off for a whole render. A keyword argument or a dictionary key of that name is refused unless
  its value is the literal `True`, as is any other use of the name (an attribute set, a
  subscript, a string handed to `setattr`).

The check reads the syntax tree rather than the text, so that spacing and spelling do not hide
a use, and `autoescape=True`, which keeps escaping on, passes.

Usage: python scripts/check_autoescape.py <directory>...
"""

import ast
import sys
from collections.abc import Iterator
from pathlib import Path

HTML = "__html__"
AUTOESCAPE = "autoescape"
EXEMPT = ("kanon", "web", "safe.py")


def _is_true(node: ast.AST | None) -> bool:
    return isinstance(node, ast.Constant) and node.value is True


def _kept_on(tree: ast.AST) -> set[int]:
    """The nodes that name `autoescape` only to keep it on: a keyword argument or dictionary key
    whose value is the literal `True`."""
    kept = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.keyword) and node.arg == AUTOESCAPE and _is_true(node.value):
            kept.add(id(node))
        if isinstance(node, ast.Dict):
            kept.update(
                id(key)
                for key, value in zip(node.keys, node.values, strict=True)
                if isinstance(key, ast.Constant) and key.value == AUTOESCAPE and _is_true(value)
            )
    return kept


# The field that holds the identifier, for each kind of node that can name an attribute.
_NAMING_FIELD: dict[type[ast.AST], str] = {
    ast.FunctionDef: "name",
    ast.AsyncFunctionDef: "name",
    ast.ClassDef: "name",
    ast.Name: "id",
    ast.Attribute: "attr",
    ast.keyword: "arg",
}


def _name_of(node: ast.AST) -> object:
    """The identifier or string constant a node spells; None for any other node."""
    if isinstance(node, ast.Constant):
        return node.value
    field = _NAMING_FIELD.get(type(node))
    return None if field is None else getattr(node, field)


def findings(source: str, filename: str) -> Iterator[str]:
    """Each use in `source` that switches autoescaping off, as `file:line: name`."""
    tree = ast.parse(source, filename)
    kept = _kept_on(tree)
    for node in ast.walk(tree):
        if id(node) not in kept and _name_of(node) in {HTML, AUTOESCAPE}:
            yield f"{filename}:{getattr(node, 'lineno', 0)}: {_name_of(node)}"


def main(directories: list[str]) -> int:
    found = [
        finding
        for directory in directories
        for path in sorted(Path(directory).rglob("*.py"))
        if path.parts[-len(EXEMPT) :] != EXEMPT
        for finding in findings(path.read_text(encoding="utf-8"), str(path))
    ]
    for finding in found:
        sys.stdout.write(finding + "\n")
    if found:
        sys.stderr.write(
            "Python may not switch autoescaping off (__html__, or autoescape other than True)"
            " outside kanon.web.safe (docs/ARCHITECTURE.md section 8).\n"
        )
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:] or ["src"]))
