"""Evaluation runs: rank a frozen gold set's documents and measure the ranking against its
labels.

The ranking is made by `kanon.matching.services.rank`, which assessment runs use too, with the
parameters a new assessment run would get and the space's present floor score. So the figures
describe what an assessment run of the same documents would propose. No Member State is chosen: a
gold set names a catalogue version and no national layer, so the queries are each requirement's
text and its evidence examples.

The candidate floor scores are weighed on the same retrieval before any floor is applied: a floor
already set would hide what a lower one gives back.
"""

from collections.abc import Iterable
from typing import Final

from django.db import transaction
from django.utils.translation import gettext as _
from procrastinate.contrib.django import app

from kanon import __version__
from kanon.accounts.models import User
from kanon.accounts.permissions import Capability
from kanon.audit import actions
from kanon.audit import services as audit
from kanon.evaluation.errors import (
    DocumentReadAgainError,
    DocumentsChangedError,
    EvaluationError,
    EvaluationRunNotFoundError,
    GoldSetOpenError,
    NoDocumentLeftError,
    NotEvaluationOrganisationError,
)
from kanon.evaluation.metrics import Rankings, calibration, figures, figures_by_language
from kanon.evaluation.models import EvaluationRun, GoldSet, GoldSetDocument
from kanon.evaluation.selectors import gold_documents, gold_pairs, labellers_of
from kanon.evaluation.services.access import require_evaluation
from kanon.matching.errors import DocumentNotEmbeddedError, NoEmbeddingModelError, shown_reason
from kanon.matching.models import EmbeddingSpace, RunState
from kanon.matching.parameters import RunParameters
from kanon.matching.selectors import fully_embedded
from kanon.matching.services.embed import embed_catalogue
from kanon.matching.services.rank import (
    Ordering,
    RankingInputs,
    active_ordering,
    keep_best,
    retrieve,
)
from kanon.matching.spaces import current_space
from kanon_catalogue import wire

# The name the worker knows the job by; `kanon.evaluation.tasks` registers it. A stored job
# carries its name, so it is not renamed while jobs may be queued.
EVALUATE_TASK: Final = "evaluation.evaluate"


def start_evaluation(gold_set: GoldSet, actor: User) -> EvaluationRun:
    """Create an evaluation run of the gold set in the current embedding space and queue its job
    in the same transaction.

    Refused unless the actor may start runs in the evaluation organisation, the set is frozen, an
    embedding model is active, and the space holds every passage the labellers read of the
    documents that are left."""
    organisation = gold_set.organisation
    require_evaluation(actor, organisation, Capability.RUN_ASSESSMENT)
    if not gold_set.is_frozen:
        raise GoldSetOpenError
    space = current_space()
    if space is None:
        raise NoEmbeddingModelError
    documents = _documents_left(gold_set)
    for document in documents:
        _require_in_space(document, space)
    with transaction.atomic():
        run = EvaluationRun.objects.create(
            organisation=organisation,
            gold_set=gold_set,
            space=space,
            parameters=RunParameters().as_json(),
            started_by=actor,
        )
        audit.record(
            actor,
            actions.EVALUATION_RUN_CREATED,
            run,
            {"gold_set_id": gold_set.pk, "space_id": space.pk},
            organisation,
        )
        app.configure_task(
            EVALUATE_TASK, allow_unknown=False, lock=f"{EVALUATE_TASK}:{run.pk}"
        ).defer(run_id=run.pk, organisation_id=organisation.pk)
    return run


def evaluate(run_id: int, organisation_id: int) -> None:
    """Rank the gold set's documents, measure the ranking, and set the run `ready`.

    A run that is ready already stays as it is: its figures are a record of what was measured,
    and a job taken up twice measures once. Both ids are resolved again: a run that is not the
    named organisation's is refused with `EvaluationRunNotFoundError` and nothing changes. So is
    one whose organisation has stopped being an evaluation organisation since the start."""
    with transaction.atomic():
        run = _unfinished(run_id, organisation_id)
        if run is None:
            return
        if not run.organisation.is_evaluation:
            raise NotEvaluationOrganisationError
        run.state = RunState.RUNNING
        run.failure_reason = ""
        run.save(update_fields=["state", "failure_reason"])
    gold_set = run.gold_set
    embed_catalogue(gold_set.catalogue_version_id, run.space_id)
    documents = _documents_left(gold_set)
    floor_score = run.space.floor_score
    ordering = active_ordering(run.organisation, RunParameters.from_json(run.parameters))
    metrics = _measure(run, documents, ordering, floor_score)
    with transaction.atomic():
        # Read again: a job taken for dead may have been run a second time meanwhile.
        run = _unfinished(run_id, organisation_id)
        if run is None:
            return
        # The labels are frozen but for those a deleted document took with it.
        if _ids(gold_documents(gold_set)) != _ids(documents):
            raise DocumentsChangedError
        answered_by = ordering.answered_by
        if answered_by is not None:
            run.rerank_model_name = answered_by.profile.model_name
            run.rerank_model_name_source = answered_by.model_name_source
        run.floor_score = floor_score
        run.kanon_version = __version__
        run.metrics = metrics.model_dump(mode="json")
        run.failure_reason = ""
        run.state = RunState.READY
        run.save()


def record_evaluation_failure(run_id: int, organisation_id: int, reason: str) -> None:
    """Mark the run `failed`, with `reason`, which its page shows. A run that is ready stays so:
    its figures are stored, and only its job did not end."""
    EvaluationRun.objects.for_organisation_id(organisation_id).filter(pk=run_id).exclude(
        state=RunState.READY
    ).update(state=RunState.FAILED, failure_reason=reason)


def evaluation_failure_reason(error: Exception) -> str:
    """The reason a person is shown for an evaluation stopped by `error`."""
    if isinstance(error, EvaluationError):
        return str(error)
    return shown_reason(
        error,
        _(
            "Kanon could not complete this evaluation because of a fault in Kanon itself. Start "
            "another one; if it fails again, ask your administrator, who can find the details in "
            "the worker's log."
        ),
    )


def _documents_left(gold_set: GoldSet) -> list[GoldSetDocument]:
    documents = list(gold_documents(gold_set))
    if not documents:
        raise NoDocumentLeftError
    return documents


def _require_in_space(chosen: GoldSetDocument, space: EmbeddingSpace) -> None:
    """Refuse a document whose labelled passages the space does not hold: the ranking could not
    find them, and the figures would blame it for that."""
    document = chosen.document
    if chosen.generation != space.generation_for(document.media_type):
        raise DocumentReadAgainError(document.title)
    if not fully_embedded(document, space):
        raise DocumentNotEmbeddedError(document.title)


def _unfinished(run_id: int, organisation_id: int) -> EvaluationRun | None:
    """The run, locked until the end of the transaction; None when it is ready already."""
    run = (
        EvaluationRun.objects.for_organisation_id(organisation_id)
        .select_for_update(of=("self",))
        .select_related("organisation", "gold_set__catalogue_version", "space")
        .filter(pk=run_id)
        .first()
    )
    if run is None:
        raise EvaluationRunNotFoundError(run_id, organisation_id)
    return None if run.state == RunState.READY else run


def _ids(documents: Iterable[GoldSetDocument]) -> set[int]:
    return {document.document_id for document in documents}


def _measure(
    run: EvaluationRun,
    documents: list[GoldSetDocument],
    ordering: Ordering,
    floor_score: float | None,
) -> wire.EvaluationMetrics:
    """Rank the documents for each requirement, under the floor score, and compare the rankings
    with the gold pairs."""
    gold_set = run.gold_set
    parameters = RunParameters.from_json(run.parameters)
    inputs = RankingInputs(
        organisation=run.organisation,
        catalogue_version=gold_set.catalogue_version,
        space=run.space,
        document_ids=sorted(_ids(documents)),
        provisions=[],
        parameters=parameters,
    )
    retrieved: dict[int, dict[int, float]] = {}
    rankings: dict[int, list[int]] = {}
    for requirement, candidates in retrieve(inputs):
        retrieved[requirement.pk] = {each.passage_id: each.similarity for each in candidates}
        rankings[requirement.pk] = [
            ranked.candidate.passage_id
            for ranked in keep_best(requirement, candidates, ordering, parameters, floor_score)
        ]
    return _metrics(gold_set, documents, rankings, retrieved)


def _metrics(
    gold_set: GoldSet,
    documents: list[GoldSetDocument],
    rankings: Rankings,
    retrieved: dict[int, dict[int, float]],
) -> wire.EvaluationMetrics:
    gold = gold_pairs(gold_set)
    languages = [each.document.language or None for each in documents]
    return wire.EvaluationMetrics(
        documents=len(documents),
        documents_deleted=gold_set.document_count - len(documents),
        requirements=len(rankings),
        labellers=len(labellers_of(gold_set)),
        overall=figures(gold, rankings),
        languages=figures_by_language(gold, rankings, languages),
        calibration=calibration(gold, retrieved),
    )
