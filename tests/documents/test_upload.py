"""`upload`: validates, stores under a random name, refuses duplicates and full organisations."""

import hashlib
import re
import threading
from pathlib import Path
from typing import Any

import pytest
from django.db import IntegrityError
from pytest_django import Settings

from kanon.accounts.errors import CapabilityRequiredError
from kanon.accounts.permissions import Role
from kanon.audit import actions
from kanon.audit.models import AuditEvent
from kanon.documents.errors import (
    ContentMismatchError,
    DocumentLimitReachedError,
    DocumentsError,
    DuplicateDocumentError,
)
from kanon.documents.models import Document, DocumentState, MediaType
from kanon.documents.services import upload as upload_service
from kanon.documents.services.upload import upload
from kanon.documents.storage import path_of
from tests.concurrency import run_concurrently
from tests.documents.files import markdown_bytes, markdown_file, pdf_file, upload_file
from tests.factories import make_member, make_organisation


def stored_files(media_root: Path) -> list[Path]:
    return [path for path in media_root.rglob("*") if path.is_file()]


@pytest.mark.django_db
def test_upload_creates_an_uploaded_document_with_the_files_hash_and_size(
    media_root: Path,
) -> None:
    organisation = make_organisation()
    reviewer = make_member(organisation, Role.REVIEWER)
    content = markdown_bytes()

    document = upload(organisation, reviewer, upload_file("policy.md", content), "Policy", "en")

    assert document.state == DocumentState.UPLOADED
    assert (document.title, document.language) == ("Policy", "en")
    assert document.media_type == MediaType.MARKDOWN
    assert document.sha256 == hashlib.sha256(content).hexdigest()
    assert document.size_bytes == len(content)
    assert document.uploaded_by == reviewer
    assert path_of(organisation, document.storage_name).read_bytes() == content
    assert stored_files(media_root) == [path_of(organisation, document.storage_name)]


@pytest.mark.django_db
def test_the_file_is_stored_under_the_organisations_uuid_and_a_random_name(
    media_root: Path,
) -> None:
    organisation = make_organisation()
    owner = make_member(organisation, Role.OWNER)

    document = upload(organisation, owner, pdf_file("../../etc/passwd.pdf"), "", None)

    (stored,) = stored_files(media_root)
    assert stored.parent == media_root / str(organisation.public_id)
    assert re.fullmatch(r"[0-9a-f]{32}", stored.name)
    assert stored.name == document.storage_name
    assert "passwd" not in str(stored)


@pytest.mark.django_db
def test_the_stored_name_is_not_derived_from_the_filename() -> None:
    organisation = make_organisation()
    owner = make_member(organisation, Role.OWNER)

    first = upload(organisation, owner, pdf_file("same.pdf", marker="a"), "", None)
    second = upload(organisation, owner, pdf_file("same.pdf", marker="b"), "", None)

    assert first.storage_name != second.storage_name
    assert first.original_filename == second.original_filename == "same.pdf"


@pytest.mark.django_db
def test_an_empty_title_takes_the_file_name_without_its_extension() -> None:
    organisation = make_organisation()
    owner = make_member(organisation, Role.OWNER)

    document = upload(organisation, owner, markdown_file("Backup policy.md"), "  ", None)

    assert document.title == "Backup policy"


@pytest.mark.django_db
def test_a_duplicate_is_refused_naming_the_existing_document(media_root: Path) -> None:
    organisation = make_organisation()
    owner = make_member(organisation, Role.OWNER)
    upload(organisation, owner, markdown_file("first.md"), "Backup policy", None)

    with pytest.raises(DuplicateDocumentError, match="Backup policy"):
        upload(organisation, owner, markdown_file("copy.md"), "Copy", None)

    assert Document.objects.for_organisation(organisation).count() == 1
    assert len(stored_files(media_root)) == 1


@pytest.mark.django_db
def test_the_same_file_can_be_uploaded_by_two_organisations() -> None:
    first, second = make_organisation(), make_organisation()

    upload(first, make_member(first, Role.OWNER), markdown_file(), "", None)
    upload(second, make_member(second, Role.OWNER), markdown_file(), "", None)

    assert Document.objects.for_organisation(second).count() == 1


@pytest.mark.django_db
def test_an_organisation_at_its_document_limit_is_refused(
    settings: Settings, media_root: Path
) -> None:
    settings.KANON_MAX_DOCUMENTS_PER_ORGANISATION = 1
    organisation = make_organisation()
    owner = make_member(organisation, Role.OWNER)
    upload(organisation, owner, markdown_file(marker="a"), "", None)

    with pytest.raises(DocumentLimitReachedError):
        upload(organisation, owner, markdown_file(marker="b"), "", None)

    assert len(stored_files(media_root)) == 1


@pytest.mark.django_db
def test_a_refused_file_leaves_no_row_and_no_file(media_root: Path) -> None:
    organisation = make_organisation()
    owner = make_member(organisation, Role.OWNER)

    with pytest.raises(ContentMismatchError):
        upload(organisation, owner, upload_file("policy.pdf", markdown_bytes()), "", None)

    assert Document.objects.for_organisation(organisation).count() == 0
    assert stored_files(media_root) == []


@pytest.mark.django_db
def test_a_viewer_cannot_upload(media_root: Path) -> None:
    organisation = make_organisation()
    viewer = make_member(organisation, Role.VIEWER)

    with pytest.raises(CapabilityRequiredError):
        upload(organisation, viewer, markdown_file(), "", None)

    assert stored_files(media_root) == []


@pytest.mark.django_db
def test_a_member_of_another_organisation_cannot_upload_into_it() -> None:
    organisation = make_organisation()
    outsider = make_member(make_organisation(), Role.OWNER)

    with pytest.raises(CapabilityRequiredError):
        upload(organisation, outsider, markdown_file(), "", None)


@pytest.mark.django_db
def test_upload_records_one_event_with_hash_size_and_type_only() -> None:
    organisation = make_organisation()
    owner = make_member(organisation, Role.OWNER)

    document = upload(organisation, owner, markdown_file("secret-plans.md"), "Plans", None)

    (event,) = AuditEvent.objects.filter(action=actions.DOCUMENT_UPLOADED)
    assert (event.actor, event.organisation, event.target_id) == (
        owner,
        organisation,
        str(document.pk),
    )
    assert event.data == {
        "sha256": document.sha256,
        "size_bytes": document.size_bytes,
        "media_type": MediaType.MARKDOWN.value,
    }


@pytest.mark.usefixtures("committed_db")
def test_two_uploads_of_one_file_at_once_store_it_once(
    monkeypatch: pytest.MonkeyPatch, media_root: Path
) -> None:
    organisation = make_organisation()
    owner = make_member(organisation, Role.OWNER)
    # Each upload waits, after its duplicate check, for the other to pass the same check, so
    # both insert: the database's unique constraint is what refuses the second.
    after_check = threading.Barrier(2, timeout=5)
    refuse_duplicate = upload_service._refuse_duplicate

    def check_then_wait(*args: Any) -> None:
        refuse_duplicate(*args)
        after_check.wait()

    monkeypatch.setattr(upload_service, "_refuse_duplicate", check_then_wait)
    outcomes = run_concurrently(
        lambda: upload(organisation, owner, markdown_file(), "First", None),
        lambda: upload(organisation, owner, markdown_file(), "Second", None),
        caught=(DocumentsError, IntegrityError),
    )

    (document,) = (outcome for outcome in outcomes if isinstance(outcome, Document))
    (refused,) = (outcome for outcome in outcomes if not isinstance(outcome, Document))
    assert isinstance(refused, DuplicateDocumentError)
    assert refused.existing_title == document.title
    assert stored_files(media_root) == [path_of(organisation, document.storage_name)]
