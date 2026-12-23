"""The gate's check that every attribute an exception class stores is read by Kanon's code or by
a test (docs/ARCHITECTURE.md section 8).

Vulture cannot check it: it matches by name, and `reason` or `region` is read on other objects.
So mypy, which knows the type of each object, is asked. In a temporary copy of `src` and `tests`,
each attribute an exception class stores is renamed where it is stored; every read of it then
fails with `"SomeError" has no attribute "reason"`. An attribute for which no such error comes
back is read nowhere.

A read mypy cannot type (`getattr`, a value of type `Any`) is not seen, so its attribute is
reported: type the reader. An attribute read through a base class or a subclass counts as read.

Mypy names a class without its module, so a read of one exception class could count for another
of the same name. Classes may share a name only while none of them stores or inherits an
attribute; otherwise the check refuses the name.

Usage: python scripts/check_exception_attributes.py [<repository root>]
"""

import ast
import re
import shutil
import subprocess
import sys
import tempfile
from collections import Counter, defaultdict
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

RENAMED = "_renamed_by_the_gate"
EXCEPTION_NAME = re.compile(r"(Error|Exception)$")
READ = re.compile(r'"(?P<owner>\w+)"(?: of "[^"]*")? has no attribute "(?P<name>\w+)"')
MYPY_COULD_NOT_CHECK = 2


@dataclass(frozen=True)
class Stored:
    """An attribute stored by an exception class; the column is where its name ends, in bytes."""

    owner: str
    name: str
    path: Path
    line: int
    end_column: int


def _base_name(base: ast.expr) -> str:
    return base.attr if isinstance(base, ast.Attribute) else getattr(base, "id", "")


def exception_bases(trees: dict[Path, ast.Module]) -> dict[str, set[str]]:
    """The exception classes, each with its bases; classes that share a name, with the bases of
    all of them. A class is one when its name or a base's ends in Error or Exception, or when a
    base is one."""
    bases: defaultdict[str, set[str]] = defaultdict(set)
    for tree in trees.values():
        for node in ast.walk(tree):
            if isinstance(node, ast.ClassDef):
                bases[node.name] |= {_base_name(base) for base in node.bases}
    found = {
        name
        for name, its_bases in bases.items()
        if any(EXCEPTION_NAME.search(each) for each in {name, *its_bases})
    }
    while more := {name for name in bases.keys() - found if bases[name] & found}:
        found |= more
    return {name: bases[name] for name in found}


def _stored_by(cls: ast.ClassDef, path: Path) -> Iterator[Stored]:
    """What the class stores: `self.x = ...` in its methods, and `x = ...` in its body."""
    for node in ast.walk(cls):
        if (
            isinstance(node, ast.Attribute)
            and isinstance(node.ctx, ast.Store)
            and _base_name(node.value) == "self"
        ):
            yield Stored(cls.name, node.attr, path, node.lineno, node.end_col_offset or 0)
    for statement in cls.body:
        if isinstance(statement, ast.Assign | ast.AnnAssign):
            for node in ast.walk(statement):
                if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
                    yield Stored(cls.name, node.id, path, node.lineno, node.end_col_offset or 0)


def stored_attributes(trees: dict[Path, ast.Module], exceptions: set[str]) -> list[Stored]:
    return [
        stored
        for path, tree in trees.items()
        for node in ast.walk(tree)
        if isinstance(node, ast.ClassDef) and node.name in exceptions
        for stored in _stored_by(node, path)
    ]


def _rename(attributes: list[Stored]) -> None:
    """Rename each attribute in its file, from the end of the file backwards, so that an earlier
    column stays where the syntax tree says it is."""
    for stored in sorted(attributes, key=lambda each: (each.line, each.end_column), reverse=True):
        lines = stored.path.read_bytes().splitlines(keepends=True)
        line = lines[stored.line - 1]
        lines[stored.line - 1] = (
            line[: stored.end_column] + RENAMED.encode() + line[stored.end_column :]
        )
        stored.path.write_bytes(b"".join(lines))


def _reads(root: Path) -> set[tuple[str, str]]:
    """The (class, attribute) of every read that mypy, run on the renamed copy, reports."""
    mypy = subprocess.run(
        [sys.executable, "-m", "mypy", "--cache-dir=/dev/null"],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    )
    if mypy.returncode == MYPY_COULD_NOT_CHECK:
        sys.exit(mypy.stdout + mypy.stderr)
    return {(found["owner"], found["name"]) for found in READ.finditer(mypy.stdout)}


def _ancestry(name: str, bases: dict[str, set[str]]) -> set[str]:
    """The class and the exception classes above it. A class may extend one of its own name, so
    each name is followed once."""
    found = {name}
    while more := {base for each in found for base in bases.get(each, ()) if base in bases} - found:
        found |= more
    return found


def ambiguous_names(
    trees: dict[Path, ast.Module], bases: dict[str, set[str]], attributes: list[Stored]
) -> list[str]:
    """The names that several exception classes share while one of them stores or inherits an
    attribute."""
    defined = Counter(
        node.name
        for tree in trees.values()
        for node in ast.walk(tree)
        if isinstance(node, ast.ClassDef) and node.name in bases
    )
    storing = {stored.owner for stored in attributes}
    return sorted(
        name for name, count in defined.items() if count > 1 and _ancestry(name, bases) & storing
    )


def main(root: Path) -> int:
    with tempfile.TemporaryDirectory() as directory:
        copy = Path(directory)
        shutil.copy(root / "pyproject.toml", copy)
        for part in ("src", "tests"):
            shutil.copytree(root / part, copy / part, ignore=shutil.ignore_patterns("__pycache__"))
        trees = {
            path: ast.parse(path.read_bytes(), str(path))
            for path in sorted((copy / "src").rglob("*.py"))
        }
        bases = exception_bases(trees)
        attributes = stored_attributes(trees, set(bases))
        if ambiguous := ambiguous_names(trees, bases, attributes):
            sys.stderr.write(
                "Several exception classes have each of these names, and one of them has an "
                f"attribute, so its reads cannot be told apart: {', '.join(ambiguous)}. "
                "Rename all but one.\n"
            )
            return 1
        _rename(attributes)
        reads = _reads(copy)
    found = [
        f"{stored.path.relative_to(copy)}:{stored.line}: {stored.owner}.{stored.name}"
        for stored in attributes
        if not any(
            name == stored.name
            and (stored.owner in _ancestry(owner, bases) or owner in _ancestry(stored.owner, bases))
            for owner, name in reads
        )
    ]
    for finding in found:
        sys.stdout.write(finding + "\n")
    if found:
        sys.stderr.write(
            "These exception attributes are read by no code and no test: delete them, or assert "
            "them (docs/ARCHITECTURE.md section 8).\n"
        )
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(Path(sys.argv[1] if len(sys.argv) > 1 else ".").resolve()))
