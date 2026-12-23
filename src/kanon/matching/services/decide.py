"""`decide`: a reviewer accepts, rejects or resets one proposal; and
the one action over several, rejecting the proposals of a requirement still undecided.

Only a person's acceptance makes a proposal evidence (docs/ARCHITECTURE.md constraint 2), so nothing
here accepts more than the one proposal it is given: there is no "accept all". Each decision is a
new row and an audit event; the proposal's state is its latest decision.
"""

from collections.abc import Collection, Sequence

from django.db import transaction

from kanon.accounts.models import User
from kanon.accounts.permissions import Capability
from kanon.accounts.services import require_capability
from kanon.audit import actions
from kanon.audit import services as audit
from kanon.catalogue.models import EvidenceExample, Requirement
from kanon.matching.errors import EvidenceExampleMismatchError, NoteTooLongError, RunNotReadyError
from kanon.matching.models import (
    NOTE_MAX_LENGTH,
    AssessmentRun,
    Decision,
    Proposal,
    ReviewVerdict,
    RunState,
)
from kanon.matching.selectors import proposals_under_review


def decide(
    proposal: Proposal,
    verdict: ReviewVerdict,
    evidence_examples: Sequence[EvidenceExample],
    note: str,
    reviewer: User,
) -> Decision:
    """Record the reviewer's verdict on the proposal, with the evidence examples it covers
    when it is an acceptance (none is evidence for the requirement in general) and an optional
    note.

    Refused unless the reviewer may decide in the proposal's organisation, the run is ready,
    the examples are the requirement's and come with an acceptance, and the note is within
    `NOTE_MAX_LENGTH`."""
    require_capability(reviewer, proposal.organisation, Capability.DECIDE)
    if evidence_examples and verdict != ReviewVerdict.ACCEPTED:
        raise EvidenceExampleMismatchError
    if any(example.requirement_id != proposal.requirement_id for example in evidence_examples):
        raise EvidenceExampleMismatchError
    with transaction.atomic():
        lock_ready_run(proposal.run)
        return _record(proposal, verdict, evidence_examples, note, reviewer)


def reject_remaining(
    run: AssessmentRun,
    requirement: Requirement,
    shown: Collection[int],
    note: str,
    reviewer: User,
) -> list[Decision]:
    """Reject each proposal of the requirement in the run that is among `shown` (the ids of
    the undecided proposals the reviewer was shown and confirmed) and is still undecided. A
    proposal added or decided since is left as it is: the action covers only what the person
    saw (docs/ARCHITECTURE.md constraint 2)."""
    require_capability(reviewer, run.organisation, Capability.DECIDE)
    with transaction.atomic():
        lock_ready_run(run)
        return [
            _record(review.proposal, ReviewVerdict.REJECTED, [], note, reviewer)
            for review in proposals_under_review(run, requirement)
            if review.proposal.pk in shown and review.verdict is None
        ]


def _record(
    proposal: Proposal,
    verdict: ReviewVerdict,
    evidence_examples: Sequence[EvidenceExample],
    note: str,
    reviewer: User,
) -> Decision:
    if len(note) > NOTE_MAX_LENGTH:
        raise NoteTooLongError(NOTE_MAX_LENGTH)
    decision = Decision.objects.create(
        organisation=proposal.organisation,
        proposal=proposal,
        verdict=verdict,
        note=note,
        reviewer=reviewer,
    )
    decision.evidence_examples.set(evidence_examples)
    audit.record(
        reviewer,
        actions.PROPOSAL_DECIDED,
        decision,
        {
            "proposal_id": proposal.pk,
            "run_id": proposal.run_id,
            "requirement_id": proposal.requirement_id,
            "verdict": verdict.value,
            "evidence_example_ids": sorted(example.pk for example in evidence_examples),
        },
        proposal.organisation,
    )
    return decision


def lock_ready_run(run: AssessmentRun) -> AssessmentRun:
    """Lock the run until the end of the transaction and refuse unless it is ready: what every
    review action, deciding and adding by hand, takes first.

    Ranking a run again takes the same lock and moves the run out of `ready` before it
    replaces any proposal (`services.assess`), so a review action and a new ranking never
    interleave. Call inside `transaction.atomic`."""
    locked = run.locked()
    if locked.state != RunState.READY:
        raise RunNotReadyError
    return locked
