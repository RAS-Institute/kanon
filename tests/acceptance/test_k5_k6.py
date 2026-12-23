"""K5 and K6 end to end through HTTP with the fake embedder: a policy is uploaded and read, a run
ranks its passages against a published catalogue, and a reviewer accepts, rejects and resets
proposals on the review pages. The run's overview shows each requirement's coverage status with
the accepted passages quoted and linked to their document, and only what a person accepted
counts. The run is started on its page, as in K4."""

import pytest
from django.test import Client
from django.urls import reverse

from kanon.catalogue.models import EvidenceExample
from kanon.matching.models import AssessmentRun, Proposal
from tests.acceptance.test_k4_proposals import INVENTORY, VISITORS, ranked_run

ART1 = "example:art1"
ART2 = "example:art2"


def overview(client: Client, run: AssessmentRun) -> str:
    response = client.get(reverse("matching:run", args=[run.public_id]))
    assert response.status_code == 200
    return response.content.decode()


def row_of(page: str, key: str) -> str:
    """The overview's table row of the requirement."""
    start = page.index(f"<code>{key}</code>")
    return page[start : page.index("</tr>", start)]


def status_of(page: str, key: str) -> str:
    row = row_of(page, key)
    start = row.index('data-status="') + len('data-status="')
    return row[start : row.index('"', start)]


def proposal_of(run: AssessmentRun, key: str, words: str) -> Proposal:
    (found,) = [
        proposal
        for proposal in Proposal.objects.for_organisation(run.organisation).filter(
            run=run, requirement__key=key
        )
        if words in proposal.passage.text
    ]
    return found


def decide(client: Client, run: AssessmentRun, proposal: Proposal, **form: object) -> None:
    response = client.post(reverse("matching:decide", args=[run.public_id, proposal.pk]), form)
    assert response.status_code == 302


@pytest.mark.usefixtures("committed_db", "fake_models_without_rerank")
def test_each_requirement_shows_its_status_and_the_accepted_passages_quoted_with_their_source(
    client: Client,
) -> None:
    run, _ = ranked_run(client)
    inventory = proposal_of(run, ART1, INVENTORY)
    (example,) = EvidenceExample.objects.filter(requirement=inventory.requirement)

    proposed = overview(client, run)
    decide(client, run, inventory, verdict="accepted", evidence_examples=[example.pk])
    art2_ids = [
        proposal.pk
        for proposal in Proposal.objects.for_organisation(run.organisation).filter(
            run=run, requirement__key=ART2
        )
    ]
    client.post(
        reverse("matching:reject-remaining", args=[run.public_id, ART2]),
        {"shown": art2_ids, "confirm": "on"},
    )
    reviewed = overview(client, run)

    assert (status_of(proposed, ART1), status_of(proposed, ART2)) == (
        "evidence_proposed",
        "evidence_proposed",
    )
    assert (status_of(reviewed, ART1), status_of(reviewed, ART2)) == (
        "evidence_accepted",
        "no_evidence_found",
    )
    accepted_row = row_of(reviewed, ART1)
    document_page = reverse("documents:detail", args=[inventory.passage.document.public_id])
    assert INVENTORY in accepted_row
    assert VISITORS not in accepted_row
    assert document_page in accepted_row
    assert "Relation: Implements" in accepted_row
    assert "None accepted" in row_of(reviewed, ART2)
    assert INVENTORY in client.get(document_page).content.decode()


@pytest.mark.usefixtures("committed_db", "fake_models_without_rerank")
def test_only_a_proposal_a_person_accepted_counts(client: Client) -> None:
    run, _ = ranked_run(client)
    inventory = proposal_of(run, ART1, INVENTORY)
    visitors = proposal_of(run, ART1, VISITORS)

    decide(client, run, visitors, verdict="rejected")
    rejected = overview(client, run)
    decide(client, run, inventory, verdict="accepted")
    in_general = overview(client, run)
    decide(client, run, inventory, verdict="reset")
    reset = overview(client, run)

    assert status_of(rejected, ART1) == "evidence_proposed"
    assert VISITORS not in row_of(rejected, ART1)
    assert status_of(in_general, ART1) == "partial"
    assert INVENTORY in row_of(in_general, ART1)
    assert status_of(reset, ART1) == "evidence_proposed"
    assert INVENTORY not in row_of(reset, ART1)
