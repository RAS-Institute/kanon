"""docs/THREAT_MODEL.md names tests that exist, and one for each hard constraint; and the test of
the constraint that had none (6: the catalogue is data)."""

import ast
import re

from tests.node_ids import REPOSITORY_ROOT, named_tests, names_a_test

THREAT_MODEL = REPOSITORY_ROOT / "docs" / "THREAT_MODEL.md"
CONSTRAINT_ROW = re.compile(r"^\| (\d+) \|.*$", re.MULTILINE)
# What only the gate and review can enforce: repository hygiene, and asking before a dependency.
CONSTRAINTS_WITHOUT_A_TEST = {11, 12}

MEMBER_STATE = re.compile(
    "AT|BE|BG|HR|CY|CZ|DK|EE|EL|GR|FI|FR|DE|HU|IE|IT|LV|LT|LU|MT|NL|PL|PT|RO|SK|SI|ES|SE"
)
REQUIREMENT = re.compile(r"\bnis2\b|\bart(?:icle|\.)?[ _-]?\d", re.IGNORECASE)


def named_in_code(source: str) -> list[str]:
    """The strings of a module, docstrings aside, that name a requirement or a Member State."""
    tree = ast.parse(source)
    docstrings = {
        id(node.value)
        for node in ast.walk(tree)
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant)
    }
    return [
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and id(node) not in docstrings
        and (MEMBER_STATE.fullmatch(node.value) or REQUIREMENT.search(node.value))
    ]


def test_every_test_the_threat_model_names_exists() -> None:
    named = named_tests(THREAT_MODEL.read_text(encoding="utf-8"))

    assert named
    assert [name for name in named if not names_a_test(name)] == []


def test_the_threat_model_names_a_test_for_each_hard_constraint() -> None:
    rows = {
        int(row[1]): named_tests(row[0])
        for row in CONSTRAINT_ROW.finditer(THREAT_MODEL.read_text(encoding="utf-8"))
    }

    assert sorted(rows) == list(range(1, 13))
    assert {number for number, tests in rows.items() if not tests} == CONSTRAINTS_WITHOUT_A_TEST


def test_no_code_names_a_requirement_or_a_member_state() -> None:
    modules = list((REPOSITORY_ROOT / "src").rglob("*.py"))

    found = {
        str(path.relative_to(REPOSITORY_ROOT)): named
        for path in modules
        if (named := named_in_code(path.read_text(encoding="utf-8")))
    }

    assert modules
    assert found == {}


def test_the_search_finds_a_branch_on_either() -> None:
    assert named_in_code('if layer.member_state == "BG": pass') == ["BG"]
    assert named_in_code('if key.startswith("nis2:art21"): pass') == ["nis2:art21"]
