"""The gateway package offers its entries and nothing behind them.

The calls behind the entries (`embed`, `complete`, `rerank`), the check that picks the
answering profile and the work limits take or serve any profile the caller passes, active or
not. None of them, and no module the gateway uses, may be reached from outside the package:
not as an attribute, not by `from kanon.ai.gateway import ...`, and not by a module name
written as a string in `src`.
"""

import ast
import importlib
import re
from pathlib import Path
from typing import Final

import pytest

from kanon.ai import gateway

ENTRIES: Final = {
    "Explanation",
    "Reranking",
    "active_embed_identity",
    "active_identity",
    "adapter_kind_serves",
    "embed_passages",
    "embed_queries",
    "explain",
    "rerank",
}

# Each of these took, or reached something that takes, a profile the caller chose.
NAMES_BEHIND_THE_ENTRIES: Final = [
    "embed",
    "complete",
    "call_reranker",
    "answering_profile",
    "WORK_CALL_LIMITS",
    "CallLimits",
    "registry",
    "active_profile",
]
# `from kanon.ai.gateway import calls` still finds these through `sys.modules`, as Python does
# for every loaded submodule; the import contracts and the scan below refuse that import in src.
SUBMODULES: Final = ["calls", "entries", "probe"]

GATEWAY: Final = "kanon.ai.gateway"
SRC: Final = Path(__file__).resolve().parents[2] / "src"
GATEWAY_PACKAGE: Final = SRC / "kanon" / "ai" / "gateway"
SUBMODULE_NAME: Final = re.compile(r"kanon\.ai\.gateway\.\w+(\.\w+)*")


def test_the_public_names_of_the_gateway_are_exactly_its_entries() -> None:
    public = {name for name in vars(gateway) if not name.startswith("_")}

    assert public == ENTRIES


@pytest.mark.parametrize("name", NAMES_BEHIND_THE_ENTRIES + SUBMODULES)
def test_nothing_behind_the_entries_is_an_attribute_of_the_gateway(name: str) -> None:
    importlib.import_module("kanon.ai.services_test_connection")

    assert not hasattr(gateway, name)


@pytest.mark.parametrize("name", NAMES_BEHIND_THE_ENTRIES)
def test_nothing_behind_the_entries_can_be_imported_from_the_gateway(name: str) -> None:
    importlib.import_module("kanon.ai.services_test_connection")

    with pytest.raises(ImportError):
        exec(f"from kanon.ai.gateway import {name}", {})  # noqa: S102 -- a fixed import statement, the probe this test exists for


def _outside_the_gateway() -> list[Path]:
    return [path for path in SRC.rglob("*.py") if GATEWAY_PACKAGE not in path.parents]


def _bound_by_import(node: ast.Import | ast.ImportFrom) -> dict[str, str]:
    """The names the import binds, each with the full dotted name it stands for."""
    if isinstance(node, ast.ImportFrom):
        return {
            alias.asname or alias.name: f"{node.module}.{alias.name}"
            for alias in node.names
            if node.level == 0
        }
    # `import a.b` binds `a`; `import a.b as c` binds `c` to `a.b`.
    return {
        alias.asname or alias.name.partition(".")[0]: (
            alias.name if alias.asname else alias.name.partition(".")[0]
        )
        for alias in node.names
    }


def _full_name(node: ast.AST, bound: dict[str, str]) -> str | None:
    """The full dotted name that a name or an attribute chain stands for, when it starts from
    an import."""
    if isinstance(node, ast.Name):
        return bound.get(node.id)
    if isinstance(node, ast.Attribute):
        owner = _full_name(node.value, bound)
        return None if owner is None else f"{owner}.{node.attr}"
    return None


def _bound_names(tree: ast.Module) -> dict[str, str]:
    """Every name the module's imports bind, in any scope, and every name assigned one of
    those (`g = gateway`)."""
    bound: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import | ast.ImportFrom):
            bound |= _bound_by_import(node)
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and (name := _full_name(node.value, bound)) is not None:
            bound |= {target.id: name for target in node.targets if isinstance(target, ast.Name)}
    return bound


def _imports_past_the_entries(node: ast.ImportFrom) -> bool:
    """A name other than an entry, or the gateway by a relative import, whose full name the
    scan does not resolve."""
    names = {alias.name for alias in node.names}
    if node.level:
        return "gateway" in names | set((node.module or "").split("."))
    return node.module == GATEWAY and not names <= ENTRIES


def _reads_past_the_entries(name: str | None) -> bool:
    """Whether the full name is of something on the gateway that is not an entry, or of a
    private or special attribute of an entry, such as `rerank.__globals__`, which holds
    everything the entry's module does."""
    if name is None or not name.startswith(GATEWAY + "."):
        return False
    entry, *attributes = name.removeprefix(GATEWAY + ".").split(".")
    if entry in SUBMODULES:
        # Read from an import by full name, which the import contracts govern.
        return False
    return entry not in ENTRIES or any(attribute.startswith("_") for attribute in attributes)


def _reaches_past_the_entries(node: ast.AST, bound: dict[str, str]) -> bool:
    """A module of the gateway named by a string (for importlib or sys.modules), an import of
    a name other than an entry, or a read of anything else through the gateway, whatever name
    the module gave the gateway or its entry."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return SUBMODULE_NAME.fullmatch(node.value) is not None
    if isinstance(node, ast.ImportFrom):
        return _imports_past_the_entries(node)
    return isinstance(node, ast.Attribute) and _reads_past_the_entries(_full_name(node, bound))


def _lines_past_the_entries(source: str) -> list[int]:
    tree = ast.parse(source)
    bound = _bound_names(tree)
    return [
        node.lineno
        for node in ast.walk(tree)
        if _reaches_past_the_entries(node, bound) and hasattr(node, "lineno")
    ]


def test_no_module_outside_the_gateway_reaches_past_its_entries() -> None:
    found = [
        f"{path.relative_to(SRC)}:{line}"
        for path in _outside_the_gateway()
        for line in _lines_past_the_entries(path.read_text(encoding="utf-8"))
    ]

    assert found == []


@pytest.mark.parametrize(
    "source",
    [
        'importlib.import_module("kanon.ai.gateway.calls")',
        'sys.modules["kanon.ai.gateway.entries"]',
        "from kanon.ai.gateway import _sys",
        *(f"from kanon.ai.gateway import {name}" for name in SUBMODULES),
        "from . import gateway as g",
        "from kanon.ai import gateway\ngateway._sys.modules",
        "from kanon.ai import gateway as g\ng._sys",
        "from kanon import ai\nai.gateway._sys",
        "import kanon.ai.gateway\nkanon.ai.gateway._sys",
        "import kanon.ai.gateway as g\ng._sys",
        "from kanon.ai import gateway\ng = gateway\ng._sys",
        "def f():\n    from kanon.ai import gateway as g\n    g._sys",
        "from kanon.ai import gateway\ngateway.rerank.__globals__",
        "from kanon.ai import gateway as g\ng.rerank.__globals__",
        "from kanon.ai.gateway import rerank as r\nr.__globals__",
        "from kanon.ai import gateway\nr = gateway.rerank\nr.__globals__",
    ],
)
def test_the_scan_sees_each_way_past_the_entries(source: str) -> None:
    assert _lines_past_the_entries(source)


@pytest.mark.parametrize(
    "source",
    [
        "from kanon.ai import gateway as g\ng.rerank(expected, query, documents).scores",
        "from kanon.ai.gateway import Reranking\nReranking.scores",
        "from elsewhere import gateway\ngateway._private",
    ],
)
def test_the_scan_allows_the_entries_and_other_modules_named_gateway(source: str) -> None:
    assert _lines_past_the_entries(source) == []
