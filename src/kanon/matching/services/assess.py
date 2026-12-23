"""`assess`: rank the passages of a run's documents for each requirement of its catalogue
version and store the best as proposals.

Proposals are derived data: the same run gives the same proposals, byte for byte, every time
(docs/ARCHITECTURE.md constraint 9), because every input is frozen on the run and every order ends
on a stable key. No proposal is evidence until a person accepts it (docs/ARCHITECTURE.md
constraint 2), and no score decides anything: models only order the candidates (docs/ARCHITECTURE.md
constraint 3).
"""

from typing import Final

from django.db import transaction
from django.utils.translation import gettext as _
from procrastinate.contrib.django import app

from kanon.catalogue.models import Requirement
from kanon.matching.errors import (
    RunHasDecisionsError,
    RunNotFoundError,
    shown_reason,
)
from kanon.matching.models import (
    AssessmentRun,
    Decision,
    Proposal,
    ProposalOrigin,
    RunDocument,
    RunState,
)
from kanon.matching.parameters import RunParameters
from kanon.matching.selectors import run_provisions
from kanon.matching.services.embed import embed_catalogue
from kanon.matching.services.rank import (
    Ranked,
    RankingInputs,
    active_ordering,
    keep_best,
    retrieve,
)

# The name the worker knows the job by; `kanon.matching.tasks` registers it. A stored job
# carries its name, so it is not renamed while jobs may be queued.
ASSESS_TASK: Final = "matching.assess"


def queue_assessment(run: AssessmentRun) -> None:
    """Queue the run's job; call inside the transaction that needs it. One job per run runs at
    a time."""
    app.configure_task(ASSESS_TASK, allow_unknown=False, lock=f"{ASSESS_TASK}:{run.pk}").defer(
        run_id=run.pk, organisation_id=run.organisation_id
    )


def assess(run_id: int, organisation_id: int) -> None:
    """Rank and store the run's proposals, and set it `ready`.

    The catalogue version is embedded in the run's space first, which stores only what is
    missing (`embed_catalogue`). For each requirement, the passages nearest to each of its
    queries are merged; when a rerank profile is active, the best are reranked; the top
    `proposals_per_requirement` are stored with their ranks, under the space's floor score
    when it has one. Re-running replaces the run's machine proposals in one transaction; a
    passage a person added and nobody has decided on stays as that person's addition, also when
    the ranking now selects it. Re-running is refused with `RunHasDecisionsError`, the run
    left as it is, once a person has decided on any of its proposals:
    create a new run instead.

    Both ids are resolved again: a run that is not the named organisation's is refused with
    `RunNotFoundError` and nothing changes."""
    with transaction.atomic():
        run = _run_of_organisation(run_id, organisation_id).locked()
        # Checked under the run's lock, which `decide` takes too, and before the run leaves
        # `ready`: a decision either committed before this check, or comes after the run is
        # `running`, which `decide` refuses. So no decision appears while proposals are replaced.
        if Decision.objects.for_organisation(run.organisation).filter(proposal__run=run).exists():
            raise RunHasDecisionsError(run.pk)
        _set_state(run, RunState.RUNNING)
    embed_catalogue(run.catalogue_version_id, run.space_id)
    inputs = _inputs_of(run)
    floor_score = run.space.floor_score
    ordering = active_ordering(run.organisation, inputs.parameters)
    proposals = [
        _proposal(run, requirement, rank, ranked)
        for requirement, candidates in retrieve(inputs)
        for rank, ranked in enumerate(
            keep_best(requirement, candidates, ordering, inputs.parameters, floor_score), start=1
        )
    ]
    with transaction.atomic():
        Proposal.objects.for_organisation(run.organisation).filter(
            run=run, origin=ProposalOrigin.MACHINE
        ).delete()
        # Only manual proposals are left. A passage is proposed once per requirement in a run,
        # and the ranking's other proposals keep the ranks it gave them.
        added = set(
            Proposal.objects.for_organisation(run.organisation)
            .filter(run=run)
            .values_list("requirement_id", "passage_id")
        )
        Proposal.objects.bulk_create(
            proposal
            for proposal in proposals
            if (proposal.requirement_id, proposal.passage_id) not in added
        )
        run.floor_score = floor_score
        answered_by = ordering.answered_by
        run.rerank_model_name = None if answered_by is None else answered_by.profile.model_name
        run.rerank_model_name_source = (
            None if answered_by is None else answered_by.model_name_source
        )
        _set_state(run, RunState.READY)


def record_run_failure(run_id: int, organisation_id: int, reason: str) -> None:
    """Mark the run `failed`, with `reason`, which its page shows. A run that is ready stays so:
    its proposals are stored, and only its job did not end (`services.recover`)."""
    with transaction.atomic():
        run = (
            AssessmentRun.objects.for_organisation_id(organisation_id)
            .select_for_update()
            .filter(pk=run_id)
            .exclude(state=RunState.READY)
            .first()
        )
        if run is None:
            return
        run.failure_reason = reason
        run.state = RunState.FAILED
        run.save(update_fields=["state", "failure_reason"])


def failure_reason(error: Exception) -> str:
    """The reason a person is shown for a run stopped by `error`."""
    return shown_reason(
        error,
        _(
            "Kanon could not complete this run because of a fault in Kanon itself. Start the run "
            "again; if it fails again, ask your administrator, who can find the details in the "
            "worker's log."
        ),
    )


def _run_of_organisation(run_id: int, organisation_id: int) -> AssessmentRun:
    run = AssessmentRun.objects.for_organisation_id(organisation_id).filter(pk=run_id).first()
    if run is None:
        raise RunNotFoundError(run_id, organisation_id)
    return run


def _set_state(run: AssessmentRun, state: RunState) -> None:
    run.state = state
    run.failure_reason = ""
    run.save()


def _inputs_of(run: AssessmentRun) -> RankingInputs:
    return RankingInputs(
        organisation=run.organisation,
        catalogue_version=run.catalogue_version,
        space=run.space,
        document_ids=list(
            RunDocument.objects.for_organisation(run.organisation)
            .filter(run=run)
            .order_by("document_id")
            .values_list("document_id", flat=True)
        ),
        provisions=list(run_provisions(run)),
        parameters=RunParameters.from_json(run.parameters),
    )


def _proposal(run: AssessmentRun, requirement: Requirement, rank: int, ranked: Ranked) -> Proposal:
    candidate = ranked.candidate
    return Proposal(
        organisation=run.organisation,
        run=run,
        requirement=requirement,
        passage_id=candidate.passage_id,
        rank=rank,
        similarity=candidate.similarity,
        rerank_score=ranked.rerank_score,
        drivers=[driver.as_json() for driver in candidate.drivers],
        origin=ProposalOrigin.MACHINE,
    )
