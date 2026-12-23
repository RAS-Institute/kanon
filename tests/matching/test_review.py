"""Review of a run's proposals: a person accepts, rejects or resets each one, every decision is
a new row, and nothing but a person's acceptance makes a proposal evidence."""

import re
from collections.abc import Sequence

import pytest
from django.db import DatabaseError, connection, transaction
from django.test import Client
from django.urls import reverse

from kanon.accounts.errors import AppendOnlyError, CapabilityRequiredError
from kanon.accounts.models import User
from kanon.accounts.permissions import Role
from kanon.audit import actions
from kanon.audit.models import AuditEvent
from kanon.catalogue.models import CatalogueVersion, EvidenceExample, Requirement, VersionState
from kanon.documents.models import Document, Passage
from kanon.documents.services import ingest as ingest_service
from kanon.documents.services.delete import delete
from kanon.documents.services.ingest import ingest
from kanon.matching.errors import (
    AlreadyProposedError,
    EvidenceExampleMismatchError,
    NoteTooLongError,
    PassageNotInRunError,
    RunHasDecisionsError,
    RunNotReadyError,
)
from kanon.matching.models import (
    NOTE_MAX_LENGTH,
    AssessmentRun,
    Decision,
    Proposal,
    ProposalOrigin,
    ReviewVerdict,
    RunState,
)
from kanon.matching.selectors import proposals_under_review
from kanon.matching.services import manual
from kanon.matching.services.assess import assess
from kanon.matching.services.decide import decide, reject_remaining
from kanon.matching.spaces import current_space
from kanon.matching.tasks import assess_job
from tests.factories import (
    logged_in_member,
    make_ready_document,
    make_run,
)
from tests.matching.test_assess import (
    INVENTORY,
    PASSWORDS,
    VISITORS,
    member_organisation,
    published_version,
    requirement,
)

ART1 = "example:art1"
FIRE_DRILL = "A fire drill is held every quarter in each building."

pytestmark = pytest.mark.usefixtures("fake_models_without_rerank")


def ranked_run(
    texts: Sequence[str] = (VISITORS, INVENTORY, PASSWORDS),
) -> tuple[AssessmentRun, User]:
    """A ready run of a new organisation's document of `texts` against the published minimal
    catalogue (imported once per test), and the organisation's owner."""
    version = CatalogueVersion.objects.filter(state=VersionState.PUBLISHED).first()
    version = version or published_version()
    organisation, owner = member_organisation()
    document = make_ready_document(organisation, owner, texts)
    run = make_run(owner, version, [document])
    assess(run.pk, organisation.pk)
    run.refresh_from_db()
    assert run.state == RunState.READY
    return run, owner


def art1(run: AssessmentRun) -> Requirement:
    return requirement(run.catalogue_version, ART1)


def proposals_of(run: AssessmentRun, key: str = ART1) -> list[Proposal]:
    return [
        review.proposal
        for review in proposals_under_review(run, requirement(run.catalogue_version, key))
    ]


def proposal_of(run: AssessmentRun, text: str) -> Proposal:
    (found,) = [proposal for proposal in proposals_of(run) if proposal.passage.text == text]
    return found


def examples_of(version: CatalogueVersion, key: str) -> list[EvidenceExample]:
    return list(EvidenceExample.objects.filter(requirement=requirement(version, key)))


def decisions_on(proposal: Proposal) -> list[Decision]:
    return list(Decision.objects.for_organisation(proposal.organisation).filter(proposal=proposal))


def state_of(run: AssessmentRun, proposal: Proposal) -> ReviewVerdict | None:
    reviews = proposals_under_review(run, proposal.requirement)
    (review,) = [review for review in reviews if review.proposal.pk == proposal.pk]
    return review.verdict


def decide_url(run: AssessmentRun, proposal: Proposal) -> str:
    return reverse("matching:decide", args=[run.public_id, proposal.pk])


def requirement_url(run: AssessmentRun, name: str = "requirement") -> str:
    return reverse(f"matching:{name}", args=[run.public_id, ART1])


# Deciding


@pytest.mark.django_db
def test_every_decision_is_a_new_row_with_reviewer_and_time_and_the_latest_is_the_state() -> None:
    run, owner = ranked_run()
    proposal = proposal_of(run, INVENTORY)

    first = decide(proposal, ReviewVerdict.ACCEPTED, [], "", owner)
    second = decide(proposal, ReviewVerdict.REJECTED, [], "Not about systems.", owner)

    history = decisions_on(proposal)
    assert [decision.pk for decision in history] == [first.pk, second.pk]
    assert [decision.verdict for decision in history] == ["accepted", "rejected"]
    assert all(decision.reviewer == owner and decision.created_at for decision in history)
    assert state_of(run, proposal) == ReviewVerdict.REJECTED
    events = AuditEvent.objects.filter(
        action=actions.PROPOSAL_DECIDED, target_type="matching.decision"
    )
    assert [event.data["verdict"] for event in events.order_by("id")] == ["accepted", "rejected"]


@pytest.mark.django_db
def test_reset_returns_the_proposal_to_undecided() -> None:
    run, owner = ranked_run()
    proposal = proposal_of(run, INVENTORY)
    decide(proposal, ReviewVerdict.ACCEPTED, [], "", owner)

    decide(proposal, ReviewVerdict.RESET, [], "", owner)

    assert state_of(run, proposal) is None
    assert len(decisions_on(proposal)) == 2


@pytest.mark.django_db
def test_an_acceptance_records_the_evidence_examples_ticked() -> None:
    run, owner = ranked_run()
    proposal = proposal_of(run, INVENTORY)
    examples = examples_of(run.catalogue_version, ART1)

    decision = decide(proposal, ReviewVerdict.ACCEPTED, examples, "", owner)

    assert list(decision.evidence_examples.all()) == examples


@pytest.mark.django_db
def test_examples_of_another_requirement_or_with_a_rejection_are_refused() -> None:
    run, owner = ranked_run()
    proposal = proposal_of(run, INVENTORY)
    art2_proposal = proposals_of(run, "example:art2")[0]
    art1_examples = examples_of(run.catalogue_version, ART1)

    with pytest.raises(EvidenceExampleMismatchError):
        decide(art2_proposal, ReviewVerdict.ACCEPTED, art1_examples, "", owner)
    with pytest.raises(EvidenceExampleMismatchError):
        decide(proposal, ReviewVerdict.REJECTED, art1_examples, "", owner)
    assert decisions_on(proposal) == decisions_on(art2_proposal) == []


@pytest.mark.django_db
def test_a_viewer_cannot_decide(client: Client) -> None:
    run, _ = ranked_run()
    proposal = proposal_of(run, INVENTORY)
    viewer = logged_in_member(client, run.organisation, Role.VIEWER)

    with pytest.raises(CapabilityRequiredError):
        decide(proposal, ReviewVerdict.ACCEPTED, [], "", viewer)
    response = client.post(decide_url(run, proposal), {"verdict": "accepted"})

    assert response.status_code == 403
    assert decisions_on(proposal) == []
    page = client.get(requirement_url(run)).content.decode()
    assert decide_url(run, proposal) not in page


@pytest.mark.django_db
def test_a_proposal_of_a_run_that_is_not_ready_cannot_be_decided() -> None:
    run, owner = ranked_run()
    proposal = proposal_of(run, INVENTORY)
    AssessmentRun.objects.for_organisation(run.organisation).filter(pk=run.pk).update(
        state=RunState.RUNNING
    )

    with pytest.raises(RunNotReadyError):
        decide(proposal, ReviewVerdict.ACCEPTED, [], "", owner)


@pytest.mark.django_db
def test_a_decision_row_is_never_changed_nor_deleted_while_its_proposal_exists() -> None:
    run, owner = ranked_run()
    proposal = proposal_of(run, INVENTORY)
    decision = decide(proposal, ReviewVerdict.ACCEPTED, [], "", owner)

    with pytest.raises(AppendOnlyError):
        decision.save()
    with pytest.raises(AppendOnlyError):
        decision.delete()
    rows = Decision.objects.for_organisation(run.organisation).filter(pk=decision.pk)
    with pytest.raises(DatabaseError, match="append-only"), transaction.atomic():
        rows.update(note="rewritten")
    with pytest.raises(DatabaseError, match="append-only"), transaction.atomic():
        rows.delete()
        with connection.cursor() as cursor:
            cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")


@pytest.mark.django_db
def test_deleting_a_document_deletes_its_proposals_and_their_decisions() -> None:
    run, owner = ranked_run()
    proposal = proposal_of(run, INVENTORY)
    decide(proposal, ReviewVerdict.ACCEPTED, [], "", owner)
    document = proposal.passage.document

    delete(document, owner)
    with connection.cursor() as cursor:
        cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")

    assert not Decision.objects.for_organisation(run.organisation).exists()
    assert not Proposal.objects.for_organisation(run.organisation).exists()


# Rejecting the remaining proposals


@pytest.mark.django_db
def test_reject_remaining_rejects_only_the_undecided_proposals_shown() -> None:
    run, owner = ranked_run()
    accepted, *rest = proposals_of(run)
    decide(accepted, ReviewVerdict.ACCEPTED, [], "", owner)
    shown, not_shown = rest[0], rest[1]

    rejected = reject_remaining(run, art1(run), {accepted.pk, shown.pk}, "", owner)

    assert [decision.proposal_id for decision in rejected] == [shown.pk]
    assert state_of(run, accepted) == ReviewVerdict.ACCEPTED
    assert state_of(run, shown) == ReviewVerdict.REJECTED
    assert state_of(run, not_shown) is None


@pytest.mark.django_db
def test_reject_remaining_through_the_page_needs_the_confirmation(client: Client) -> None:
    run, _ = ranked_run()
    logged_in_member(client, run.organisation, Role.REVIEWER)
    ids = [str(proposal.pk) for proposal in proposals_of(run)]
    url = requirement_url(run, "reject-remaining")

    client.post(url, {"shown": ids})
    unconfirmed = [state_of(run, proposal) for proposal in proposals_of(run)]
    client.post(url, {"shown": ids, "confirm": "on"})

    assert unconfirmed == [None, None, None]
    assert [state_of(run, proposal) for proposal in proposals_of(run)] == [
        ReviewVerdict.REJECTED
    ] * 3


@pytest.mark.django_db
def test_no_route_accepts_more_than_one_proposal_per_request(client: Client) -> None:
    run, _ = ranked_run()
    logged_in_member(client, run.organisation, Role.REVIEWER)
    proposals = proposals_of(run)
    ids = [str(proposal.pk) for proposal in proposals]
    everything = {
        "verdict": "accepted",
        "shown": ids,
        "proposal": ids,
        "passage": [str(proposal.passage_id) for proposal in proposals],
        "confirm": "on",
    }
    routes = [
        decide_url(run, proposals[0]),
        requirement_url(run, "reject-remaining"),
        requirement_url(run, "add-passage"),
    ]

    accepted_after_each = []
    for url in routes:
        client.post(url, everything)
        accepted_after_each.append(
            Decision.objects.for_organisation(run.organisation)
            .filter(verdict=ReviewVerdict.ACCEPTED)
            .count()
        )

    assert accepted_after_each == [1, 1, 1]


# The note


@pytest.mark.django_db
def test_a_note_over_the_limit_is_refused_by_the_service_and_the_database() -> None:
    run, owner = ranked_run()
    proposal = proposal_of(run, INVENTORY)
    shown = {each.pk for each in proposals_of(run)}
    longest, too_long = "n" * NOTE_MAX_LENGTH, "n" * (NOTE_MAX_LENGTH + 1)

    with pytest.raises(NoteTooLongError):
        decide(proposal, ReviewVerdict.ACCEPTED, [], too_long, owner)
    with pytest.raises(NoteTooLongError):
        reject_remaining(run, proposal.requirement, shown, too_long, owner)
    with pytest.raises(DatabaseError, match="matching_decision_note_length"), transaction.atomic():
        Decision.objects.create(
            organisation=run.organisation,
            proposal=proposal,
            verdict=ReviewVerdict.ACCEPTED,
            note=too_long,
            reviewer=owner,
        )

    assert not Decision.objects.for_organisation(run.organisation).exists()
    assert decide(proposal, ReviewVerdict.ACCEPTED, [], longest, owner).note == longest


@pytest.mark.django_db
def test_both_review_forms_refuse_a_note_over_the_limit(client: Client) -> None:
    run, _ = ranked_run()
    logged_in_member(client, run.organisation, Role.REVIEWER)
    proposal = proposal_of(run, INVENTORY)
    too_long = "n" * (NOTE_MAX_LENGTH + 1)
    reject_url = reverse("matching:reject-remaining", args=[run.public_id, ART1])

    decided = client.post(
        decide_url(run, proposal), {"verdict": "accepted", "note": too_long}, follow=True
    )
    rejected = client.post(
        reject_url, {"shown": [proposal.pk], "confirm": "on", "note": too_long}, follow=True
    )

    for response in (decided, rejected):
        # The form's own words: the service refuses the note too, without counting it.
        assert "at most 2000 characters (it has 2001)" in response.content.decode()
    assert not Decision.objects.for_organisation(run.organisation).exists()


# Adding a passage by hand


def run_proposing_nothing(texts: Sequence[str]) -> tuple[AssessmentRun, User]:
    """A ready run whose ranking proposed nothing: the space's floor is above every score."""
    space = current_space()
    assert space is not None
    space.floor_score = 1.1
    space.save()
    return ranked_run(texts)


@pytest.mark.django_db
def test_a_reviewer_adds_a_passage_the_ranking_missed_and_then_decides_on_it(
    client: Client,
) -> None:
    run, _ = run_proposing_nothing([VISITORS, FIRE_DRILL])
    reviewer = logged_in_member(client, run.organisation, Role.REVIEWER)
    assert proposals_of(run) == []

    page = client.get(requirement_url(run), {"words": '"fire drill"'}).content.decode()
    (passage,) = Passage.objects.for_organisation(run.organisation).filter(text=FIRE_DRILL)
    assert FIRE_DRILL in page
    client.post(requirement_url(run, "add-passage"), {"passage": passage.pk})

    (added,) = proposals_of(run)
    assert (added.passage, added.origin, added.similarity, added.drivers, added.rank) == (
        passage,
        ProposalOrigin.MANUAL,
        None,
        [],
        1,
    )
    assert state_of(run, added) is None
    decide(added, ReviewVerdict.ACCEPTED, [], "", reviewer)
    assert state_of(run, added) == ReviewVerdict.ACCEPTED
    assert AuditEvent.objects.filter(action=actions.PROPOSAL_ADDED).count() == 1


@pytest.mark.django_db
def test_the_search_finds_only_the_runs_own_passages() -> None:
    run, owner = run_proposing_nothing([VISITORS])
    other_run, _ = run_proposing_nothing([FIRE_DRILL])
    (theirs,) = Passage.objects.for_organisation(other_run.organisation).filter(text=FIRE_DRILL)

    with pytest.raises(PassageNotInRunError):
        manual.add(run, art1(run), theirs, owner)
    assert proposals_of(run) == []


@pytest.mark.django_db
def test_a_passage_already_proposed_is_not_added_again() -> None:
    run, owner = ranked_run()
    proposal = proposal_of(run, INVENTORY)

    with pytest.raises(AlreadyProposedError):
        manual.add(run, art1(run), proposal.passage, owner)


@pytest.mark.django_db
def test_ranking_again_keeps_an_undecided_manual_proposal_the_ranking_also_selects() -> None:
    run, owner = run_proposing_nothing([VISITORS, INVENTORY, PASSWORDS])
    (passage,) = Passage.objects.for_organisation(run.organisation).filter(text=INVENTORY)
    added = manual.add(run, art1(run), passage, owner)
    run.space.floor_score = None
    run.space.save()

    for _ in range(2):
        assess_job(run.pk, run.organisation_id)

        run.refresh_from_db()
        proposals = proposals_of(run)
        assert (run.state, run.failure_reason) == (RunState.READY, "")
        assert sorted(each.passage.text for each in proposals) == sorted(
            [VISITORS, INVENTORY, PASSWORDS]
        )
        assert [each.pk for each in proposals if each.origin == ProposalOrigin.MANUAL] == [added.pk]
        assert state_of(run, added) is None
        # The ranking puts that passage first for art1, and still proposes it for art2.
        assert {each.rank for each in proposals if each.pk != added.pk} == {2, 3}
        assert len(proposals_of(run, "example:art2")) == 3


# Pages


@pytest.mark.django_db
def test_the_run_page_lists_each_requirement_with_its_progress(client: Client) -> None:
    run, owner = ranked_run()
    decide(proposal_of(run, INVENTORY), ReviewVerdict.ACCEPTED, [], "", owner)
    logged_in_member(client, run.organisation, Role.VIEWER)

    page = client.get(reverse("matching:run", args=[run.public_id])).content.decode()

    assert page.index(ART1) < page.index("example:art2")
    assert "<td>1 / 3</td>" in page
    assert "<td>0 / 3</td>" in page
    assert run.name in client.get(reverse("matching:runs")).content.decode()


@pytest.mark.django_db
def test_the_requirement_page_shows_the_passage_in_context_and_the_checklist_ticked(
    client: Client,
) -> None:
    run, _ = ranked_run()
    logged_in_member(client, run.organisation, Role.REVIEWER)
    proposal = proposal_of(run, INVENTORY)
    (example,) = examples_of(run.catalogue_version, ART1)

    page = client.get(requirement_url(run), {"proposal": proposal.pk}).content.decode()

    assert page.index(VISITORS) < page.index(INVENTORY) < page.index(PASSWORDS)
    assert art1(run).text in page
    assert example.text in page
    assert f'value="{example.pk}" id="accept-evidence_examples_0" checked' in page
    assert reverse("documents:detail", args=[proposal.passage.document.public_id]) in page


@pytest.mark.django_db
def test_only_an_accepted_proposal_marks_its_evidence_example_on_the_checklist(
    client: Client,
) -> None:
    run, owner = ranked_run()
    logged_in_member(client, run.organisation, Role.VIEWER)
    proposal = proposal_of(run, INVENTORY)
    examples = examples_of(run.catalogue_version, ART1)

    def marked() -> bool:
        return "Accepted evidence" in client.get(requirement_url(run)).content.decode()

    before = marked()
    decide(proposal, ReviewVerdict.ACCEPTED, examples, "", owner)
    accepted = marked()
    decide(proposal, ReviewVerdict.RESET, [], "", owner)
    reset = marked()
    decide(proposal, ReviewVerdict.REJECTED, [], "", owner)

    assert (before, accepted, reset, marked()) == (False, True, False, False)


@pytest.mark.django_db
def test_the_page_works_with_htmx_headers_and_without(client: Client) -> None:
    run, _ = ranked_run()
    logged_in_member(client, run.organisation, Role.REVIEWER)
    first, second, _third = proposals_of(run)

    plain = client.post(decide_url(run, first), {"verdict": "rejected"})
    with_htmx = client.post(
        decide_url(run, second), {"verdict": "rejected"}, headers={"HX-Request": "true"}
    )
    fragment = client.get(requirement_url(run, "review"), headers={"HX-Request": "true"})
    whole = client.get(requirement_url(run))

    assert plain.status_code == 302
    assert plain["Location"] == f"{requirement_url(run)}?proposal={second.pk}"
    assert with_htmx.status_code == 200
    body = with_htmx.content.decode()
    assert 'id="review"' in body
    assert "<html" not in body
    assert "Recorded your decision." in body
    assert [state_of(run, proposal) for proposal in (first, second)] == [ReviewVerdict.REJECTED] * 2
    assert "<html" not in fragment.content.decode()
    assert "<html" in whole.content.decode()


SEVEN_TEXTS = (
    INVENTORY,
    VISITORS,
    PASSWORDS,
    FIRE_DRILL,
    "Laptops are encrypted before they are handed out.",
    "Suppliers sign a confidentiality agreement.",
    "Backups are restored once a year as a test.",
)


def section(page: str, start: str, end: str) -> str:
    begin = page.index(start)
    return page[begin : page.index(end, begin)]


def listed_ids(page: str) -> set[int]:
    """The proposals the page's list links to."""
    listed = section(page, '<ol class="proposals">', "</ol>")
    return {int(found) for found in re.findall(r"\?proposal=(\d+)", listed)}


@pytest.mark.django_db
def test_the_list_shows_the_first_display_top_proposals_and_the_rest_behind_show_more(
    client: Client,
) -> None:
    run, _ = ranked_run(SEVEN_TEXTS)
    logged_in_member(client, run.organisation, Role.REVIEWER)
    ranked = [proposal.pk for proposal in proposals_of(run)]

    cut = client.get(requirement_url(run)).content.decode()
    whole = client.get(f"{requirement_url(run)}?proposal={ranked[0]}&all=1").content.decode()

    assert len(ranked) == 7
    assert listed_ids(cut) == set(ranked[:5])
    assert "Show 2 more proposals" in cut
    assert f"?proposal={ranked[0]}&amp;all=1" in cut
    assert listed_ids(whole) == set(ranked)
    assert "more proposal" not in whole


@pytest.mark.django_db
def test_moving_past_the_cut_lists_the_proposal_chosen(client: Client) -> None:
    run, _ = ranked_run(SEVEN_TEXTS)
    logged_in_member(client, run.organisation, Role.REVIEWER)
    ranked = [proposal.pk for proposal in proposals_of(run)]

    sixth = client.get(f"{requirement_url(run)}?proposal={ranked[5]}").content.decode()

    assert listed_ids(sixth) == set(ranked[:6])
    assert "Show 1 more proposal" in sixth
    navigation = section(sixth, '<nav aria-label="Proposals"', "</nav>")
    assert f"?proposal={ranked[6]}" in navigation
    assert 'data-key-action="next"' in navigation


@pytest.mark.django_db
def test_rejecting_the_remaining_covers_only_the_proposals_listed(client: Client) -> None:
    run, _ = ranked_run(SEVEN_TEXTS)
    logged_in_member(client, run.organisation, Role.REVIEWER)
    ranked = proposals_of(run)
    page = client.get(requirement_url(run)).content.decode()
    shown = [int(value) for value in re.findall(r'name="shown" value="(\d+)"', page)]

    client.post(requirement_url(run, "reject-remaining"), {"shown": shown, "confirm": "on"})

    assert "Reject the 5 undecided proposals" in page
    assert shown == [proposal.pk for proposal in ranked[:5]]
    states = [state_of(run, proposal) for proposal in ranked]
    assert states == [ReviewVerdict.REJECTED] * 5 + [None, None]


@pytest.mark.django_db
def test_a_decision_on_a_whole_list_keeps_it_whole(client: Client) -> None:
    run, _ = ranked_run(SEVEN_TEXTS)
    logged_in_member(client, run.organisation, Role.REVIEWER)
    first = proposals_of(run)[0]

    plain = client.post(decide_url(run, first), {"verdict": "rejected", "all": "1"})
    with_htmx = client.post(
        decide_url(run, first), {"verdict": "reset", "all": "1"}, headers={"HX-Request": "true"}
    )

    assert plain["Location"].endswith("&all=1")
    assert listed_ids(with_htmx.content.decode()) == {proposal.pk for proposal in proposals_of(run)}


@pytest.mark.django_db
def test_an_acceptance_through_htmx_also_refreshes_the_checklist(client: Client) -> None:
    run, _ = ranked_run()
    logged_in_member(client, run.organisation, Role.REVIEWER)
    proposal = proposal_of(run, INVENTORY)
    (example,) = examples_of(run.catalogue_version, ART1)

    response = client.post(
        decide_url(run, proposal),
        {"verdict": "accepted", "evidence_examples": [example.pk]},
        headers={"HX-Request": "true"},
    )

    body = response.content.decode()
    start = body.index('<div id="evidence-checklist" hx-swap-oob="true">')
    checklist = body[start : body.index("</div>", start)]
    assert "Accepted evidence" in checklist
    assert example.text in checklist


# Decisions outlive a new reading of the document, and stop a run from being ranked again


def decided_inventory(run: AssessmentRun, owner: User) -> tuple[Proposal, Decision, Document]:
    proposal = proposal_of(run, INVENTORY)
    decision = decide(proposal, ReviewVerdict.ACCEPTED, [], "", owner)
    return proposal, decision, proposal.passage.document


@pytest.mark.django_db
def test_reading_a_document_again_under_a_new_chunker_version_keeps_decided_proposals(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    run, owner = ranked_run()
    proposal, decision, document = decided_inventory(run, owner)
    monkeypatch.setattr(ingest_service, "CHUNKER_VERSION", "next")

    ingest(document.pk, document.organisation_id)

    document.refresh_from_db()
    assert document.chunker_version == "next"
    assert proposal_of(run, INVENTORY).pk == proposal.pk
    assert [each.pk for each in decisions_on(proposal)] == [decision.pk]
    assert state_of(run, proposal) == ReviewVerdict.ACCEPTED


@pytest.mark.django_db
def test_a_failing_new_reading_of_a_document_keeps_decided_proposals(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    run, owner = ranked_run()
    proposal, decision, document = decided_inventory(run, owner)
    monkeypatch.setattr(ingest_service, "CHUNKER_VERSION", "next")
    monkeypatch.setattr(ingest_service, "PARSE_TIMEOUT_SECONDS", 0.001)

    ingest(document.pk, document.organisation_id)

    document.refresh_from_db()
    assert document.latest_reading_failed
    assert proposal_of(run, INVENTORY).pk == proposal.pk
    assert [each.pk for each in decisions_on(proposal)] == [decision.pk]


@pytest.mark.django_db
def test_a_run_with_decisions_is_not_ranked_again() -> None:
    run, owner = ranked_run()
    decided_inventory(run, owner)
    before = [proposal.pk for proposal in proposals_of(run)]

    with pytest.raises(RunHasDecisionsError):
        assess(run.pk, run.organisation_id)
    with pytest.raises(RunHasDecisionsError):
        assess_job(run.pk, run.organisation_id)

    run.refresh_from_db()
    assert (run.state, run.failure_reason) == (RunState.READY, "")
    assert [proposal.pk for proposal in proposals_of(run)] == before


# Isolation (docs/ARCHITECTURE.md section 5)


@pytest.mark.django_db
def test_a_reviewer_of_one_organisation_neither_sees_nor_decides_on_anothers_run(
    client: Client,
) -> None:
    own_run, _ = ranked_run()
    reviewer = logged_in_member(client, own_run.organisation, Role.OWNER)
    theirs, _ = ranked_run()
    proposal = proposal_of(theirs, INVENTORY)
    passage = proposal.passage

    listed = client.get(reverse("matching:runs")).content.decode()
    statuses = [
        client.get(reverse("matching:run", args=[theirs.public_id])).status_code,
        client.get(requirement_url(theirs)).status_code,
        client.get(requirement_url(theirs, "review")).status_code,
        client.post(decide_url(theirs, proposal), {"verdict": "accepted"}).status_code,
        client.post(decide_url(own_run, proposal), {"verdict": "accepted"}).status_code,
        client.post(
            requirement_url(theirs, "reject-remaining"), {"shown": [proposal.pk], "confirm": "on"}
        ).status_code,
        client.post(requirement_url(theirs, "add-passage"), {"passage": passage.pk}).status_code,
    ]
    client.post(requirement_url(own_run, "add-passage"), {"passage": passage.pk})

    assert statuses == [404] * 7
    assert str(theirs.public_id) not in listed
    assert str(own_run.public_id) in listed
    with pytest.raises(CapabilityRequiredError):
        decide(proposal, ReviewVerdict.ACCEPTED, [], "", reviewer)
    with pytest.raises(PassageNotInRunError):
        manual.add(own_run, art1(own_run), passage, reviewer)
    assert not Decision.objects.for_organisation(theirs.organisation).exists()
    assert not Decision.objects.for_organisation(own_run.organisation).exists()
    assert len(proposals_of(own_run)) == 3
