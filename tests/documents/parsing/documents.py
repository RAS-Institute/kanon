"""Builders for the small PDF and DOCX files the parser tests read.

The files are written for the tests at run time, never taken from a real document
(docs/ARCHITECTURE.md constraint 11). Building them here, rather than committing binaries, keeps
each fixture's content readable next to the test that expects it. The Markdown fixture is plain text
and is committed as `policy.md`.
"""

import io
import struct
import zipfile
from collections.abc import Sequence
from pathlib import Path

import docx
from pypdf import PdfReader, PdfWriter

# One line of a PDF page: its baseline height in points from the bottom of an A4 page, and its
# text. A gap of more than one line height between two lines is a blank line in the text.
type PdfLine = tuple[int, str]


def write_pdf(path: Path, pages: Sequence[Sequence[PdfLine]]) -> Path:
    """A PDF with one page per entry, each line drawn in Helvetica at its height."""
    contents = [
        "\n".join(
            f"BT /F1 11 Tf 72 {height} Td ({_escape(text)}) Tj ET" for height, text in lines
        ).encode("latin-1")
        for lines in pages
    ]
    return write_pdf_of_contents(path, contents)


def write_pdf_of_contents(path: Path, contents: Sequence[bytes]) -> Path:
    """A PDF with one page per entry, whose content stream is the bytes given, valid or not."""
    objects: list[bytes] = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"",  # the page tree, filled in once the page objects are numbered
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    page_numbers = []
    for content in contents:
        objects.append(b"<< /Length %d >>\nstream\n%s\nendstream" % (len(content), content))
        objects.append(
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] "
            b"/Resources << /Font << /F1 3 0 R >> >> /Contents %d 0 R >>" % len(objects)
        )
        page_numbers.append(len(objects))
    kids = b" ".join(b"%d 0 R" % number for number in page_numbers)
    objects[1] = b"<< /Type /Pages /Kids [%s] /Count %d >>" % (kids, len(page_numbers))
    path.write_bytes(_pdf_file(objects))
    return path


def write_encrypted_pdf(path: Path, pages: Sequence[Sequence[PdfLine]]) -> Path:
    writer = PdfWriter(clone_from=PdfReader(write_pdf(path, pages)))
    writer.encrypt(user_password="")
    writer.write(path)
    return path


def _escape(text: str) -> str:
    return text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def _pdf_file(objects: list[bytes]) -> bytes:
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += b"%d 0 obj\n%s\nendobj\n" % (number, body)
    xref_at = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    out += b"".join(b"%010d 00000 n \n" % offset for offset in offsets)
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (
        len(objects) + 1,
        xref_at,
    )
    return bytes(out)


def new_docx() -> docx.document.Document:
    return docx.Document()


def write_docx(path: Path, document: docx.document.Document) -> Path:
    document.save(str(path))
    return path


def write_zip(path: Path, members: dict[str, int]) -> Path:
    """A zip whose members hold the given numbers of zero bytes, compressed."""
    chunk = bytes(1024 * 1024)
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, size in members.items():
            with archive.open(name, "w") as member:
                for start in range(0, size, len(chunk)):
                    member.write(chunk[: size - start])
    return path


def declare_member_size(path: Path, name: str, declared_size: int) -> Path:
    """Rewrite the uncompressed size of member `name` in both its local header and its central
    directory entry, so that the zip's directory lies about what the member expands to."""
    content = bytearray(path.read_bytes())
    with zipfile.ZipFile(path) as archive:
        local_header = archive.getinfo(name).header_offset
    # The uncompressed size is at byte 22 of a local header and byte 24 of a central entry,
    # whose file name starts at byte 46.
    struct.pack_into("<I", content, local_header + 22, declared_size)
    central = content.index(b"PK\x01\x02")
    while content[central + 46 : central + 46 + len(name)] != name.encode():
        central = content.index(b"PK\x01\x02", central + 4)
    struct.pack_into("<I", content, central + 24, declared_size)
    path.write_bytes(bytes(content))
    return path


def write_docx_of_repeated_xml(path: Path, body_xml: str, count: int) -> Path:
    """A valid DOCX whose body is `body_xml` written `count` times: a small file that expands
    to `len(body_xml) * count` bytes of XML. Written in slices, so the test holds little of it."""
    template = io.BytesIO()
    new_docx().save(template)
    repeats_per_write = 64 * 1024
    with (
        zipfile.ZipFile(template) as source,
        zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as out,
    ):
        for member in source.infolist():
            content = source.read(member.filename)
            if member.filename != "word/document.xml":
                out.writestr(member.filename, content)
                continue
            head, tail = content.split(b"<w:body>", 1)
            with out.open(member.filename, "w") as body:
                body.write(head + b"<w:body>")
                for start in range(0, count, repeats_per_write):
                    body.write(body_xml.encode() * min(repeats_per_write, count - start))
                body.write(tail)
    return path
