"""Content and bundle hashes change with content and with nothing else."""

import hashlib
from pathlib import Path

import pytest
from pydantic import JsonValue

from kanon_catalogue.hashing import (
    bundle_hash,
    canonical_json,
    content_hash,
    exact_hash,
    layer_hashes,
)
from kanon_catalogue.loader import Bundle, load_bundle
from tests.kanon_catalogue.fixture_bundle import MINIMAL, add_layer_yy, minimal_copy, replace_in

ART1 = "requirements/art1.yaml"
PINNED_BUNDLE_HASH = "5c484e47bfd9ef6f81498c00abd943a234c4b6da113a3be748933d22cefa9b3c"
PINNED_XX_LAYER_HASH = "b0239d74ae0d29dedc093208612f0ab6a61b52dfb5465ed3d721942c0999d110"

# requirements/art1.yaml of the minimal fixture, with the keys in another order, the long
# quotation folded differently, flow and block styles swapped, and comments added.
ART1_REWRITTEN = """\
evidence_examples:
- applicability: as_published
  guidance_section: Asset inventory
  key: "example:art1:ev-001"
  text: {source_locator: Section 1, source: example-guidance, language: en,
         verbatim: a register of systems   with an owner named for each system}
title: Inventory of systems   # a comment
text:
  source_locator: Article 1
  verbatim: "Each entity shall keep an up-to-date inventory of the network
    and information systems it operates"
  source: example-act
  language: en
locator:
  article: "1"
key: example:art1
"""


# The same file with the one whitespace run of the rewrite above undone: every string value is
# as the minimal fixture has it, and only the YAML around them differs.
ART1_RESTYLED = ART1_REWRITTEN.replace("systems   with", "systems with")


def hashes(bundle: Bundle) -> dict[str, str]:
    return {record.key: content_hash(record) for record in bundle.records()}


def test_canonical_json_sorts_keys_normalises_strings_and_drops_whitespace() -> None:
    value: JsonValue = {"b": ["x \n y", 1], "a\u0308": {"d": None, "c": "soft\u00adhyphen"}}

    assert canonical_json(value) == '{"b":["x y",1],"\u00e4":{"c":"softhyphen","d":null}}'.encode()


def test_content_hash_is_sha256_of_canonical_json() -> None:
    record = next(load_bundle(MINIMAL).records())

    assert content_hash(record) == hashlib.sha256(canonical_json(record.content)).hexdigest()


def test_content_hashes_are_stable_across_key_order_and_whitespace(tmp_path: Path) -> None:
    root = minimal_copy(tmp_path)
    (root / ART1).write_text(ART1_REWRITTEN, encoding="utf-8")

    assert hashes(load_bundle(root)) == hashes(load_bundle(MINIMAL))


def test_bundle_hash_is_stable_across_key_order_style_and_comments(tmp_path: Path) -> None:
    root = minimal_copy(tmp_path)
    (root / ART1).write_text(ART1_RESTYLED, encoding="utf-8")

    assert bundle_hash(load_bundle(root)) == bundle_hash(load_bundle(MINIMAL))


def test_reflowed_text_changes_the_bundle_hash_but_no_content_hash(tmp_path: Path) -> None:
    # The server stores the text as written, so the hash that names the stored rows covers it.
    root = minimal_copy(tmp_path)
    replace_in(root, ART1, 'title: "Inventory of systems"', 'title: "Inventory   of systems"')

    changed, original = load_bundle(root), load_bundle(MINIMAL)
    assert hashes(changed) == hashes(original)
    assert bundle_hash(changed) != bundle_hash(original)
    assert layer_hashes(changed)["XX"] != layer_hashes(original)["XX"]


def test_reordered_requirements_change_the_bundle_hash_but_no_content_hash(
    tmp_path: Path,
) -> None:
    # Requirements stand in path order: renaming art1.yaml puts it after art2.
    root = minimal_copy(tmp_path)
    (root / ART1).rename(root / "requirements/zz-art1.yaml")

    changed, original = load_bundle(root), load_bundle(MINIMAL)
    assert hashes(changed) == hashes(original)
    assert bundle_hash(changed) != bundle_hash(original)


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ('title: "Example framework (invented for tests)"', 'title: "Example framework"'),
        ('base_act: "EXAMPLE-ACT-1"', 'base_act: "EXAMPLE-ACT-2"'),
        ('base_act: "EXAMPLE-ACT-1"', 'base_act: "EXAMPLE-ACT-1"\napplicability_note: "All."'),
    ],
)
def test_every_field_of_the_catalogue_file_changes_the_bundle_hash(
    tmp_path: Path, old: str, new: str
) -> None:
    root = minimal_copy(tmp_path)
    replace_in(root, "catalogue.yaml", old, new)

    assert bundle_hash(load_bundle(root)) != bundle_hash(load_bundle(MINIMAL))


def test_changed_text_changes_the_record_and_bundle_hash(tmp_path: Path) -> None:
    root = minimal_copy(tmp_path)
    replace_in(root, ART1, 'title: "Inventory of systems"', 'title: "Inventory of all systems"')

    changed, original = load_bundle(root), load_bundle(MINIMAL)
    assert hashes(changed)["example:art1"] != hashes(original)["example:art1"]
    assert bundle_hash(changed) != bundle_hash(original)


def test_changed_evidence_example_leaves_its_requirement_hash_alone(tmp_path: Path) -> None:
    root = minimal_copy(tmp_path)
    replace_in(root, ART1, 'guidance_section: "Asset inventory"', 'guidance_section: "Assets"')

    changed, original = hashes(load_bundle(root)), hashes(load_bundle(MINIMAL))
    assert changed["example:art1"] == original["example:art1"]
    assert changed["example:art1:ev-001"] != original["example:art1:ev-001"]


def test_provision_moved_to_another_requirement_changes_its_hash(tmp_path: Path) -> None:
    root = minimal_copy(tmp_path)
    first, second = "national/xx/provisions/art1.yaml", "national/xx/provisions/art2.yaml"
    replace_in(root, first, "requirement: example:art1", "requirement: example:art2")
    replace_in(root, second, "requirement: example:art2", "requirement: example:art1")

    changed, original = hashes(load_bundle(root)), hashes(load_bundle(MINIMAL))
    assert changed["xx:example-law:s5"] != original["xx:example-law:s5"]


def test_bundle_hash_is_sha256_of_the_sorted_lines_of_the_catalogue_records() -> None:
    bundle = load_bundle(MINIMAL)
    # Not the national records, nor xx-example-law, the source only the XX layer draws on.
    positions = {
        "example-act": "",
        "example-guidance": "",
        "example:art1": "0",
        "example:art1:ev-001": "0",
        "example:art2": "1",
    }
    contents = {record.key: record.content for record in bundle.records()}
    catalogue_file = bundle.catalogue.model_dump(mode="json", exclude_none=True)
    lines = sorted(
        [
            f"@catalogue-file:{exact_hash(catalogue_file)}",
            *(f"{key}:{hashes(bundle)[key]}" for key in positions),
            *(f"@stored:{key}:{at}:{exact_hash(contents[key])}" for key, at in positions.items()),
        ]
    )

    assert bundle_hash(bundle) == hashlib.sha256("\n".join(lines).encode()).hexdigest()


def test_exact_hash_keeps_whitespace_that_the_content_hash_normalises() -> None:
    assert exact_hash({"a": "x  y"}) != exact_hash({"a": "x y"})
    assert exact_hash({"a": "x", "b": "y"}) == exact_hash({"b": "y", "a": "x"})


def test_bundle_hash_of_the_minimal_fixture_is_pinned() -> None:
    # A change to this value means every published bundle hash changes: a format change. It
    # changed once, on 2026-12-19, when the hash came to cover positions, exact text and the
    # catalogue file, before any version was published outside tests.
    assert bundle_hash(load_bundle(MINIMAL)) == PINNED_BUNDLE_HASH


def test_layer_hash_of_the_minimal_fixture_is_pinned() -> None:
    assert layer_hashes(load_bundle(MINIMAL)) == {"XX": PINNED_XX_LAYER_HASH}


def test_new_layer_with_its_own_source_leaves_catalogue_and_other_layer_alone(
    tmp_path: Path,
) -> None:
    root = minimal_copy(tmp_path)
    add_layer_yy(root)

    bundle, original = load_bundle(root), load_bundle(MINIMAL)
    assert bundle_hash(bundle) == bundle_hash(original)
    assert layer_hashes(bundle)["XX"] == layer_hashes(original)["XX"]
    assert layer_hashes(bundle)["YY"] != layer_hashes(original)["XX"]


def test_changed_provision_changes_only_its_layer_hash(tmp_path: Path) -> None:
    before = minimal_copy(tmp_path / "before")
    add_layer_yy(before)
    after = minimal_copy(tmp_path / "after")
    add_layer_yy(after)
    replace_in(
        after, "national/yy/provisions/art1.yaml", "relation: implements", "relation: goes_beyond"
    )

    changed, original = load_bundle(after), load_bundle(before)
    assert bundle_hash(changed) == bundle_hash(original)
    assert layer_hashes(changed)["XX"] == layer_hashes(original)["XX"]
    assert layer_hashes(changed)["YY"] != layer_hashes(original)["YY"]


def test_changed_layer_file_changes_its_layer_hash(tmp_path: Path) -> None:
    root = minimal_copy(tmp_path)
    replace_in(root, "national/xx/layer.yaml", 'version: "0.1"', 'version: "0.2"')

    changed, original = load_bundle(root), load_bundle(MINIMAL)
    assert bundle_hash(changed) == bundle_hash(original)
    assert layer_hashes(changed)["XX"] != layer_hashes(original)["XX"]


def test_changed_requirement_changes_the_catalogue_hash_and_the_layers_bound_to_it(
    tmp_path: Path,
) -> None:
    root = minimal_copy(tmp_path)
    replace_in(root, ART1, 'title: "Inventory of systems"', 'title: "Inventory of all systems"')

    changed, original = load_bundle(root), load_bundle(MINIMAL)
    assert bundle_hash(changed) != bundle_hash(original)
    assert layer_hashes(changed)["XX"] != layer_hashes(original)["XX"]
