"""docs/ACCEPTANCE.md has a row for each capability, with tests that exist and a check by hand."""

import re

from tests.node_ids import REPOSITORY_ROOT, named_tests, names_a_test

ACCEPTANCE = REPOSITORY_ROOT / "docs" / "ACCEPTANCE.md"


def test_every_test_the_acceptance_document_names_exists() -> None:
    named = named_tests(ACCEPTANCE.read_text(encoding="utf-8"))

    assert named
    assert [name for name in named if not names_a_test(name)] == []


def test_each_capability_has_a_test_and_a_check_to_tick() -> None:
    rows = re.findall(r"^\| (K\d) \|(.*)\|$", ACCEPTANCE.read_text(encoding="utf-8"), re.MULTILINE)

    assert [number for number, _ in rows] == [f"K{number}" for number in range(1, 9)]
    for _, row in rows:
        _, tests, check, tick = row.split("|")
        assert named_tests(tests)
        assert check.strip()
        assert tick.strip() in {"[ ]", "[x]"}
