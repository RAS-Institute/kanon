"""`ParsedBlock`: the immutable shape parsers produce and the chunker consumes."""

import dataclasses

import pytest

from kanon.documents.parsing.blocks import BlockKind, ParsedBlock


def test_a_parsed_block_cannot_be_changed_after_it_is_made() -> None:
    block = ParsedBlock("Restore testing", None, ("Backup policy",), BlockKind.HEADING)

    with pytest.raises(dataclasses.FrozenInstanceError):
        block.text = "changed"  # type: ignore[misc]  # the assignment under test is refused


def test_equal_blocks_compare_equal_and_hash_alike() -> None:
    first = ParsedBlock("Backups run nightly.", 3, (), BlockKind.PARAGRAPH)
    second = ParsedBlock("Backups run nightly.", 3, (), BlockKind.PARAGRAPH)

    assert first == second
    assert len({first, second}) == 1


def test_block_kinds_are_the_four_the_chunker_knows() -> None:
    assert [kind.value for kind in BlockKind] == ["heading", "paragraph", "list_item", "table_row"]
