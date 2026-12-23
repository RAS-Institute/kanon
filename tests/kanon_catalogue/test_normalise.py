"""The one normalisation of section 3: NFC, soft hyphens removed, whitespace runs collapsed."""

from kanon_catalogue.normalise import normalise


def test_decomposed_characters_are_composed() -> None:
    assert normalise("Bu\u0308ro") == "B\u00fcro"


def test_soft_hyphens_are_removed() -> None:
    assert normalise("imple\u00admentation") == "implementation"


def test_whitespace_runs_become_one_space_and_ends_are_trimmed() -> None:
    assert normalise("  shall\n\tkeep \u00a0 an inventory \n") == "shall keep an inventory"
