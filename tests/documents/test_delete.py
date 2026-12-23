"""`delete`: removes the file, then the row and its passages, and keeps only the hash and size
in the audit log."""

import pytest

from kanon.accounts.errors import CapabilityRequiredError
from kanon.accounts.permissions import Role
from kanon.audit import actions
from kanon.audit.models import AuditEvent
from kanon.documents.models import Document, Passage
from kanon.documents.services import ingest as ingest_service
from kanon.documents.services.delete import delete
from kanon.documents.services.ingest import ingest
from kanon.documents.storage import path_of
from tests.factories import make_document, make_member, make_organisation, make_passage


@pytest.mark.django_db
def test_delete_removes_the_file_from_disk_and_the_row() -> None:
    organisation = make_organisation()
    owner = make_member(organisation, Role.OWNER)
    document = make_document(organisation, owner)
    stored = path_of(organisation, document.storage_name)
    assert stored.is_file()

    delete(document, owner)

    assert not stored.exists()
    assert not Document.objects.for_organisation(organisation).exists()


@pytest.mark.django_db
def test_delete_removes_the_documents_passages() -> None:
    organisation = make_organisation()
    owner = make_member(organisation, Role.OWNER)
    document = make_document(organisation, owner)
    kept = make_document(organisation, owner)
    make_passage(document, 0)
    make_passage(document, 1)
    make_passage(kept, 0)

    delete(document, owner)

    remaining = Passage.objects.for_organisation(organisation)
    assert list(remaining.values_list("document_id", flat=True)) == [kept.pk]


@pytest.mark.django_db
def test_a_document_whose_file_is_already_gone_is_still_deleted() -> None:
    organisation = make_organisation()
    owner = make_member(organisation, Role.OWNER)
    document = make_document(organisation, owner)
    path_of(organisation, document.storage_name).unlink()

    delete(document, owner)

    assert not Document.objects.for_organisation(organisation).exists()


@pytest.mark.django_db
def test_delete_records_an_event_with_the_hash_and_size_only() -> None:
    organisation = make_organisation()
    owner = make_member(organisation, Role.OWNER)
    document = make_document(organisation, owner, name="secret-plans.md")
    document_id = document.pk

    delete(document, owner)

    (event,) = AuditEvent.objects.filter(action=actions.DOCUMENT_DELETED)
    assert (event.actor, event.organisation, event.target_id) == (
        owner,
        organisation,
        str(document_id),
    )
    assert event.data == {"sha256": document.sha256, "size_bytes": document.size_bytes}


@pytest.mark.django_db
def test_a_viewer_cannot_delete_and_the_file_stays() -> None:
    organisation = make_organisation()
    document = make_document(organisation, make_member(organisation, Role.OWNER))
    viewer = make_member(organisation, Role.VIEWER)

    with pytest.raises(CapabilityRequiredError):
        delete(document, viewer)

    assert path_of(organisation, document.storage_name).is_file()
    assert Document.objects.for_organisation(organisation).exists()


@pytest.mark.django_db
def test_delete_removes_the_passages_of_every_generation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    organisation = make_organisation()
    owner = make_member(organisation, Role.OWNER)
    document = make_document(organisation, owner)
    ingest(document.pk, organisation.pk)
    monkeypatch.setattr(ingest_service, "CHUNKER_VERSION", "next")
    ingest(document.pk, organisation.pk)
    passages = Passage.objects.for_organisation(organisation)
    assert passages.values("chunker_version").distinct().count() == 2

    delete(document, owner)

    assert not passages.exists()
