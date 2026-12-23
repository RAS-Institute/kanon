"""What an upload must be: an allowed extension, matching content, and a size within the limit."""

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from pytest_django import Settings

from kanon.documents.errors import (
    ContentMismatchError,
    FileTooLargeError,
    UnsupportedFileTypeError,
)
from kanon.documents.models import MediaType
from kanon.documents.validation import identify
from tests.documents.files import docx_bytes, markdown_bytes, pdf_bytes, upload_file


@pytest.mark.parametrize(
    ("name", "content", "expected"),
    [
        ("policy.pdf", pdf_bytes(), MediaType.PDF),
        ("policy.docx", docx_bytes(), MediaType.DOCX),
        ("policy.md", markdown_bytes(), MediaType.MARKDOWN),
        ("POLICY.MARKDOWN", markdown_bytes(), MediaType.MARKDOWN),
    ],
)
def test_the_three_formats_are_accepted(name: str, content: bytes, expected: MediaType) -> None:
    assert identify(upload_file(name, content)) == expected


@pytest.mark.parametrize(
    "name",
    [
        "notes.txt",
        "setup.exe",
        "legacy.doc",
        "page.html",
        "archive.zip",
        "policy.pdf.exe",
        "README",
    ],
)
def test_each_other_file_type_is_refused(name: str) -> None:
    with pytest.raises(UnsupportedFileTypeError):
        identify(upload_file(name, markdown_bytes()))


@pytest.mark.parametrize(
    ("name", "content"),
    [
        ("policy.pdf", markdown_bytes()),
        ("policy.pdf", docx_bytes()),
        ("policy.docx", pdf_bytes()),
        ("policy.docx", b"PK\x03\x04 not really a zip"),
        ("policy.docx", docx_bytes(members=("[Content_Types].xml", "xl/workbook.xml"))),
        ("policy.docx", docx_bytes(members=("word/document.xml",))),
        ("policy.md", b"# Title\n\x00binary\n"),
        ("policy.md", b"# Caf\xe9 in Latin-1\n"),
        ("policy.md", pdf_bytes() + b"\xff\xfe"),
    ],
)
def test_a_file_whose_content_does_not_match_its_extension_is_refused(
    name: str, content: bytes
) -> None:
    with pytest.raises(ContentMismatchError):
        identify(upload_file(name, content))


@pytest.mark.parametrize(
    "content",
    [pdf_bytes(), b"PK\x03\x04" + markdown_bytes()],
    ids=["ascii-only pdf", "zip signature"],
)
def test_markdown_that_starts_with_another_formats_signature_is_refused(content: bytes) -> None:
    assert content.isascii()
    with pytest.raises(ContentMismatchError):
        identify(upload_file("renamed.md", content))


def test_a_file_over_the_size_limit_is_refused(settings: Settings) -> None:
    content = markdown_bytes()
    settings.KANON_UPLOAD_MAX_BYTES = len(content) - 1

    with pytest.raises(FileTooLargeError):
        identify(upload_file("policy.md", content))


def test_a_file_at_the_size_limit_is_accepted(settings: Settings) -> None:
    content = markdown_bytes()
    settings.KANON_UPLOAD_MAX_BYTES = len(content)

    assert identify(upload_file("policy.md", content)) == MediaType.MARKDOWN


def test_a_multibyte_character_split_across_chunks_is_valid_markdown() -> None:
    content = "#  Политика\n\n".encode() * 40_000
    file = SimpleUploadedFile("policy.md", content)
    # The first chunk ends inside a two-byte Cyrillic character: the next byte continues it.
    continuation = 0b10_000000
    assert content[file.DEFAULT_CHUNK_SIZE] & 0b11_000000 == continuation

    assert identify(file) == MediaType.MARKDOWN
