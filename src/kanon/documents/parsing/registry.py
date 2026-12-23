"""The parser for each media type: a literal table and a lookup that fails closed.

Keys are the values of `documents.models.MediaType`; parsing sits below models in the app's
layers, so the strings are written out here and a test holds the two in step.
"""

from collections.abc import Mapping
from types import MappingProxyType
from typing import Final

from kanon.documents.errors import NoParserError
from kanon.documents.parsing.docx import DocxParser
from kanon.documents.parsing.markdown import MarkdownParser
from kanon.documents.parsing.pdf import PdfParser
from kanon.documents.parsing.protocol import DocumentParser

_PARSERS: Final[Mapping[str, DocumentParser]] = MappingProxyType(
    {
        "application/pdf": PdfParser(),
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document": DocxParser(),
        "text/markdown": MarkdownParser(),
    }
)


def parser_for(media_type: str) -> DocumentParser:
    try:
        return _PARSERS[media_type]
    except KeyError:
        raise NoParserError(media_type) from None


def parser_version_for(media_type: str) -> str:
    """The version of the output of the parser for `media_type`; fails closed like
    `parser_for`."""
    return parser_for(media_type).version
