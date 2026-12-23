"""The shape every document parser has (the Adapter pattern: one class per file format)."""

from typing import Protocol

from kanon.documents.parsing.blocks import ParsedBlock


class DocumentParser(Protocol):
    @property
    def version(self) -> str:
        """The version of the parser's output: the same file gives the same blocks under one
        version. Recorded on every passage the parser's blocks become."""
        ...

    def parse(self, content: bytes) -> list[ParsedBlock]:
        """The blocks of the file whose bytes are `content`, in reading order, never empty.

        The parser is given the bytes, not a path: ingestion parses the very bytes whose hash it
        checked, so a file replaced on disk meanwhile is not what is read.

        Raises a `DocumentParseError` subclass, whose message a person can act on, when the
        file cannot be read or holds no text. A parser does no chunking.
        """
        ...
