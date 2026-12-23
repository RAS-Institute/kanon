"""The Markdown parser: headings set the path, every other block carries it."""

from pathlib import Path
from typing import Final

import pytest

from kanon.documents.errors import EmptyDocumentError, UnreadableDocumentError
from kanon.documents.parsing.blocks import BlockKind, ParsedBlock
from kanon.documents.parsing.markdown import MarkdownParser
from tests.documents.golden import blocks_digest, golden_mismatch

FIXTURE = Path(__file__).with_name("policy.md")

POLICY = ("Backup policy",)
SCOPE = (*POLICY, "Scope")
RESTORE = (*SCOPE, "Restore testing")
QUARTERLY = (*RESTORE, "Quarterly tests")
RETENTION = (*POLICY, "Retention")


def test_markdown_fixture_gives_exactly_the_expected_blocks() -> None:
    assert MarkdownParser().parse(FIXTURE.read_bytes()) == [
        ParsedBlock("Backup policy", None, POLICY, BlockKind.HEADING),
        ParsedBlock(
            "This policy applies to every system the operations team runs.",
            None,
            POLICY,
            BlockKind.PARAGRAPH,
        ),
        ParsedBlock("Scope", None, SCOPE, BlockKind.HEADING),
        ParsedBlock("Systems in the data centre.", None, SCOPE, BlockKind.PARAGRAPH),
        ParsedBlock("Restore testing", None, RESTORE, BlockKind.HEADING),
        ParsedBlock("Quarterly tests", None, QUARTERLY, BlockKind.HEADING),
        ParsedBlock(
            "Restores are tested every quarter on a copy of production.",
            None,
            QUARTERLY,
            BlockKind.PARAGRAPH,
        ),
        ParsedBlock("Pick one system at random.", None, QUARTERLY, BlockKind.LIST_ITEM),
        ParsedBlock("Restore it to the test network.", None, QUARTERLY, BlockKind.LIST_ITEM),
        ParsedBlock("Compare checksums.", None, QUARTERLY, BlockKind.LIST_ITEM),
        ParsedBlock("Step | Owner", None, QUARTERLY, BlockKind.TABLE_ROW),
        ParsedBlock("Restore | Operations", None, QUARTERLY, BlockKind.TABLE_ROW),
        ParsedBlock("Verify | Security", None, QUARTERLY, BlockKind.TABLE_ROW),
        ParsedBlock("restore --verify nightly", None, QUARTERLY, BlockKind.PARAGRAPH),
        ParsedBlock("Retention", None, RETENTION, BlockKind.HEADING),
        ParsedBlock("Copies are kept for 30 days.", None, RETENTION, BlockKind.PARAGRAPH),
    ]


def test_text_before_any_heading_has_an_empty_heading_path(tmp_path: Path) -> None:
    path = tmp_path / "notes.md"
    path.write_text("Backups run nightly.\n\n    indented code\n", encoding="utf-8")

    assert MarkdownParser().parse(path.read_bytes()) == [
        ParsedBlock("Backups run nightly.", None, (), BlockKind.PARAGRAPH),
        ParsedBlock("indented code", None, (), BlockKind.PARAGRAPH),
    ]


def test_markdown_with_only_raw_html_is_refused_as_empty(tmp_path: Path) -> None:
    path = tmp_path / "empty.md"
    path.write_text("<div>Only markup</div>\n\n\n", encoding="utf-8")

    with pytest.raises(EmptyDocumentError, match="No text was found"):
        MarkdownParser().parse(path.read_bytes())


def test_markdown_that_is_not_utf8_is_unreadable(tmp_path: Path) -> None:
    path = tmp_path / "latin1.md"
    path.write_bytes("Sicherheitsrichtlinie für Backups".encode("latin-1"))

    with pytest.raises(UnreadableDocumentError, match="Markdown"):
        MarkdownParser().parse(path.read_bytes())


# The digest of MarkdownParser's blocks for `policy.md`,
# under each PARSER_VERSION it has had.
GOLDEN_BLOCKS: Final = {"1": "90805c280a066a955e05bd0c1ca494cae0c8a1220a5645672b5501e900b9431b"}


def test_the_fixture_gives_the_blocks_recorded_for_the_parser_version() -> None:
    blocks = MarkdownParser().parse(FIXTURE.read_bytes())

    mismatch = golden_mismatch(
        blocks_digest(blocks),
        GOLDEN_BLOCKS,
        MarkdownParser.version,
        "PARSER_VERSION in kanon/documents/parsing/markdown.py",
    )
    assert mismatch is None, mismatch
