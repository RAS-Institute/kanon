"""The page that starts an assessment run: a member who may start
runs chooses a name, a published catalogue version, Member States with a published layer on it
and ready documents; each document shows how far it is embedded; `create_run`'s refusals show
on the form."""

from collections.abc import Sequence

import pytest
from django.test import Client
from django.urls import reverse

from kanon.accounts.models import Organisation, User
from kanon.accounts.permissions import Role
from kanon.catalogue.models import CatalogueVersion
from kanon.catalogue.services.withdraw import withdraw
from kanon.documents.models import Document
from kanon.matching.models import AssessmentRun
from kanon.matching.services.assess import ASSESS_TASK
from kanon.matching.services.embed import embed_document
from kanon.matching.spaces import current_space
from tests.factories import (
    logged_in_member,
    make_member,
    make_organisation,
    make_ready_document,
    make_validator,
)
from tests.matching.test_assess import INVENTORY, VISITORS, published_version
from tests.worker import queued_jobs

START = reverse("matching:start")

pytestmark = pytest.mark.usefixtures("fake_models_without_rerank")


def ready(organisation: Organisation, uploader: User, texts: Sequence[str]) -> Document:
    """A ready document, not yet embedded."""
    return make_ready_document(organisation, uploader, texts)


def embedded(organisation: Organisation, uploader: User, texts: Sequence[str]) -> Document:
    """A ready document wholly embedded in the current space."""
    document = ready(organisation, uploader, texts)
    space = current_space()
    assert space is not None
    embed_document(document.pk, organisation.pk, space.pk)
    return document


def member(client: Client, role: Role = Role.REVIEWER) -> tuple[Organisation, User]:
    organisation = make_organisation()
    return organisation, logged_in_member(client, organisation, role)


def runs_of(organisation: Organisation) -> list[AssessmentRun]:
    return list(AssessmentRun.objects.for_organisation(organisation))


def post(
    client: Client, version: CatalogueVersion, documents: Sequence[Document], **fields: object
) -> tuple[int, str]:
    form = {
        "name": "First look",
        "catalogue_version": version.pk,
        "documents": [document.pk for document in documents],
        **fields,
    }
    response = client.post(START, form)
    body = response["Location"] if response.status_code == 302 else response.content.decode()
    return response.status_code, body


@pytest.mark.django_db
def test_a_reviewer_starts_a_run_from_the_page(client: Client) -> None:
    version = published_version()
    organisation, reviewer = member(client)
    document = embedded(organisation, reviewer, (INVENTORY, VISITORS))

    page = client.get(START).content.decode()
    status, location = post(client, version, [document], member_states=["XX"])

    (run,) = runs_of(organisation)
    assert 'value="XX"' in page
    assert f'id="document-{document.pk}"' in page
    assert "Embedded: 2 passages." in page
    assert status == 302
    assert location == reverse("matching:run", args=[run.public_id])
    assert (run.name, run.catalogue_version, run.started_by) == ("First look", version, reviewer)
    assert [layer.member_state for layer in run.national_layers.all()] == ["XX"]
    assert [job.args["run_id"] for job in queued_jobs(ASSESS_TASK)] == [run.pk]
    assert reverse("matching:start") in client.get(reverse("matching:runs")).content.decode()


@pytest.mark.django_db
def test_a_document_not_yet_embedded_shows_its_progress_and_cannot_be_chosen(
    client: Client,
) -> None:
    version = published_version()
    organisation, reviewer = member(client)
    waiting = ready(organisation, reviewer, (INVENTORY, VISITORS, "Passwords expire."))

    page = client.get(START).content.decode()
    status, body = post(client, version, [waiting])

    assert "Not yet embedded: 0 of 3 passages." in page
    checkbox = page[page.index(f'id="document-{waiting.pk}"') - 200 :]
    assert "disabled" in checkbox[: checkbox.index(">", 200)]
    assert status == 200
    assert "is not ready for a run yet" in body
    assert runs_of(organisation) == []


@pytest.mark.django_db
def test_a_version_withdrawn_after_the_page_was_shown_is_refused_on_the_form(
    client: Client,
) -> None:
    version = published_version()
    organisation, reviewer = member(client)
    document = embedded(organisation, reviewer, (INVENTORY,))
    client.get(START)
    withdraw(version, make_validator())

    status, body = post(client, version, [document])

    assert status == 200
    assert "This catalogue version is not published." in body
    assert runs_of(organisation) == []


@pytest.mark.django_db
def test_without_a_document_or_with_a_member_state_without_a_layer_the_form_says_why(
    client: Client,
) -> None:
    version = published_version()
    organisation, reviewer = member(client)
    document = embedded(organisation, reviewer, (INVENTORY,))

    _, without_document = post(client, version, [])
    _, unknown_state = post(client, version, [document], member_states=["YY"])

    assert "Choose at least one document." in without_document
    assert "Select a valid choice. YY is not one of the available choices." in unknown_state
    assert runs_of(organisation) == []


@pytest.mark.django_db
def test_without_a_published_version_the_page_says_no_run_can_start(client: Client) -> None:
    member(client)

    page = client.get(START).content.decode()

    assert "No catalogue version is published, so no run can start." in page


@pytest.mark.django_db
def test_a_viewer_cannot_start_a_run(client: Client) -> None:
    version = published_version()
    organisation, _ = member(client, Role.VIEWER)
    document = embedded(organisation, make_member(organisation, Role.OWNER), (INVENTORY,))

    status, _ = post(client, version, [document])

    assert client.get(START).status_code == 403
    assert status == 403
    assert reverse("matching:start") not in client.get(reverse("matching:runs")).content.decode()
    assert runs_of(organisation) == []


@pytest.mark.django_db
def test_another_organisations_document_is_neither_offered_nor_accepted(client: Client) -> None:
    version = published_version()
    other = make_organisation()
    others = embedded(other, make_member(other, Role.OWNER), (INVENTORY,))
    organisation, reviewer = member(client)
    embedded(organisation, reviewer, (VISITORS,))

    page = client.get(START).content.decode()
    status, body = post(client, version, [others])

    assert f'id="document-{others.pk}"' not in page
    assert status == 200
    assert f"Select a valid choice. {others.pk} is not one of the available choices." in body
    assert runs_of(organisation) == runs_of(other) == []
