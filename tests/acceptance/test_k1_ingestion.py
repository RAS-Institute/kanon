"""K1 end to end through HTTP: a PDF, a DOCX and a Markdown file are uploaded, the worker reads
them, and each document's page shows its passages with their source file and page or heading.
A document that cannot be read says why, and can be read again."""

from pathlib import Path

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client
from django.urls import reverse

from kanon.accounts.models import Organisation
from kanon.accounts.permissions import Role
from kanon.documents.models import Document
from kanon.documents.services import ingest as ingest_service
from tests.documents.parsing.documents import new_docx, write_docx, write_pdf
from tests.factories import make_member, make_organisation
from tests.worker import run_queued_jobs

UPLOAD = reverse("documents:upload")


def pdf_upload(directory: Path) -> SimpleUploadedFile:
    pages = [
        [(760, "Backups are taken every night and kept for thirty days.")],
        [(760, "Copies are stored in a second data centre.")],
    ]
    return SimpleUploadedFile("backup.pdf", write_pdf(directory / "backup.pdf", pages).read_bytes())


def docx_upload(directory: Path) -> SimpleUploadedFile:
    document = new_docx()
    document.add_heading("Backup policy", level=1)
    document.add_heading("Restore testing", level=2)
    document.add_paragraph("Restores are tested every quarter.")
    path = write_docx(directory / "backup.docx", document)
    return SimpleUploadedFile("backup.docx", path.read_bytes())


def markdown_upload() -> SimpleUploadedFile:
    content = b"# Incident handling\n\n## Reporting\n\nIncidents are reported within 24 hours.\n"
    return SimpleUploadedFile("incidents.md", content)


def logged_in_reviewer(client: Client) -> Organisation:
    organisation = make_organisation()
    client.force_login(make_member(organisation, Role.REVIEWER))
    client.post(reverse("accounts:switch-organisation", args=[organisation.public_id]))
    return organisation


def detail_page(client: Client, organisation: Organisation, filename: str) -> str:
    document = Document.objects.for_organisation(organisation).get(original_filename=filename)
    return client.get(reverse("documents:detail", args=[document.public_id])).content.decode()


@pytest.mark.usefixtures("committed_db")
def test_each_format_becomes_passages_that_show_their_file_and_page_or_heading(
    client: Client, tmp_path: Path
) -> None:
    organisation = logged_in_reviewer(client)
    files = [pdf_upload(tmp_path), docx_upload(tmp_path), markdown_upload()]

    client.post(UPLOAD, {"chosen_files": files})
    run_queued_jobs()
    pdf = detail_page(client, organisation, "backup.pdf")
    docx = detail_page(client, organisation, "backup.docx")
    markdown = detail_page(client, organisation, "incidents.md")

    # Two short paragraphs make one passage, which records both of its pages.
    assert "1 passage from backup.pdf" in pdf
    assert "Passage 1 · pp. 1\N{EN DASH}2" in pdf
    assert "Copies are stored in a second data centre." in pdf
    assert "2 passages from backup.docx" in docx
    assert (
        "Passage 2 · Backup policy \N{SINGLE RIGHT-POINTING ANGLE QUOTATION MARK} Restore testing"
        in docx
    )
    assert "Restores are tested every quarter." in docx
    # A heading with no text of its own is a passage of its own.
    assert "2 passages from incidents.md" in markdown
    assert (
        "Passage 2 · Incident handling \N{SINGLE RIGHT-POINTING ANGLE QUOTATION MARK} Reporting"
        in markdown
    )
    assert "hx-trigger" not in pdf + docx + markdown


@pytest.mark.usefixtures("committed_db")
def test_a_pdf_without_text_says_why_in_words_a_user_can_act_on(
    client: Client, tmp_path: Path
) -> None:
    organisation = logged_in_reviewer(client)
    scan = write_pdf(tmp_path / "scan.pdf", [[(760, "p. 1")], []]).read_bytes()
    client.post(UPLOAD, {"chosen_files": [SimpleUploadedFile("scan.pdf", scan)]})
    queued = detail_page(client, organisation, "scan.pdf")

    run_queued_jobs()
    failed = detail_page(client, organisation, "scan.pdf")

    assert "hx-trigger" in queued
    assert "The PDF has no text layer" in failed
    assert "Upload a PDF exported from the program that made the document" in failed
    assert "Read the document again" in failed


@pytest.mark.usefixtures("committed_db")
def test_a_document_that_failed_can_be_read_again(
    client: Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    organisation = logged_in_reviewer(client)
    client.post(UPLOAD, {"chosen_files": [markdown_upload()]})
    with monkeypatch.context() as slow:
        # Shorter than a child process takes to start: this reading cannot finish in time.
        slow.setattr(ingest_service, "PARSE_TIMEOUT_SECONDS", 0.001)
        run_queued_jobs()
    failed = detail_page(client, organisation, "incidents.md")
    document = Document.objects.for_organisation(organisation).get()

    retried = client.post(reverse("documents:retry", args=[document.public_id]), follow=True)
    run_queued_jobs()

    assert "Reading the file took longer than" in failed
    assert "The document will be read again." in retried.content.decode()
    assert (
        "Passage 2 · Incident handling \N{SINGLE RIGHT-POINTING ANGLE QUOTATION MARK} Reporting"
        in detail_page(client, organisation, "incidents.md")
    )
