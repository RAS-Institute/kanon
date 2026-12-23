"""`add`: a reviewer attaches a passage the ranking missed.

The passage is one the reviewer found with the full-text search over the run's passages
(`selectors.search_run_passages`). It becomes a proposal like the ranking's, with origin `manual`,
no score and no drivers, ranked after the others, and is decided like any other: adding it accepts
nothing (docs/ARCHITECTURE.md constraint 2).
"""

from django.db import transaction
from django.db.models import Max

from kanon.accounts.models import User
from kanon.accounts.permissions import Capability
from kanon.accounts.services import require_capability
from kanon.audit import actions
from kanon.audit import services as audit
from kanon.catalogue.models import Requirement
from kanon.documents.models import Passage
from kanon.matching.errors import (
    AlreadyProposedError,
    PassageNotInRunError,
    RequirementNotInRunError,
)
from kanon.matching.models import AssessmentRun, Proposal, ProposalOrigin
from kanon.matching.selectors import run_passages
from kanon.matching.services.decide import lock_ready_run


def add(run: AssessmentRun, requirement: Requirement, passage: Passage, reviewer: User) -> Proposal:
    """Propose the passage for the requirement in the run, as the reviewer's addition.

    Refused unless the reviewer may decide in the run's organisation, the run is ready, the
    requirement is of the run's catalogue version, the passage is one the run reads, and it is
    not already proposed for that requirement."""
    require_capability(reviewer, run.organisation, Capability.DECIDE)
    if requirement.catalogue_version_id != run.catalogue_version_id:
        raise RequirementNotInRunError
    if not run_passages(run).filter(pk=passage.pk).exists():
        raise PassageNotInRunError
    with transaction.atomic():
        lock_ready_run(run)
        proposals = Proposal.objects.for_organisation(run.organisation).filter(
            run=run, requirement=requirement
        )
        if proposals.filter(passage=passage).exists():
            raise AlreadyProposedError
        last_rank = proposals.aggregate(last=Max("rank"))["last"] or 0
        proposal = Proposal.objects.create(
            organisation=run.organisation,
            run=run,
            requirement=requirement,
            passage=passage,
            rank=last_rank + 1,
            similarity=None,
            drivers=[],
            origin=ProposalOrigin.MANUAL,
        )
        audit.record(
            reviewer,
            actions.PROPOSAL_ADDED,
            proposal,
            {"run_id": run.pk, "requirement_id": requirement.pk, "passage_id": passage.pk},
            run.organisation,
        )
    return proposal
