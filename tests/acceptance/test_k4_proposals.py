"""K4 end to end through HTTP with the fake embedder: a policy is uploaded and read, the worker's
sweep embeds it, a reviewer starts a run on the start-run page against the published catalogue
and a Member State's layer, and the requirement's page lists the ranked candidate passages
with their scores, the passage holding the requirement's wording first."""

from collections.abc import Sequence

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client
from django.urls import reverse
from procrastinate.contrib.django import app

from kanon.accounts.models import Organisation, User
from kanon.accounts.permissions import Role
from kanon.catalogue.models import CatalogueVersion
from kanon.documents.models import Document
from kanon.matching.models import AssessmentRun, RunState
from tests.factories import import_published_catalogue, make_member, make_organisation
from tests.worker import run_queued_jobs

ART1 = "example:art1"
START = reverse("matching:start")

# The minimal catalogue's first requirement, verbatim, inside a section of a policy.
INVENTORY = (
    "Each entity shall keep an up-to-date inventory of the network and information systems it "
    "operates, and the security team reviews it."
)
VISITORS = "Visitors sign the book at the front desk."
POLICY = f"# Assets\n\n{INVENTORY}\n\n# Reception\n\n{VISITORS}\n".encode()


def uploaded_policy(client: Client) -> tuple[Organisation, User]:
    """A reviewer's policy uploaded and read through HTTP; not yet embedded."""
    organisation = make_organisation()
    reviewer = make_member(organisation, Role.REVIEWER)
    client.force_login(reviewer)
    client.post(reverse("accounts:switch-organisation", args=[organisation.public_id]))
    client.post(
        reverse("documents:upload"), {"chosen_files": [SimpleUploadedFile("policy.md", POLICY)]}
    )
    run_queued_jobs()
    return organisation, reviewer


def sweep_embeddings() -> None:
    """The worker's periodic sweep, then the embedding jobs it queues."""
    app.configure_task("matching.sweep_embeddings", allow_unknown=False).defer(timestamp=0)
    run_queued_jobs()
    run_queued_jobs()


def start_run(
    client: Client, version: CatalogueVersion, documents: Sequence[Document]
) -> AssessmentRun:
    """A run started on the start-run page and ranked by the worker."""
    response = client.post(
        START,
        {
            "name": "Policy review",
            "catalogue_version": version.pk,
            "member_states": ["XX"],
            "documents": [document.pk for document in documents],
        },
    )
    assert response.status_code == 302
    run = AssessmentRun.objects.for_organisation(documents[0].organisation).get()
    assert response["Location"] == reverse("matching:run", args=[run.public_id])
    run_queued_jobs()
    run.refresh_from_db()
    assert run.state == RunState.READY
    return run


def ranked_run(client: Client) -> tuple[AssessmentRun, User]:
    """A reviewer's policy uploaded, embedded and ranked, all as a person and the worker do it."""
    organisation, reviewer = uploaded_policy(client)
    version = import_published_catalogue().catalogue_version
    sweep_embeddings()
    (document,) = Document.objects.for_organisation(organisation)
    return start_run(client, version, [document]), reviewer


@pytest.mark.usefixtures("committed_db", "fake_models_without_rerank")
def test_a_run_started_on_its_page_ranks_the_passages_of_each_requirement(
    client: Client,
) -> None:
    organisation, _ = uploaded_policy(client)
    version = import_published_catalogue().catalogue_version
    (document,) = Document.objects.for_organisation(organisation)

    sweep_embeddings()
    start_page = client.get(START).content.decode()
    run = start_run(client, version, [document])
    page = client.get(reverse("matching:requirement", args=[run.public_id, ART1])).content
    proposals = page.decode()

    assert "Embedded: 2 passages." in start_page
    assert "Rank 1, similarity" in proposals
    assert "Rank 2, similarity" in proposals
    first = proposals.index("Rank 1, similarity")
    listed = proposals[proposals.index('<ol class="proposals">') : proposals.index("</ol>")]
    assert listed.index("Rank 1, similarity") < listed.index("Rank 2, similarity")
    # The first proposal is chosen and shown in context: the passage with the requirement's
    # wording, which the national provision and the requirement text both drive.
    assert first < proposals.index(INVENTORY)
    chosen = proposals[proposals.index('class="chosen-passage"') :]
    assert INVENTORY in chosen[: chosen.index("</blockquote>")]
    overview = client.get(reverse("matching:run", args=[run.public_id])).content.decode()
    assert "evidence_proposed" in overview
