"""`kanon catalogue validate` and `kanon catalogue hash`: local checks, no server."""

from pathlib import Path

import pytest

from kanon.cli.main import main
from kanon_catalogue.hashing import bundle_hash
from kanon_catalogue.loader import load_bundle
from tests.kanon_catalogue.fixture_bundle import (
    MINIMAL,
    bundles_holding_a_null_character,
    minimal_copy,
    replace_in,
)

REPOSITORY = MINIMAL.parents[3]


def test_validate_of_the_minimal_bundle_exits_0(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    # The command exactly as a person types it, run from the repository's root.
    monkeypatch.chdir(REPOSITORY)

    assert main(["catalogue", "validate", "tests/kanon_catalogue/fixtures/minimal"]) == 0

    assert "no problems found" in capsys.readouterr().out


def test_validate_prints_every_format_problem_and_exits_1(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = minimal_copy(tmp_path)
    replace_in(root, "requirements/art1.yaml", 'title: "Inventory', 'heading: "Inventory')
    replace_in(root, "requirements/art2.yaml", "language: en", "language: english")

    assert main(["catalogue", "validate", str(root)]) == 1

    lines = capsys.readouterr().out.splitlines()
    assert [line.split(": ")[:2] for line in lines] == [
        ["requirements/art1.yaml", "/heading"],
        ["requirements/art1.yaml", "/title"],
        ["requirements/art2.yaml", "/text/language"],
    ]


def test_validate_prints_a_paraphrased_quotation_with_its_record_and_exits_1(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = minimal_copy(tmp_path)
    replace_in(
        root,
        "requirements/art1.yaml",
        "a register of systems with an owner named for each system",
        "a list of systems, each with an owner",
    )

    assert main(["catalogue", "validate", str(root)]) == 1

    [line] = capsys.readouterr().out.splitlines()
    assert line.startswith("requirements/art1.yaml: /evidence_examples/0/text/verbatim: ")
    assert line.endswith("(record example:art1:ev-001)")


def test_validate_prints_a_null_character_in_a_snapshot_and_in_a_field_and_exits_1(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    in_field, in_snapshot = bundles_holding_a_null_character(tmp_path)

    assert main(["catalogue", "validate", str(in_field)]) == 1
    assert main(["catalogue", "validate", str(in_snapshot)]) == 1

    field, snapshot = capsys.readouterr().out.splitlines()
    assert field.startswith("requirements/art2.yaml: /title: ")
    assert snapshot.startswith("snapshots/example-guidance.txt: ")
    assert "null character" in field and "null character" in snapshot


def test_validate_of_a_missing_directory_exits_1(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["catalogue", "validate", str(tmp_path / "absent")]) == 1

    assert "not a directory" in capsys.readouterr().out


def test_hash_prints_the_bundle_hash(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["catalogue", "hash", str(MINIMAL)]) == 0

    assert capsys.readouterr().out == f"{bundle_hash(load_bundle(MINIMAL))}\n"


def test_hash_of_a_bundle_with_format_problems_exits_1(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = minimal_copy(tmp_path)
    replace_in(root, "requirements/art2.yaml", "language: en", "language: english")

    assert main(["catalogue", "hash", str(root)]) == 1

    assert capsys.readouterr().out.startswith("requirements/art2.yaml: /text/language: ")


def test_a_missing_command_is_a_usage_error() -> None:
    with pytest.raises(SystemExit) as exited:
        main(["catalogue"])

    assert exited.value.code == 2
