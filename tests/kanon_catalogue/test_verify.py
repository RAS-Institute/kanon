"""Every quotation must occur in its source's snapshot, and every snapshot must match its hash."""

import hashlib
from pathlib import Path

from kanon_catalogue.errors import QuoteProblem
from kanon_catalogue.loader import load_bundle
from kanon_catalogue.verify import verify_quotes
from tests.kanon_catalogue.fixture_bundle import MINIMAL, minimal_copy, replace_in

ART1 = "requirements/art1.yaml"


def test_minimal_fixture_has_no_quote_problem() -> None:
    assert verify_quotes(load_bundle(MINIMAL)) == []


def test_paraphrased_verbatim_is_reported_with_file_and_key(tmp_path: Path) -> None:
    root = minimal_copy(tmp_path)
    replace_in(root, ART1, "keep an up-to-date inventory", "maintain a current inventory")

    assert verify_quotes(load_bundle(root)) == [
        QuoteProblem(
            ART1,
            "example:art1",
            "/text/verbatim",
            "the verbatim text does not occur in the snapshot of source 'example-act'",
        )
    ]


def test_paraphrased_evidence_example_is_reported_with_its_own_key(tmp_path: Path) -> None:
    root = minimal_copy(tmp_path)
    replace_in(root, ART1, "an owner named for each system", "a named owner for each system")

    assert verify_quotes(load_bundle(root)) == [
        QuoteProblem(
            ART1,
            "example:art1:ev-001",
            "/evidence_examples/0/text/verbatim",
            "the verbatim text does not occur in the snapshot of source 'example-guidance'",
        )
    ]


def test_quotation_from_the_wrong_source_is_reported(tmp_path: Path) -> None:
    root = minimal_copy(tmp_path)
    provisions = "national/xx/provisions/art1.yaml"
    replace_in(root, provisions, "source: xx-example-law", "source: example-act")

    assert verify_quotes(load_bundle(root)) == [
        QuoteProblem(
            provisions,
            "xx:example-law:s5",
            "/provisions/0/text/verbatim",
            "the verbatim text does not occur in the snapshot of source 'example-act'",
        )
    ]


def test_snapshot_that_does_not_match_its_hash_is_reported(tmp_path: Path) -> None:
    root = minimal_copy(tmp_path)
    snapshot = root / "snapshots/example-guidance.txt"
    snapshot.write_bytes(snapshot.read_bytes() + b"\nA line added after the fetch.\n")
    actual = hashlib.sha256(snapshot.read_bytes()).hexdigest()
    declared = "063ee1ca9be339ab083f54897badfe617ca23bcaaa889d1ef7a5bd59073b46e1"

    assert verify_quotes(load_bundle(root)) == [
        QuoteProblem(
            "sources/example-guidance.yaml",
            "example-guidance",
            "/snapshot_sha256",
            f"snapshots/example-guidance.txt has SHA-256 {actual}, not the declared {declared}",
        )
    ]


def test_quotation_matches_across_line_breaks_and_soft_hyphens(tmp_path: Path) -> None:
    root = minimal_copy(tmp_path)
    replace_in(
        root,
        "requirements/art2.yaml",
        '"report a significant incident to the competent authority without undue delay"',
        '"report a significant\\n  incident to the competent authority with\\u00adout undue delay"',
    )

    assert verify_quotes(load_bundle(root)) == []
