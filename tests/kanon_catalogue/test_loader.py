"""The loader reads every file of a bundle and reports every format problem it finds."""

from pathlib import Path

import pytest
import yaml

from kanon_catalogue.errors import BundleInvalid, Problem
from kanon_catalogue.loader import MAX_NESTING, RecordKind, load_bundle
from kanon_catalogue.schema import NUL_REFUSED, Applicability, Relation, SummaryOrigin
from tests.kanon_catalogue.fixture_bundle import MINIMAL, minimal_copy, replace_in

ART1 = "requirements/art1.yaml"
XX_ART1 = "national/xx/provisions/art1.yaml"
XX_ART2 = "national/xx/provisions/art2.yaml"
XX_LAYER = "national/xx/layer.yaml"


def problems_of(root: Path) -> tuple[Problem, ...]:
    with pytest.raises(BundleInvalid) as raised:
        load_bundle(root)
    return raised.value.problems


def test_minimal_fixture_loads() -> None:
    bundle = load_bundle(MINIMAL)

    assert bundle.catalogue.framework == "example"
    assert bundle.catalogue.version == "0.1"
    assert [source.record.key for source in bundle.sources] == [
        "example-act",
        "example-guidance",
        "xx-example-law",
    ]
    assert [requirement.file for requirement in bundle.requirements] == [
        ART1,
        "requirements/art2.yaml",
    ]
    [layer] = bundle.layers
    assert layer.layer.member_state == "XX"
    assert [provisions.file for provisions in layer.provisions] == [XX_ART1, XX_ART2]


def test_enumerations_are_read_as_their_types() -> None:
    bundle = load_bundle(MINIMAL)

    example = bundle.requirements[0].record.evidence_examples[0]
    found, none_found = (located.record.provisions[0] for located in bundle.layers[0].provisions)
    assert example.applicability is Applicability.AS_PUBLISHED
    assert found.relation is Relation.IMPLEMENTS
    assert found.summary is not None
    assert found.summary.origin is SummaryOrigin.HUMAN
    assert none_found.relation is Relation.NONE_FOUND


def test_records_list_every_keyed_record_with_its_place() -> None:
    records = list(load_bundle(MINIMAL).records())

    assert [(record.kind, record.key, record.file, record.pointer) for record in records] == [
        (RecordKind.SOURCE, "example-act", "sources/example-act.yaml", ""),
        (RecordKind.SOURCE, "example-guidance", "sources/example-guidance.yaml", ""),
        (RecordKind.SOURCE, "xx-example-law", "sources/xx-example-law.yaml", ""),
        (RecordKind.REQUIREMENT, "example:art1", ART1, ""),
        (RecordKind.EVIDENCE_EXAMPLE, "example:art1:ev-001", ART1, "/evidence_examples/0"),
        (RecordKind.REQUIREMENT, "example:art2", "requirements/art2.yaml", ""),
        (RecordKind.NATIONAL_PROVISION, "xx:example-law:s5", XX_ART1, "/provisions/0"),
        (RecordKind.NATIONAL_PROVISION, "xx:art2:none-found", XX_ART2, "/provisions/0"),
    ]


def test_record_content_carries_its_links_but_not_nested_records() -> None:
    records = {record.key: record for record in load_bundle(MINIMAL).records()}

    assert "evidence_examples" not in records["example:art1"].content
    assert records["example:art1:ev-001"].content["requirement"] == "example:art1"
    provision = records["xx:example-law:s5"].content
    assert (provision["requirement"], provision["member_state"]) == ("example:art1", "XX")


def test_file_problems_hide_the_cross_file_problems_they_would_cause(tmp_path: Path) -> None:
    root = minimal_copy(tmp_path)
    replace_in(root, ART1, "key: example:art1\n", "key: Example:art1\n")

    [problem] = problems_of(root)
    assert (problem.file, problem.pointer) == (ART1, "/key")


def test_unknown_key_in_a_file_is_reported(tmp_path: Path) -> None:
    root = minimal_copy(tmp_path)
    replace_in(root, ART1, 'title: "Inventory of systems"', 'title: "Inventory"\nlabel: "x"')

    assert problems_of(root) == (Problem(ART1, "/label", "Extra inputs are not permitted"),)


def test_value_outside_an_enumeration_is_reported(tmp_path: Path) -> None:
    root = minimal_copy(tmp_path)
    replace_in(root, ART1, "applicability: as_published", "applicability: always")

    assert problems_of(root) == (
        Problem(
            ART1,
            "/evidence_examples/0/applicability",
            "Input should be 'as_published' or 'indicative'",
        ),
    )


def test_key_with_capital_letters_is_reported(tmp_path: Path) -> None:
    root = minimal_copy(tmp_path)
    replace_in(root, ART1, "key: example:art1:ev-001", "key: example:art1:EV-001")

    assert problems_of(root) == (
        Problem(
            ART1,
            "/evidence_examples/0/key",
            "Value error, a key is lowercase letters and digits, with '.', '_', ':' or '-' "
            "between them, not 'example:art1:EV-001'",
        ),
    )


def test_key_used_twice_in_the_bundle_is_reported(tmp_path: Path) -> None:
    root = minimal_copy(tmp_path)
    replace_in(root, XX_ART1, "key: xx:example-law:s5", "key: example:art1:ev-001")

    assert problems_of(root) == (
        Problem(
            XX_ART1,
            "/provisions/0/key",
            f"key 'example:art1:ev-001' is already used in {ART1}",
        ),
    )


def test_quotation_from_an_unknown_source_is_reported(tmp_path: Path) -> None:
    root = minimal_copy(tmp_path)
    replace_in(root, ART1, "source: example-guidance", "source: example-handbook")

    assert problems_of(root) == (
        Problem(
            ART1,
            "/evidence_examples/0/text/source",
            "no source has the key 'example-handbook'",
        ),
    )


def test_layer_act_that_is_not_a_source_is_reported(tmp_path: Path) -> None:
    root = minimal_copy(tmp_path)
    replace_in(root, XX_LAYER, "acts: [xx-example-law]", "acts: [xx-example-law, xx-other-law]")

    assert problems_of(root) == (
        Problem(XX_LAYER, "/acts/1", "no source has the key 'xx-other-law'"),
    )


def test_source_without_a_snapshot_is_reported(tmp_path: Path) -> None:
    root = minimal_copy(tmp_path)
    (root / "snapshots/example-guidance.txt").unlink()

    assert problems_of(root) == (
        Problem(
            "sources/example-guidance.yaml",
            "/key",
            "the source has no snapshot snapshots/example-guidance.txt",
        ),
    )


def test_snapshot_without_a_source_is_reported(tmp_path: Path) -> None:
    root = minimal_copy(tmp_path)
    (root / "snapshots/stray.txt").write_text("text", encoding="utf-8")

    assert problems_of(root) == (
        Problem("snapshots/stray.txt", "", "no source declares this snapshot"),
    )


def test_snapshot_that_is_not_utf8_is_reported(tmp_path: Path) -> None:
    root = minimal_copy(tmp_path)
    (root / "snapshots/example-guidance.txt").write_bytes("Gu\u00efdance".encode("latin-1"))

    assert problems_of(root) == (
        Problem("snapshots/example-guidance.txt", "", "a snapshot must be UTF-8 text"),
    )


def test_snapshot_holding_a_null_character_is_reported(tmp_path: Path) -> None:
    root = minimal_copy(tmp_path)
    (root / "snapshots/example-guidance.txt").write_bytes(b"A\x00B")

    assert problems_of(root) == (Problem("snapshots/example-guidance.txt", "", NUL_REFUSED),)


@pytest.mark.parametrize(
    ("file", "old", "new", "pointer"),
    [
        ("requirements/art2.yaml", '"Incident reporting"', r'"Incident\0reporting"', "/title"),
        ("requirements/art2.yaml", '"Incident reporting"', "!!binary QQBC", "/title"),
        ("requirements/art1.yaml", '{article: "1"}', r'{article: "1\0"}', "/locator/article"),
        (
            "sources/example-act.yaml",
            '"https://example.org/example-act"',
            r'"https://example.org/\0"',
            "/url",
        ),
    ],
    ids=["escape", "base64", "mapping", "url"],
)
def test_yaml_text_holding_a_null_character_is_reported(
    tmp_path: Path, file: str, old: str, new: str, pointer: str
) -> None:
    root = minimal_copy(tmp_path)
    replace_in(root, file, old, new)

    assert problems_of(root) == (Problem(file, pointer, f"Value error, {NUL_REFUSED}"),)


def test_none_found_with_text_is_reported(tmp_path: Path) -> None:
    root = minimal_copy(tmp_path)
    replace_in(
        root,
        XX_ART2,
        "    relation: none_found\n",
        "    relation: none_found\n"
        "    text: {language: en, verbatim: Section 5, source: xx-example-law,"
        " source_locator: s5}\n",
    )

    assert problems_of(root) == (
        Problem(XX_ART2, "/provisions/0", "Value error, relation none_found requires empty text"),
    )


def test_none_found_without_a_note_is_reported(tmp_path: Path) -> None:
    root = minimal_copy(tmp_path)
    replace_in(
        root,
        XX_ART2,
        '    note: "Searched the whole text of the Example National Law;'
        ' no provision on incident reporting."\n',
        "",
    )

    assert problems_of(root) == (
        Problem(
            XX_ART2,
            "/provisions/0",
            "Value error, relation none_found requires a note saying where the search was made",
        ),
    )


def test_provision_that_implements_without_text_is_reported(tmp_path: Path) -> None:
    root = minimal_copy(tmp_path)
    replace_in(root, XX_ART2, "relation: none_found", "relation: implements")

    assert problems_of(root) == (
        Problem(
            XX_ART2,
            "/provisions/0",
            "Value error, relation implements requires the provision's locator and text",
        ),
    )


def test_provisions_file_without_provisions_is_reported(tmp_path: Path) -> None:
    root = minimal_copy(tmp_path)
    (root / XX_ART2).write_text("requirement: example:art2\nmember_state: XX\nprovisions: []\n")

    assert problems_of(root) == (
        Problem(XX_ART2, "/provisions", "Value error, at least one item is required"),
    )


def test_provisions_for_an_unknown_requirement_are_reported(tmp_path: Path) -> None:
    root = minimal_copy(tmp_path)
    replace_in(root, XX_ART2, "requirement: example:art2", "requirement: example:art9")

    assert problems_of(root) == (
        Problem(XX_ART2, "/requirement", "no requirement has the key 'example:art9'"),
    )


def test_two_provisions_files_for_one_requirement_are_reported(tmp_path: Path) -> None:
    root = minimal_copy(tmp_path)
    replace_in(root, XX_ART2, "requirement: example:art2", "requirement: example:art1")

    assert problems_of(root) == (
        Problem(
            XX_ART2,
            "/requirement",
            f"the provisions of this requirement are already in {XX_ART1}",
        ),
    )


def test_provisions_of_another_member_state_are_reported(tmp_path: Path) -> None:
    root = minimal_copy(tmp_path)
    replace_in(root, XX_ART2, "member_state: XX", "member_state: YY")

    assert problems_of(root) == (Problem(XX_ART2, "/member_state", "the layer is for XX, not YY"),)


def test_layer_in_the_directory_of_another_member_state_is_reported(tmp_path: Path) -> None:
    root = minimal_copy(tmp_path)
    (root / "national/xx").rename(root / "national/yy")

    assert problems_of(root) == (
        Problem(
            "national/yy/layer.yaml",
            "/member_state",
            "the layer of XX belongs in national/xx/",
        ),
    )


def test_provisions_without_a_layer_file_are_reported(tmp_path: Path) -> None:
    root = minimal_copy(tmp_path)
    (root / XX_LAYER).unlink()

    assert problems_of(root) == (Problem(XX_LAYER, "", "provisions without a layer.yaml"),)


def test_missing_catalogue_file_is_reported(tmp_path: Path) -> None:
    root = minimal_copy(tmp_path)
    (root / "catalogue.yaml").unlink()

    assert problems_of(root) == (Problem("catalogue.yaml", "", "the bundle has no catalogue.yaml"),)


def test_file_outside_the_format_is_reported(tmp_path: Path) -> None:
    root = minimal_copy(tmp_path)
    (root / "README.md").write_text("notes", encoding="utf-8")

    assert problems_of(root) == (Problem("README.md", "", "not a file of the catalogue format"),)


def test_yaml_that_does_not_parse_is_reported(tmp_path: Path) -> None:
    root = minimal_copy(tmp_path)
    replace_in(root, ART1, 'title: "Inventory of systems"', 'title: "Inventory of systems')

    [problem] = problems_of(root)
    assert (problem.file, problem.pointer) == (ART1, "")
    assert problem.message.startswith("not valid YAML: ")


def test_yaml_aliases_are_refused(tmp_path: Path) -> None:
    root = minimal_copy(tmp_path)
    replace_in(root, "catalogue.yaml", 'version: "0.1"', 'version: &v "0.1"\nbase: *v')

    assert problems_of(root) == (
        Problem("catalogue.yaml", "", "not valid YAML: anchors and aliases are not allowed"),
    )


def test_deeply_nested_yaml_is_refused_before_it_is_parsed(tmp_path: Path) -> None:
    # 200 000 levels took minutes to scan and then raised RecursionError before the bound.
    root = minimal_copy(tmp_path)
    depth = 200_000
    (root / ART1).write_text("key: " + "[" * depth + "]" * depth, encoding="utf-8")

    assert problems_of(root) == (
        Problem(ART1, "", f"not valid YAML: collections may be nested at most {MAX_NESTING} deep"),
    )


def test_nesting_up_to_the_bound_is_read(tmp_path: Path) -> None:
    # The bound counts the file's own mapping: one less level of brackets fills it exactly.
    root = minimal_copy(tmp_path)
    nested = "[" * (MAX_NESTING - 1) + "]" * (MAX_NESTING - 1)
    replace_in(root, ART1, 'title: "Inventory of systems"', f"title: {nested}")

    [problem] = problems_of(root)
    assert (problem.file, problem.pointer) == (ART1, "/title")


def test_a_recursion_error_from_the_yaml_parser_is_reported(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def overflow(_content: bytes) -> object:
        raise RecursionError

    monkeypatch.setattr(yaml, "safe_load", overflow)

    problems = problems_of(minimal_copy(tmp_path))
    assert Problem(ART1, "", "the YAML is nested too deeply") in problems


def test_catalogue_file_takes_an_optional_applicability_note(tmp_path: Path) -> None:
    root = minimal_copy(tmp_path)
    note = "Examples marked as_published apply to the entities of the Regulation."
    replace_in(
        root,
        "catalogue.yaml",
        'base_act: "EXAMPLE-ACT-1"',
        f'base_act: "EXAMPLE-ACT-1"\napplicability_note: "{note}"',
    )

    assert load_bundle(root).catalogue.applicability_note == note
    assert load_bundle(MINIMAL).catalogue.applicability_note is None


def test_every_file_problem_is_reported_not_only_the_first(tmp_path: Path) -> None:
    root = minimal_copy(tmp_path)
    replace_in(root, ART1, "applicability: as_published", "applicability: always")
    (root / "README.md").write_text("notes", encoding="utf-8")
    replace_in(root, XX_ART2, "member_state: XX", "member_state: xx")

    assert [(problem.file, problem.pointer) for problem in problems_of(root)] == [
        ("README.md", ""),
        (XX_ART2, "/member_state"),
        (ART1, "/evidence_examples/0/applicability"),
    ]


def test_every_cross_file_problem_is_reported_not_only_the_first(tmp_path: Path) -> None:
    root = minimal_copy(tmp_path)
    replace_in(root, ART1, "source: example-guidance", "source: example-handbook")
    (root / "snapshots/stray.txt").write_text("text", encoding="utf-8")
    replace_in(root, XX_ART2, "member_state: XX", "member_state: YY")

    assert [(problem.file, problem.pointer) for problem in problems_of(root)] == [
        (XX_ART2, "/member_state"),
        (ART1, "/evidence_examples/0/text/source"),
        ("snapshots/stray.txt", ""),
    ]


def test_link_inside_a_bundle_directory_is_refused(tmp_path: Path) -> None:
    root = minimal_copy(tmp_path)
    (root / "requirements/link.yaml").symlink_to(root / ART1)

    assert problems_of(root) == (
        Problem("requirements/link.yaml", "", "links are not allowed in a bundle"),
    )


def test_path_that_is_not_a_directory_is_refused(tmp_path: Path) -> None:
    missing = tmp_path / "nothing"

    assert problems_of(missing) == (Problem(str(missing), "", "not a directory"),)
