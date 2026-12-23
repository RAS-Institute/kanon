"""The golden check itself: it passes only on the digest recorded for the current version, and
otherwise says what to do."""

from tests.documents.golden import golden_mismatch

RECORDED = {"1": "a" * 64}


def test_the_digest_recorded_for_the_version_passes() -> None:
    assert golden_mismatch("a" * 64, RECORDED, "1", "PARSER_VERSION") is None


def test_changed_output_under_an_unchanged_version_asks_for_a_bump() -> None:
    mismatch = golden_mismatch("b" * 64, RECORDED, "1", "PARSER_VERSION")

    assert mismatch is not None
    assert "PARSER_VERSION is still '1'. Bump it" in mismatch
    assert "b" * 64 in mismatch


def test_a_new_version_without_a_recorded_digest_asks_for_one() -> None:
    mismatch = golden_mismatch("b" * 64, RECORDED, "2", "PARSER_VERSION")

    assert (
        mismatch
        == f"No golden digest is recorded for PARSER_VERSION '2'. Record {'b' * 64!r} under it."
    )
