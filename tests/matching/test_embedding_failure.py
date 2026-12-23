"""A document that cannot be embedded says so, and why, on the page that starts a run."""

import pytest
from django.test import Client
from django.urls import reverse

from kanon.accounts.errors import CapabilityRequiredError
from kanon.accounts.permissions import Role
from kanon.ai.errors import ProviderDisabledError
from kanon.ai.models import Provider
from kanon.documents.errors import DocumentNotFoundError
from kanon.documents.models import Document
from kanon.matching.errors import EmbeddingSpaceClosedError
from kanon.matching.models import EmbeddingFailure
from kanon.matching.selectors import documents_awaiting_embedding
from kanon.matching.services.embed import (
    EMBED_DOCUMENT_TASK,
    embed_document,
    give_up_embedding,
    retry_embedding,
)
from kanon.matching.tasks import embed_document_job
from tests.factories import logged_in_member, make_member
from tests.matching.test_assess import published_version
from tests.matching.test_embedding import (
    organisation_with_document,
    ready_document,
    space,
    space_of_an_earlier_text_rule,
)
from tests.worker import queued_jobs

START = reverse("matching:start")
WAITING = "Not yet embedded: 0 of 2 passages."
FAILED = "Embedding failed: 0 of 2 passages are embedded."
QUOTED = "Passage 0 of the document"
STOPPED = "Embedding this document was stopped for this test."


@pytest.fixture(autouse=True)
def _published_catalogue(fake_models: None) -> None:  # noqa: ARG001 -- requested for its setup
    published_version()


def run_job(document: Document) -> None:
    embed_document_job(
        document_id=document.pk, organisation_id=document.organisation_id, space_id=space().pk
    )


def give_up(document: Document) -> None:
    give_up_embedding(document.pk, document.organisation_id, space().pk, STOPPED)


def embed_again_url(document: Document) -> str:
    return reverse("matching:retry-embedding", args=[document.public_id])


def test_a_failed_attempt_shows_its_reason_until_a_later_one_succeeds(client: Client) -> None:
    organisation, document = organisation_with_document(2)
    logged_in_member(client, organisation, Role.REVIEWER)
    before = client.get(START).content.decode()
    Provider.objects.update(is_enabled=False)
    for _attempt in range(2):
        with pytest.raises(ProviderDisabledError):
            run_job(document)
    failed = client.get(START).content.decode()
    Provider.objects.update(is_enabled=True)
    run_job(document)
    embedded = client.get(START).content.decode()

    assert WAITING in before
    assert FAILED not in before
    assert FAILED in failed
    assert "Provider Fake models is disabled" in failed
    assert "Kanon tries again by itself" in failed
    assert WAITING not in failed
    assert "Embedded: 2 passages." in embedded
    assert not EmbeddingFailure.objects.for_organisation(organisation).exists()


def test_a_fault_in_kanon_is_shown_without_the_text_of_the_error(
    client: Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    organisation, document = organisation_with_document(2)
    logged_in_member(client, organisation, Role.REVIEWER)

    def defect(*_args: object) -> None:
        raise RuntimeError(QUOTED)

    monkeypatch.setattr("kanon.ai.gateway.embed_passages", defect)
    with pytest.raises(RuntimeError):
        run_job(document)

    page = client.get(START).content.decode()
    assert "fault in Kanon itself" in page
    assert QUOTED not in page


def test_the_sweep_tries_a_failed_document_again_but_not_one_given_up() -> None:
    organisation, failed = organisation_with_document(1)
    given_up = ready_document(organisation, failed.uploaded_by, 1)
    Provider.objects.update(is_enabled=False)
    with pytest.raises(ProviderDisabledError):
        run_job(failed)
    give_up(given_up)

    assert documents_awaiting_embedding(space()) == [(failed.pk, organisation.pk)]


def test_a_document_deleted_while_it_was_embedded_leaves_no_failure() -> None:
    organisation, _ = organisation_with_document(1)

    give_up_embedding(0, organisation.pk, space().pk, STOPPED)

    assert not EmbeddingFailure.objects.for_organisation(organisation).exists()


def test_a_job_on_a_space_that_takes_no_new_vector_leaves_no_failure() -> None:
    """No page would show it: the space is never current again."""
    organisation, document = organisation_with_document(1)
    closed = space_of_an_earlier_text_rule()
    ids = {
        "document_id": document.pk,
        "organisation_id": organisation.pk,
        "space_id": closed.pk,
    }
    EmbeddingFailure.objects.for_organisation(organisation).create(
        organisation=organisation, document=document, space=closed, reason=STOPPED
    )

    with pytest.raises(EmbeddingSpaceClosedError):
        embed_document_job(**ids)
    after_the_job = EmbeddingFailure.objects.for_organisation(organisation).count()
    give_up_embedding(**ids, reason=STOPPED)

    assert after_the_job == 0
    assert not EmbeddingFailure.objects.for_organisation(organisation).exists()


def test_asking_again_without_an_embedding_model_says_so(client: Client) -> None:
    organisation, document = organisation_with_document(1)
    logged_in_member(client, organisation, Role.REVIEWER)
    give_up(document)
    Provider.objects.get().profiles.update(is_active=False)

    page = client.post(embed_again_url(document), follow=True).content.decode()

    assert "No embedding model is active." in page
    assert queued_jobs(EMBED_DOCUMENT_TASK) == []


def test_a_viewer_cannot_ask_for_a_document_to_be_embedded_again(client: Client) -> None:
    organisation, document = organisation_with_document(1)
    viewer = logged_in_member(client, organisation, Role.VIEWER)
    give_up(document)

    assert client.post(embed_again_url(document)).status_code == 403
    with pytest.raises(CapabilityRequiredError):
        retry_embedding(document, viewer)
    assert queued_jobs(EMBED_DOCUMENT_TASK) == []


def test_a_member_of_one_organisation_neither_sees_nor_clears_anothers_embedding_failure(
    client: Client,
) -> None:
    organisation, own = organisation_with_document(1)
    other, others = organisation_with_document(1)
    logged_in_member(client, organisation, Role.OWNER)
    give_up(own)
    give_up(others)
    EmbeddingFailure.objects.for_organisation(other).update(reason="Only the other sees this.")

    page = client.get(START).content.decode()
    asked = client.post(embed_again_url(others)).status_code
    with pytest.raises(CapabilityRequiredError):
        retry_embedding(others, make_member(organisation, Role.OWNER))
    # Jobs that name the wrong organisation neither delete nor write a failure.
    with pytest.raises(DocumentNotFoundError):
        embed_document(others.pk, organisation.pk, space().pk)
    with pytest.raises(DocumentNotFoundError):
        embed_document_job(
            document_id=others.pk, organisation_id=organisation.pk, space_id=space().pk
        )
    give_up_embedding(others.pk, organisation.pk, space().pk, "Written by another organisation.")

    assert STOPPED in page
    assert "Only the other sees this." not in page
    assert asked == 404
    (kept,) = EmbeddingFailure.objects.for_organisation(other)
    assert (kept.reason, kept.given_up) == ("Only the other sees this.", True)
    (untouched,) = EmbeddingFailure.objects.for_organisation(organisation)
    assert untouched.document_id == own.pk
