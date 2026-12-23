"""`ParsedBlock`: what a parser produces and the chunker consumes.

Defined ahead of both so that the parsers and the chunker can be built
at the same time against one shape. Pure Python: no Django import, no I/O.
"""

from dataclasses import dataclass
from enum import StrEnum


class BlockKind(StrEnum):
    HEADING = "heading"
    PARAGRAPH = "paragraph"
    LIST_ITEM = "list_item"
    TABLE_ROW = "table_row"


@dataclass(frozen=True)
class ParsedBlock:
    """One unit of a document's text, in reading order.

    `page` is the 1-based page a PDF block is on, and None for formats without pages (DOCX,
    Markdown). `heading_path` holds the headings the block sits under, outermost first; a
    heading block's own path ends with its own text.
    """

    text: str
    page: int | None
    heading_path: tuple[str, ...]
    kind: BlockKind
