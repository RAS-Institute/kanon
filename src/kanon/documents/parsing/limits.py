"""How much a parser will read before it refuses a document.

Upload validation (C1) bounds the stored file's size; these bound what the file expands to once
parsed. Each breach raises its own error, whose message tells the person what to do.
"""

import copy
import io
import sys
import zipfile
import zlib
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Final

from kanon.documents.errors import (
    ArchiveTooLargeError,
    EmptyDocumentError,
    TooManyBlocksError,
    TooManyPagesError,
    UnreadableDocumentError,
    UnstorableCharacterError,
)
from kanon.documents.parsing.blocks import ParsedBlock


@dataclass(frozen=True)
class ParseLimits:
    max_pages: int = 2_000
    # Sized to the parsing child's default memory limit (2 GiB of address space,
    # `KANON_PARSE_MEMORY_LIMIT_BYTES`). python-docx parses each XML part into an lxml tree,
    # measured at 14 to 20 times the XML's size (20 for a body of empty `<w:p/>` elements, the
    # smallest an element gets), plus the XML itself held while it is parsed: about 21 times.
    # 64 MiB of XML is then about 1.35 GiB, which leaves room for the child's own 0.2 GiB and the
    # blocks it builds within 2 GiB. Embedded images count too, but expand to about their stored
    # size, so a 25 MB upload of mostly images stays well under this figure. A lower memory
    # setting needs a lower figure here; past it, the child stops and says it ran out of memory.
    max_docx_expanded_bytes: int = 64 * 1024 * 1024
    # The plan names no figure. A 2,000-page PDF at fifty blocks a page reaches this; anything
    # larger is not a policy document a reviewer could read through.
    max_blocks: int = 100_000


DEFAULT_LIMITS = ParseLimits()

# What zipfile raises for an archive it cannot open or read, found by mutating the bytes of a
# valid DOCX: a damaged structure (BadZipFile, EOFError, OSError, ValueError from a negative
# seek), a zip version, compression method or encryption it does not implement
# (NotImplementedError), an encrypted member (RuntimeError), a member name flagged as UTF-8
# that is not (UnicodeDecodeError), and corrupt compressed data (zlib.error).
UNREADABLE_ZIP: Final = (
    zipfile.BadZipFile,
    EOFError,
    OSError,
    ValueError,
    NotImplementedError,
    RuntimeError,
    UnicodeDecodeError,
    zlib.error,
)

_READ_CHUNK_BYTES: Final = 64 * 1024


def check_page_count(page_count: int, limits: ParseLimits) -> None:
    if page_count > limits.max_pages:
        raise TooManyPagesError(limits.max_pages)


def check_docx_expanded_size(content: bytes, limits: ParseLimits) -> None:
    """Refuse a DOCX whose members expand to more than the limit in total, counting the bytes
    each member actually decompresses to, or one whose member differs from its declared size.

    The sizes the zip directory declares are not trusted. `ZipExtFile.read()` with no size, as
    python-docx calls it, decompresses a member's whole stream in one call and only then cuts
    the result to the declared size, so a directory that understates a member once let a 2 MB
    file make the parser allocate 4 GB. Here each member is read in bounded chunks and the
    output counted, so no more than the limit is ever held. A member whose real size is not its
    declared size is refused as damaged: python-docx then reads only members whose whole stream
    is known to fit within the limit.
    """
    remaining = limits.max_docx_expanded_bytes
    try:
        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            for member in archive.infolist():
                remaining -= _expanded_size(archive, member, remaining)
                if remaining < 0:
                    raise ArchiveTooLargeError(limits.max_docx_expanded_bytes)
    except UNREADABLE_ZIP:
        raise UnreadableDocumentError("DOCX") from None


def _expanded_size(archive: zipfile.ZipFile, member: zipfile.ZipInfo, allowance: int) -> int:
    """The number of bytes `member` decompresses to, read in chunks; reading stops as soon as
    the count passes `allowance`, and the count returned is then more than `allowance`."""
    # zipfile stops reading a member at the `file_size` it is opened with, and checks the CRC
    # there. A copy that claims the largest size reads the real stream to its end; the count
    # below is what stops it.
    unbounded = copy.copy(member)
    unbounded.file_size = sys.maxsize
    produced = 0
    with archive.open(unbounded) as stream:
        while chunk := stream.read(_READ_CHUNK_BYTES):
            produced += len(chunk)
            if produced > allowance:
                return produced
    if produced != member.file_size:
        raise UnreadableDocumentError("DOCX")
    return produced


def bounded_blocks(blocks: Iterable[ParsedBlock], limits: ParseLimits) -> list[ParsedBlock]:
    """The blocks a parser produces, taken one at a time, so that a document past the block
    limit is refused as soon as the limit is passed, before the rest of it is read.

    Every parser's output passes through here, so the rules for all of them are in one place.
    An empty result is an error, never an empty list: a document read as empty would otherwise
    show as "no evidence found" for every requirement. A block holding a character PostgreSQL
    cannot store is refused here, with a reason, rather than at the database, where it would
    fail the job without one.
    """
    taken: list[ParsedBlock] = []
    for block in blocks:
        if len(taken) == limits.max_blocks:
            raise TooManyBlocksError(limits.max_blocks)
        if _holds_unstorable_character(block):
            raise UnstorableCharacterError
        taken.append(block)
    if not taken:
        raise EmptyDocumentError
    return taken


# PostgreSQL text and jsonb cannot hold U+0000. The document fails with a reason rather than losing
# the character unseen (docs/ARCHITECTURE.md section 8: no silent fallback).
_NUL: Final = "\x00"


def _holds_unstorable_character(block: ParsedBlock) -> bool:
    return _NUL in block.text or any(_NUL in heading for heading in block.heading_path)
