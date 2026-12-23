"""Small upload files written for the tests: no real document is ever used (docs/ARCHITECTURE.md
constraint 11). Each call can be given distinct content, so that two uploads do not collide on the
duplicate check."""

import io
import zipfile

from django.core.files.uploadedfile import SimpleUploadedFile

PDF_TYPE = "application/pdf"
DOCX_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
MARKDOWN_TYPE = "text/markdown"

_CONTENT_TYPES_XML = (
    '<?xml version="1.0" encoding="UTF-8"?>'
    '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"/>'
)


def pdf_bytes(marker: str = "one") -> bytes:
    return f"%PDF-1.4\n% test fixture {marker}\ntrailer<<>>\n%%EOF\n".encode()


def docx_bytes(marker: str = "one", members: tuple[str, ...] | None = None) -> bytes:
    """A zip with the two members that make it a DOCX, or with `members` instead."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name in members or ("[Content_Types].xml", "word/document.xml"):
            archive.writestr(name, _CONTENT_TYPES_XML if name.endswith("Types].xml") else marker)
    return buffer.getvalue()


def docx_needing_unsupported_zip_version() -> bytes:
    """A DOCX whose central directory says it needs zip version 9.9 to extract."""
    content = bytearray(docx_bytes("unsupported version"))
    # Byte 6 of a central directory entry is the version needed to extract, times ten.
    content[content.index(b"PK\x01\x02") + 6] = 99
    return bytes(content)


def docx_with_undecodable_name() -> bytes:
    """A DOCX with a member name flagged as UTF-8 whose bytes are not UTF-8."""
    content = docx_bytes("undecodable", ("[Content_Types].xml", "word/document.xml", "word/é.xml"))
    return content.replace("é".encode(), b"\xff\xfe")


def markdown_bytes(marker: str = "one") -> bytes:
    return f"# Backup policy\n\nBackups are tested every quarter ({marker}).\n".encode()


def upload_file(name: str, content: bytes) -> SimpleUploadedFile:
    return SimpleUploadedFile(name, content)


def pdf_file(name: str = "policy.pdf", marker: str = "one") -> SimpleUploadedFile:
    return upload_file(name, pdf_bytes(marker))


def markdown_file(name: str = "policy.md", marker: str = "one") -> SimpleUploadedFile:
    return upload_file(name, markdown_bytes(marker))
