"""What an upload must be before it is stored: an allowed extension, content that matches it,
and a size within the limit.

The extension and the content are both checked, because either alone can be forged: a renamed
executable has an allowed extension, and an allowed format with the wrong extension would be
handed to the wrong parser. Sniffing reads only what it needs: a DOCX's zip directory, not its
compressed members, so a zip bomb is not expanded here (the parser has its own limits).
"""

import codecs
import zipfile
from collections.abc import Callable
from pathlib import PurePath
from typing import Final

from django.conf import settings
from django.core.files.uploadedfile import UploadedFile

from kanon.documents.errors import (
    ContentMismatchError,
    FileTooLargeError,
    UnsupportedFileTypeError,
)
from kanon.documents.models import MediaType
from kanon.documents.parsing.limits import UNREADABLE_ZIP

EXTENSIONS: Final[dict[str, MediaType]] = {
    ".pdf": MediaType.PDF,
    ".docx": MediaType.DOCX,
    ".md": MediaType.MARKDOWN,
    ".markdown": MediaType.MARKDOWN,
}

_PDF_HEADER: Final = b"%PDF-"
_ZIP_HEADER: Final = b"PK\x03\x04"
_DOCX_MEMBERS: Final = frozenset({"[Content_Types].xml", "word/document.xml"})


def identify(file: UploadedFile) -> MediaType:
    """The file's media type, or an error saying why it is refused."""
    media_type = _media_type_by_extension(file.name or "")
    if file.size is None or file.size > settings.KANON_UPLOAD_MAX_BYTES:
        raise FileTooLargeError(settings.KANON_UPLOAD_MAX_BYTES)
    if not _CONTENT_CHECKS[media_type](file):
        raise ContentMismatchError(media_type.label)
    return media_type


def _media_type_by_extension(filename: str) -> MediaType:
    extension = PurePath(filename).suffix.lower()
    try:
        return EXTENSIONS[extension]
    except KeyError:
        raise UnsupportedFileTypeError(extension, EXTENSIONS) from None


def _is_pdf(file: UploadedFile) -> bool:
    file.seek(0)
    header: bytes = file.read(len(_PDF_HEADER))
    return header == _PDF_HEADER


def _is_docx(file: UploadedFile) -> bool:
    file.seek(0)
    try:
        with zipfile.ZipFile(file) as archive:
            return set(archive.namelist()) >= _DOCX_MEMBERS
    except UNREADABLE_ZIP:
        return False


def _is_markdown(file: UploadedFile) -> bool:
    """Valid UTF-8 text with no NUL byte, read in chunks, that does not start with the
    signature of another accepted format: a PDF written in ASCII only is valid UTF-8, and would
    otherwise be read as Markdown made of PDF syntax and shown as `ready`."""
    file.seek(0)
    if file.read(len(_PDF_HEADER)).startswith((_PDF_HEADER, _ZIP_HEADER)):
        return False
    decoder = codecs.getincrementaldecoder("utf-8")()
    try:
        for chunk in file.chunks():
            if b"\x00" in chunk:
                return False
            decoder.decode(chunk)
        decoder.decode(b"", final=True)
    except UnicodeDecodeError:
        return False
    return True


_CONTENT_CHECKS: Final[dict[MediaType, Callable[[UploadedFile], bool]]] = {
    MediaType.PDF: _is_pdf,
    MediaType.DOCX: _is_docx,
    MediaType.MARKDOWN: _is_markdown,
}
