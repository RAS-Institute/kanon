"""Document pages through HTTP: list, upload, detail, download and delete."""

import hashlib
import re

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.http import FileResponse
from django.http.response import HttpResponseBase
from django.test import Client
from django.urls import reverse

from kanon.accounts.models import Organisation
from kanon.accounts.permissions import Role
from kanon.audit import actions
from kanon.audit.models import AuditEvent
from kanon.documents.models import Document, DocumentState, Passage, PassageGeneration
from kanon.documents.selectors import INGEST_TASK
from kanon.documents.storage import path_of
from tests.documents.files import (
    DOCX_TYPE,
    MARKDOWN_TYPE,
    PDF_TYPE,
    docx_bytes,
    docx_needing_unsupported_zip_version,
    docx_with_undecodable_name,
    markdown_bytes,
    markdown_file,
    pdf_bytes,
    pdf_file,
)
from tests.factories import (
    current_generation,
    logged_in_member,
    make_document,
    make_member,
    make_organisation,
    make_passage,
)
from tests.worker import queued_jobs, start_on_dead_worker

LIST = reverse("documents:list")
UPLOAD = reverse("documents:upload")


def url(name: str, document: Document) -> str:
    return reverse(f"documents:{name}", args=[document.public_id])


def downloaded(response: HttpResponseBase) -> bytes:
    assert isinstance(response, FileResponse)
    return response.getvalue()


def only_document(organisation: Organisation) -> Document:
    (document,) = Document.objects.for_organisation(organisation)
    return document


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("name", "content", "media_type"),
    [
        ("policy.pdf", pdf_bytes(), PDF_TYPE),
        ("policy.docx", docx_bytes(), DOCX_TYPE),
        ("policy.md", markdown_bytes(), MARKDOWN_TYPE),
    ],
)
def test_upload_list_download_and_delete_work_for_each_format(
    client: Client, name: str, content: bytes, media_type: str
) -> None:
    organisation = make_organisation()
    logged_in_member(client, organisation, Role.REVIEWER)

    uploaded = client.post(UPLOAD, {"chosen_files": [SimpleUploadedFile(name, content)]})
    document = only_document(organisation)
    listed = client.get(LIST).content.decode()
    download = client.get(url("download", document))
    deleted = client.post(url("delete", document))

    assert uploaded.status_code == 302
    assert document.media_type == media_type
    assert url("detail", document) in listed
    assert download.status_code == 200
    assert downloaded(download) == content
    assert download["Content-Type"] == media_type
    assert deleted.status_code == 302
    assert not Document.objects.for_organisation(organisation).exists()
    assert not path_of(organisation, document.storage_name).exists()


@pytest.mark.django_db
def test_download_is_an_attachment_that_the_browser_must_not_sniff(client: Client) -> None:
    organisation = make_organisation()
    user = logged_in_member(client, organisation, Role.VIEWER)
    document = make_document(organisation, make_member(organisation, Role.OWNER))
    assert user != document.uploaded_by

    response = client.get(url("download", document))

    assert response["Content-Disposition"] == 'attachment; filename="policy.md"'
    assert response["X-Content-Type-Options"] == "nosniff"


@pytest.mark.django_db
def test_download_of_a_document_whose_file_is_gone_is_404(client: Client) -> None:
    organisation = make_organisation()
    owner = logged_in_member(client, organisation, Role.OWNER)
    document = make_document(organisation, owner)
    path_of(organisation, document.storage_name).unlink()

    assert client.get(url("download", document)).status_code == 404


@pytest.mark.django_db
def test_download_of_a_file_that_no_longer_has_its_upload_hash_is_refused_and_audited(
    client: Client,
) -> None:
    organisation = make_organisation()
    viewer = logged_in_member(client, organisation, Role.VIEWER)
    document = make_document(organisation, make_member(organisation, Role.OWNER))
    altered = b"# Altered\n\nNot the file that was uploaded.\n"
    path_of(organisation, document.storage_name).write_bytes(altered)

    response = client.get(url("download", document), follow=True)

    assert not isinstance(response, FileResponse)
    assert response.redirect_chain == [(url("detail", document), 302)]
    assert "no longer matches the file that was uploaded" in response.content.decode()
    (event,) = AuditEvent.objects.filter(action=actions.DOCUMENT_FILE_ALTERED)
    assert (event.actor, event.organisation, event.target_id) == (
        viewer,
        organisation,
        str(document.pk),
    )
    assert event.data == {
        "sha256": document.sha256,
        "stored_sha256": hashlib.sha256(altered).hexdigest(),
        "use": "download",
    }


@pytest.mark.django_db
def test_several_files_are_uploaded_at_once_and_a_refused_one_is_reported(
    client: Client,
) -> None:
    organisation = make_organisation()
    logged_in_member(client, organisation, Role.REVIEWER)
    files = [pdf_file("a.pdf"), SimpleUploadedFile("notes.txt", b"text"), markdown_file("b.md")]

    response = client.post(UPLOAD, {"chosen_files": files, "language": "en"}, follow=True)

    titles = Document.objects.for_organisation(organisation).values_list("title", "language")
    assert sorted(titles) == [("a", "en"), ("b", "en")]
    assert "notes.txt: Files of type “.txt” cannot be uploaded" in response.content.decode()


@pytest.mark.django_db
def test_a_zip_that_cannot_be_opened_is_refused_and_the_other_files_are_uploaded(
    client: Client,
) -> None:
    organisation = make_organisation()
    logged_in_member(client, organisation, Role.REVIEWER)
    files = [
        SimpleUploadedFile("version.docx", docx_needing_unsupported_zip_version()),
        SimpleUploadedFile("name.docx", docx_with_undecodable_name()),
        markdown_file("good.md"),
    ]

    response = client.post(UPLOAD, {"chosen_files": files}, follow=True)

    assert response.status_code == 200
    assert [document.title for document in Document.objects.for_organisation(organisation)] == [
        "good"
    ]
    page = response.content.decode()
    for name in ("version.docx", "name.docx"):
        assert re.search(rf"{name}: The file\S+ content is not a DOCX file", page)


@pytest.mark.django_db
def test_a_title_with_several_files_is_refused(client: Client) -> None:
    organisation = make_organisation()
    logged_in_member(client, organisation, Role.REVIEWER)

    response = client.post(
        UPLOAD, {"chosen_files": [pdf_file(), markdown_file()], "title": "One title"}, follow=True
    )

    assert not Document.objects.for_organisation(organisation).exists()
    assert "A title can be given only when uploading one file." in response.content.decode()


@pytest.mark.django_db
def test_an_upload_without_a_file_is_refused(client: Client) -> None:
    organisation = make_organisation()
    logged_in_member(client, organisation, Role.REVIEWER)

    response = client.post(UPLOAD, {"title": "Nothing"}, follow=True)

    assert not Document.objects.for_organisation(organisation).exists()
    assert "The form was not accepted" in response.content.decode()
    assert "This field is required." in response.content.decode()


@pytest.mark.django_db
def test_the_detail_page_shows_the_document(client: Client) -> None:
    organisation = make_organisation()
    owner = logged_in_member(client, organisation, Role.OWNER)
    document = make_document(organisation, owner, name="Backup policy.md")

    page = client.get(url("detail", document)).content.decode()

    assert "Backup policy" in page
    assert document.sha256 in page
    assert url("delete", document) in page


@pytest.mark.django_db
def test_delete_asks_for_confirmation_before_it_deletes(client: Client) -> None:
    organisation = make_organisation()
    owner = logged_in_member(client, organisation, Role.OWNER)
    document = make_document(organisation, owner)

    response = client.get(url("delete", document))

    assert response.status_code == 200
    page = " ".join(response.content.decode().split())
    assert "cannot be undone" in page
    assert (
        "Gap reports already issued are kept, and they still quote the passages they took from "
        "this document." in page
    )
    assert Document.objects.for_organisation(organisation).exists()


@pytest.mark.django_db
@pytest.mark.parametrize("is_evaluation", [True, False], ids=["evaluation", "ordinary"])
def test_only_an_evaluation_organisation_is_told_that_gold_set_labels_go_too(
    client: Client,
    is_evaluation: bool,  # noqa: FBT001 -- a parametrised case, not a flag a caller sets
) -> None:
    organisation = make_organisation(is_evaluation=is_evaluation)
    owner = logged_in_member(client, organisation, Role.OWNER)

    page = client.get(url("delete", make_document(organisation, owner))).content.decode()

    notice = "any labels on this document in gold sets, frozen ones included, are deleted too"
    assert (notice in " ".join(page.split())) == is_evaluation


@pytest.mark.django_db
def test_a_viewer_sees_documents_but_cannot_upload_or_delete(client: Client) -> None:
    organisation = make_organisation()
    document = make_document(organisation, make_member(organisation, Role.OWNER))
    logged_in_member(client, organisation, Role.VIEWER)

    listed = client.get(LIST)
    upload = client.post(UPLOAD, {"chosen_files": [markdown_file(marker="viewer")]})
    delete = client.post(url("delete", document))

    assert listed.status_code == 200
    assert UPLOAD not in listed.content.decode()
    assert (upload.status_code, delete.status_code) == (403, 403)
    assert Document.objects.for_organisation(organisation).count() == 1


@pytest.mark.django_db
def test_member_of_one_organisation_cannot_reach_anothers_documents(client: Client) -> None:
    own = make_organisation()
    logged_in_member(client, own, Role.OWNER)
    other = make_organisation()
    theirs = make_document(other, make_member(other, Role.OWNER), name="their-plans.md")
    make_passage(theirs)

    listed = client.get(LIST).content.decode()
    statuses = [
        client.get(url("detail", theirs)).status_code,
        client.get(url("ingestion", theirs)).status_code,
        client.post(url("retry", theirs)).status_code,
        client.get(url("download", theirs)).status_code,
        client.get(url("delete", theirs)).status_code,
        client.post(url("delete", theirs)).status_code,
    ]

    assert statuses == [404, 404, 404, 404, 404, 404]
    assert "their-plans" not in listed
    assert url("detail", theirs) not in listed
    assert Document.objects.for_organisation(other).count() == 1
    assert Passage.objects.for_organisation(other).count() == 1
    assert path_of(other, theirs.storage_name).is_file()
    assert not Passage.objects.for_organisation(own).exists()


def ready_with_passages(document: Document) -> Document:
    """The document as ingestion leaves it, with passages that have pages, headings or neither."""
    passages: list[tuple[str, dict[str, object]]] = [
        ("On page four.", {"page_start": 4, "page_end": 4, "heading_path": []}),
        ("Across two pages.", {"page_start": 4, "page_end": 5, "heading_path": []}),
        ("Under headings.", {"heading_path": ["Backup policy", "Restore testing"]}),
        ("Under nothing.", {"page_start": None, "page_end": None, "heading_path": []}),
    ]
    for ordinal, (text, locator) in enumerate(passages, start=1):
        make_passage(document, ordinal, text, locator)
    document.mark_ready(current_generation(document))
    return document


@pytest.mark.django_db
def test_the_detail_page_shows_each_passage_with_its_place_in_the_document(
    client: Client,
) -> None:
    organisation = make_organisation()
    logged_in_member(client, organisation, Role.VIEWER)
    uploader = make_member(organisation, Role.OWNER)
    document = ready_with_passages(make_document(organisation, uploader))

    page = client.get(url("detail", document)).content.decode()

    assert "Passage 1 · p. 4" in page
    assert "Passage 2 · pp. 4\N{EN DASH}5" in page
    assert (
        "Passage 3 · Backup policy \N{SINGLE RIGHT-POINTING ANGLE QUOTATION MARK} Restore testing"
        in page
    )
    assert "Passage 4</p>" in page
    assert page.index("On page four.") < page.index("Under nothing.")
    assert "hx-trigger" not in page


@pytest.mark.django_db
def test_the_page_polls_while_the_document_is_waiting_to_be_read(client: Client) -> None:
    organisation = make_organisation()
    owner = logged_in_member(client, organisation, Role.OWNER)
    document = make_document(organisation, owner)

    page = client.get(url("detail", document)).content.decode()
    fragment = client.get(url("ingestion", document)).content.decode()

    assert f'hx-get="{url("ingestion", document)}"' in page
    assert fragment.lstrip().startswith('<section id="ingestion"')
    assert 'hx-trigger="every 2s"' in fragment
    assert "<html" not in fragment


@pytest.mark.django_db
def test_a_failed_document_shows_why_and_a_viewer_cannot_retry_it(client: Client) -> None:
    organisation = make_organisation()
    document = make_document(organisation, make_member(organisation, Role.OWNER))
    document.state = DocumentState.FAILED
    document.failure_reason = "The PDF has no text layer."
    document.save()
    logged_in_member(client, organisation, Role.VIEWER)

    page = client.get(url("detail", document)).content.decode()
    retry = client.post(url("retry", document))

    assert "The PDF has no text layer." in page
    assert url("retry", document) not in page
    assert retry.status_code == 403


@pytest.mark.django_db
def test_a_document_whose_reading_again_failed_shows_why_and_only_its_current_generation(
    client: Client,
) -> None:
    organisation = make_organisation()
    owner = logged_in_member(client, organisation, Role.OWNER)
    document = make_document(organisation, owner)
    make_passage(document, 1, "From an earlier generation.")
    document.mark_ready(PassageGeneration("next", "next"))
    make_passage(document, 1, "From the current generation.")
    document.mark_reading_failed_on(PassageGeneration("next", "next"), "The file is missing.")

    page = client.get(url("detail", document)).content.decode()

    assert "Reading the document again failed" in page
    assert "The file is missing." in page
    assert "From the current generation." in page
    assert "From an earlier generation." not in page
    assert url("retry", document) in page


@pytest.mark.django_db
def test_a_reading_stopped_by_a_dead_worker_offers_to_read_the_document_again(
    client: Client,
) -> None:
    organisation = make_organisation()
    owner = logged_in_member(client, organisation, Role.OWNER)
    document = make_document(organisation, owner)
    document.mark_parsing()
    reading = client.get(url("ingestion", document)).content.decode()
    (job,) = queued_jobs(INGEST_TASK)
    start_on_dead_worker(job)

    stopped = client.get(url("ingestion", document)).content.decode()
    client.post(url("retry", document))

    assert url("retry", document) not in reading
    assert "Reading the document stopped before it finished" in stopped
    assert url("retry", document) in stopped
    document.refresh_from_db()
    assert document.state == DocumentState.UPLOADED


@pytest.mark.django_db
def test_retrying_a_document_that_has_not_failed_is_refused_with_a_message(
    client: Client,
) -> None:
    organisation = make_organisation()
    owner = logged_in_member(client, organisation, Role.OWNER)
    document = make_document(organisation, owner)

    response = client.post(url("retry", document), follow=True)

    assert (
        "Only a document whose reading failed or stopped unfinished can be read again."
        in response.content.decode()
    )


@pytest.mark.django_db
def test_document_pages_need_a_current_organisation(client: Client) -> None:
    client.force_login(make_member(make_organisation(), Role.OWNER))

    response = client.get(LIST)

    assert response.status_code == 302
    assert response["Location"] == reverse("accounts:organisations")
