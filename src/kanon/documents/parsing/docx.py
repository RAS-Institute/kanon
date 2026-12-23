"""DOCX parser (python-docx): paragraphs and tables in body order, with heading paths taken
from Word's `Heading N` styles. DOCX has no fixed pages, so `page` is None."""

import io
import re
import zipfile
from collections.abc import Iterator
from typing import Final

import docx
from docx.document import Document
from docx.opc.exceptions import OpcError
from docx.table import Table
from docx.text.paragraph import Paragraph

from kanon.documents.errors import UnreadableDocumentError
from kanon.documents.parsing.blocks import BlockKind, ParsedBlock
from kanon.documents.parsing.headings import HeadingTrail
from kanon.documents.parsing.limits import (
    DEFAULT_LIMITS,
    ParseLimits,
    bounded_blocks,
    check_docx_expanded_size,
)

# The version of this parser's output. A document's passages are derived
# from the parser's blocks as well as the chunker's cuts, so each passage records the version of
# both, and a document read again under a new version gets a new generation of passages. Bump it
# on any change to the blocks for the same file, including one that comes from upgrading the
# library this parser uses; the golden test in `tests/documents/parsing/test_docx.py` fails
# until it is bumped.
PARSER_VERSION: Final = "1"

# Word stores built-in style names in lower case ("heading 2"); python-docx shows them
# capitalised. Both are accepted.
_HEADING_STYLE: Final = re.compile(r"heading ([1-9])", re.IGNORECASE)
_CELL_SEPARATOR: Final = " | "

# What python-docx raises for a zip that is not a well-formed Word package: a missing part
# (KeyError), a broken package (OpcError, BadZipFile), a main part that is not a Word document
# (ValueError), or malformed XML (lxml's XMLSyntaxError, which is a SyntaxError; lxml is not
# imported here because Kanon does not depend on it directly).
_UNREADABLE: Final = (OpcError, zipfile.BadZipFile, KeyError, SyntaxError, ValueError)
# libxml2's code for a failed allocation (lxml's `ErrorTypes.ERR_NO_MEMORY`). lxml reports it as
# a syntax error, which would tell the person their file is damaged when it is only too large
# for the parsing process's memory limit (`kanon.documents.parsing.timed`).
_LIBXML_OUT_OF_MEMORY: Final = 2


class DocxParser:
    version: Final = PARSER_VERSION

    def __init__(self, limits: ParseLimits = DEFAULT_LIMITS) -> None:
        self._limits = limits

    def parse(self, content: bytes) -> list[ParsedBlock]:
        check_docx_expanded_size(content, self._limits)
        try:
            document = docx.Document(io.BytesIO(content))
        except _UNREADABLE as error:
            if getattr(error, "code", None) == _LIBXML_OUT_OF_MEMORY:
                raise MemoryError from None
            raise UnreadableDocumentError("DOCX") from None
        return bounded_blocks(_blocks(document), self._limits)


def _blocks(document: Document) -> Iterator[ParsedBlock]:
    trail = HeadingTrail()
    for item in document.iter_inner_content():
        if isinstance(item, Table):
            yield from _table_rows(item, trail.path)
        else:
            yield from _paragraph_block(item, trail)


def _paragraph_block(paragraph: Paragraph, trail: HeadingTrail) -> Iterator[ParsedBlock]:
    text = _clean(paragraph.text)
    if not text:
        return
    level = _heading_level(paragraph)
    if level is not None:
        yield ParsedBlock(text, None, trail.enter(level, text), BlockKind.HEADING)
    elif _is_list_item(paragraph):
        yield ParsedBlock(text, None, trail.path, BlockKind.LIST_ITEM)
    else:
        yield ParsedBlock(text, None, trail.path, BlockKind.PARAGRAPH)


def _heading_level(paragraph: Paragraph) -> int | None:
    style = paragraph.style
    match = _HEADING_STYLE.fullmatch(style.name or "") if style is not None else None
    return int(match.group(1)) if match else None


def _is_list_item(paragraph: Paragraph) -> bool:
    """A paragraph in a list style ("List Bullet", "List Paragraph"), or one numbered directly
    (as some editors export lists, in the Normal style with numbering properties)."""
    style = paragraph.style
    if style is not None and (style.name or "").lower().startswith("list"):
        return True
    properties = paragraph._p.pPr  # python-docx exposes no public accessor for numbering
    return properties is not None and properties.numPr is not None


def _table_rows(table: Table, heading_path: tuple[str, ...]) -> Iterator[ParsedBlock]:
    for row in table.rows:
        cells = [_clean(cell.text) for cell in row.cells]
        if any(cells):
            yield ParsedBlock(_CELL_SEPARATOR.join(cells), None, heading_path, BlockKind.TABLE_ROW)


def _clean(text: str) -> str:
    return " ".join(text.split())
