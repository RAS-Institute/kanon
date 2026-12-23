"""Evaluation runs: ranked as an assessment run is, measured against the labels, and never left
unfinished without a reason."""

import json
from collections.abc import Collection

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db.models import QuerySet

from kanon.accounts.errors import CapabilityRequiredError, StaffRequiredError
from kanon.accounts.models import Organisation, User
from kanon.accounts.permissions import Role
from kanon.ai.testing import FakeModels, use_fake_models
from kanon.audit import actions
from kanon.audit.models import AuditEvent
from kanon.catalogue.models import CatalogueVersion, EvidenceExample
from kanon.documents.models import Document
from kanon.documents.services.delete import delete
from kanon.evaluation import runner
from kanon.evaluation.errors import (
    DocumentReadAgainError,
    DocumentsChangedError,
    EvaluationRunNotFoundError,
    FloorNotShownError,
    GoldSetOpenError,
    NoDocumentLeftError,
    NotEvaluationOrganisationError,
    SpaceNotCurrentError,
)
from kanon.evaluation.metrics import GoldPair, Rankings, figures
from kanon.evaluation.models import EvaluationRun, GoldLabel, GoldSet
from kanon.evaluation.runner import EVALUATE_TASK, evaluate, start_evaluation
from kanon.evaluation.selectors import gold_documents, gold_pairs, pairs_of
from kanon.evaluation.services.floor import choose_floor_score
from kanon.evaluation.services.label import freeze
from kanon.evaluation.services.transfer import export_gold_set, import_gold_set
from kanon.evaluation.tasks import evaluate_job, sweep_evaluations
from kanon.matching import spaces
from kanon.matching.errors import DocumentNotEmbeddedError, NoEmbeddingModelError
from kanon.matching.models import AssessmentRun, EmbeddingSpace, Proposal, RunState
from kanon.matching.services import rank
from kanon.matching.services.assess import assess
from kanon.matching.services.recover import MAX_ATTEMPTS
from kanon_catalogue import wire
from tests.factories import (
    embed_in_current_space,
    label_pair,
    make_frozen_gold_set,
    make_gold_set,
    make_member,
    make_membership,
    make_organisation,
    make_run,
    make_user,
    read_every_pair,
    without_rerank,
)
from tests.worker import queued_jobs, run_queued_jobs, start_on_dead_worker

# The minimal bundle's first requirement, verbatim, inside a passage of a policy.
INVENTORY = (
    "Each entity shall keep an up-to-date inventory of the network and information systems it "
    "operates, and the security team reviews it."
)
# Its evidence example, verbatim.
EXAMPLE = "a register of systems with an owner named for each system"
VISITORS = "Visitors sign the book at the front desk."
PASSWORDS = "Passwords are changed every ninety days."
ART1 = "example:art1"


def frozen_set() -> tuple[GoldSet, User]:
    """Two documents; the inventory passage of the first is marked for the first requirement."""
    return make_frozen_gold_set([[VISITORS, INVENTORY], [PASSWORDS]], {ART1: [INVENTORY]})


def evaluated(gold_set: GoldSet, owner: User) -> EvaluationRun:
    run = start_evaluation(gold_set, owner)
    evaluate(run.pk, run.organisation_id)
    run.refresh_from_db()
    return run


def imported_copy(gold_set: GoldSet, owner: User) -> GoldSet:
    """The frozen set, exported and imported again by its owner, and frozen."""
    content = SimpleUploadedFile("gold-set.json", export_gold_set(gold_set, owner))
    copy = import_gold_set(gold_set.organisation, owner, "Copy", content, [owner.email])
    freeze(copy, owner)
    copy.refresh_from_db()
    return copy


def results(run: EvaluationRun) -> wire.EvaluationMetrics:
    assert run.results is not None
    return run.results


def recall_at(run: EvaluationRun, k: int) -> float | None:
    (at,) = [each for each in results(run).overall.at if each.k == k]
    return at.recall_micro


def documents_of(gold_set: GoldSet) -> list[Document]:
    return [chosen.document for chosen in gold_documents(gold_set)]


def marked_document(gold_set: GoldSet) -> Document:
    return GoldLabel.objects.for_organisation(gold_set.organisation).get().passage.document


def set_floor(floor_score: float | None) -> None:
    EmbeddingSpace.objects.update(floor_score=floor_score)


# Ranking and measuring


@pytest.mark.django_db
@pytest.mark.parametrize("reranked", [False, True], ids=["by similarity", "reranked"])
def test_an_evaluation_ranks_as_an_assessment_run_of_the_same_documents(
    reranked: bool,  # noqa: FBT001 -- a parametrised case, not a flag a caller sets
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """More passages than a requirement gets proposals, two of them equal, and a floor. Some are
    near the evidence example and not the requirement's text, so its query changes the ranking,
    also of a reranked pool: more passages match the requirement's text than a query returns."""
    texts = [f"Policy line {n} on the inventory of systems." for n in range(24)]
    texts += [INVENTORY, INVENTORY, VISITORS]
    texts = [f"Line {n}: {EXAMPLE}." for n in range(6)] + texts
    seen: list[dict[int, list[int]]] = []

    def measured(gold: Collection[GoldPair], rankings: Rankings) -> wire.Figures:
        seen.append({requirement: list(passages) for requirement, passages in rankings.items()})
        return figures(gold, rankings)

    monkeypatch.setattr(runner, "figures", measured)
    with use_fake_models() as fakes:
        prepare_rerank(fakes, reranked=reranked)
        gold_set, owner = make_frozen_gold_set([texts[:8], texts[8:]], {ART1: [INVENTORY]})
        set_floor(0.05)
        run = evaluated(gold_set, owner)
        assessment = make_run(owner, gold_set.catalogue_version, documents_of(gold_set))
        assess(assessment.pk, assessment.organisation_id)
        assessment.refresh_from_db()
        monkeypatch.setattr(rank, "version_evidence_examples", no_examples)
        evaluated(gold_set, owner)

    assert len(seen) == 2
    ranked = {requirement: passages for requirement, passages in seen[0].items() if passages}
    assert ranked == proposed(assessment)
    assert len(ranked) > 0
    # Without this the test could not see that the examples were lost.
    assert ranked != {
        requirement: passages for requirement, passages in seen[1].items() if passages
    }
    assert (run.rerank_model_name, run.floor_score, run.parameters) == (
        assessment.rerank_model_name,
        assessment.floor_score,
        assessment.parameters,
    )
    assert (run.rerank_model_name is not None) == reranked


def no_examples(_version: CatalogueVersion) -> QuerySet[EvidenceExample]:
    return EvidenceExample.objects.none()


def prepare_rerank(fakes: FakeModels, *, reranked: bool) -> None:
    if reranked:
        fakes.reranker.scores = {VISITORS: 0.9, INVENTORY: 0.5}
    else:
        without_rerank()


def proposed(run: AssessmentRun) -> dict[int, list[int]]:
    ranking: dict[int, list[int]] = {}
    rows = Proposal.objects.for_organisation(run.organisation).filter(run=run)
    for proposal in rows.order_by("requirement_id", "rank"):
        ranking.setdefault(proposal.requirement_id, []).append(proposal.passage_id)
    return ranking


@pytest.mark.django_db
@pytest.mark.usefixtures("fake_models_without_rerank")
def test_an_evaluation_stores_its_figures_and_what_produced_them() -> None:
    gold_set, owner = frozen_set()
    Document.objects.for_organisation(gold_set.organisation).filter(
        pk=documents_of(gold_set)[0].pk
    ).update(language="en")

    run = evaluated(gold_set, owner)

    measured = results(run)
    assert (run.state, run.failure_reason) == (RunState.READY, "")
    assert (measured.documents, measured.documents_deleted) == (2, 0)
    assert (measured.overall.gold_pairs, measured.overall.requirements) == (1, 1)
    assert measured.requirements == len({pair.requirement.pk for pair in pairs_of(gold_set)})
    assert measured.labellers == 1
    assert recall_at(run, 1) == 1.0
    assert [each.language for each in measured.languages] == ["en", None]
    assert run.space.model_name == "fake-embed"
    assert (run.rerank_model_name, run.floor_score) == (None, None)
    assert run.kanon_version != ""
    event = AuditEvent.objects.get(action=actions.EVALUATION_RUN_CREATED)
    assert (event.actor, event.target_id) == (owner, str(run.pk))


@pytest.mark.django_db
@pytest.mark.usefixtures("fake_models_without_rerank")
def test_a_passage_either_labeller_marked_is_one_gold_pair() -> None:
    gold_set, owner = make_gold_set([[INVENTORY, VISITORS]])
    second = make_member(gold_set.organisation, Role.REVIEWER)
    read_every_pair(gold_set, owner)
    pair = pairs_of(gold_set)[0]
    label_pair(gold_set, pair, owner, [0])
    label_pair(gold_set, pair, second, [0, 1])
    freeze(gold_set, owner)
    gold_set.refresh_from_db()
    embed_in_current_space(documents_of(gold_set))

    run = evaluated(gold_set, owner)

    assert (results(run).overall.gold_pairs, results(run).labellers) == (2, 2)


@pytest.mark.django_db
@pytest.mark.usefixtures("fake_models_without_rerank")
def test_the_same_inputs_give_the_same_figures() -> None:
    gold_set, owner = frozen_set()

    first, second = evaluated(gold_set, owner), evaluated(gold_set, owner)

    assert json.dumps(first.metrics) == json.dumps(second.metrics)


@pytest.mark.django_db
@pytest.mark.usefixtures("fake_models_without_rerank")
def test_the_calibration_looks_past_the_floor_the_figures_are_computed_under() -> None:
    gold_set, owner = frozen_set()
    without_floor = evaluated(gold_set, owner)
    # Above every similarity, so that nothing is ranked.
    set_floor(1.5)

    under_floor = evaluated(gold_set, owner)

    assert (without_floor.floor_score, recall_at(without_floor, 5)) == (None, 1.0)
    assert (under_floor.floor_score, recall_at(under_floor, 5)) == (1.5, 0.0)
    assert results(under_floor).calibration == results(without_floor).calibration
    floors = results(under_floor).calibration.floors
    assert (floors[0].gold_pairs_cut, floors[-1].gold_pairs_cut) == (0, 1)


@pytest.mark.django_db
@pytest.mark.usefixtures("fake_models_without_rerank")
def test_an_evaluation_after_a_document_was_deleted_says_how_many_are_gone() -> None:
    gold_set, owner = frozen_set()
    delete(marked_document(gold_set), owner)

    run = evaluated(gold_set, owner)

    measured = results(run)
    assert (measured.documents, measured.documents_deleted) == (1, 1)
    assert (measured.overall.gold_pairs, recall_at(run, 5)) == (0, None)


# What cannot be evaluated


@pytest.mark.django_db
@pytest.mark.usefixtures("fake_models_without_rerank")
def test_an_open_gold_set_is_not_evaluated() -> None:
    gold_set, owner = make_gold_set([[INVENTORY]])

    with pytest.raises(GoldSetOpenError):
        start_evaluation(gold_set, owner)


@pytest.mark.django_db
@pytest.mark.usefixtures("fake_models_without_rerank")
def test_a_viewer_and_an_ordinary_organisation_may_not_start_an_evaluation() -> None:
    gold_set, owner = frozen_set()

    with pytest.raises(CapabilityRequiredError):
        start_evaluation(gold_set, make_member(gold_set.organisation, Role.VIEWER))
    gold_set.organisation.is_evaluation = False
    gold_set.organisation.save()
    with pytest.raises(NotEvaluationOrganisationError):
        start_evaluation(gold_set, owner)


@pytest.mark.django_db
def test_an_evaluation_needs_an_active_embedding_model() -> None:
    gold_set, owner = make_gold_set([[INVENTORY]])
    read_every_pair(gold_set, owner)
    freeze(gold_set, owner)
    gold_set.refresh_from_db()

    with pytest.raises(NoEmbeddingModelError):
        start_evaluation(gold_set, owner)


@pytest.mark.django_db
@pytest.mark.usefixtures("fake_models_without_rerank")
def test_a_gold_set_whose_documents_are_all_gone_or_not_embedded_is_not_evaluated() -> None:
    gold_set, owner = make_gold_set([[INVENTORY]])
    read_every_pair(gold_set, owner)
    freeze(gold_set, owner)
    gold_set.refresh_from_db()

    with pytest.raises(DocumentNotEmbeddedError):
        start_evaluation(gold_set, owner)
    delete(documents_of(gold_set)[0], owner)
    with pytest.raises(NoDocumentLeftError):
        start_evaluation(gold_set, owner)


@pytest.mark.django_db
@pytest.mark.usefixtures("fake_models_without_rerank")
def test_labels_on_an_earlier_reading_are_not_measured_in_a_newer_space(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gold_set, owner = frozen_set()
    monkeypatch.setattr(spaces, "CHUNKER_VERSION", "next")

    with pytest.raises(DocumentReadAgainError):
        start_evaluation(gold_set, owner)


# The job


@pytest.mark.django_db
@pytest.mark.usefixtures("fake_models_without_rerank")
def test_the_job_refuses_an_evaluation_of_another_organisation() -> None:
    gold_set, owner = frozen_set()
    run = start_evaluation(gold_set, owner)

    with pytest.raises(EvaluationRunNotFoundError):
        evaluate_job(run.pk, make_organisation(is_evaluation=True).pk)

    run.refresh_from_db()
    assert run.state == RunState.QUEUED


@pytest.mark.django_db
@pytest.mark.usefixtures("fake_models_without_rerank")
def test_the_job_ranks_nothing_once_the_organisation_is_no_evaluation_organisation() -> None:
    gold_set, owner = frozen_set()
    run = start_evaluation(gold_set, owner)
    Organisation.objects.filter(pk=run.organisation_id).update(is_evaluation=False)

    with pytest.raises(NotEvaluationOrganisationError):
        evaluate_job(run.pk, run.organisation_id)

    run.refresh_from_db()
    assert (run.state, run.metrics) == (RunState.FAILED, None)
    assert run.failure_reason == "This organisation is not an evaluation organisation."


@pytest.mark.django_db
def test_an_evaluation_whose_ranking_breaks_fails_with_a_reason(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def broken(*_arguments: object) -> list[float]:
        raise ZeroDivisionError

    with use_fake_models() as fakes:
        gold_set, owner = frozen_set()
        run = start_evaluation(gold_set, owner)
        monkeypatch.setattr(fakes.reranker, "rerank", broken)
        with pytest.raises(ZeroDivisionError):
            evaluate_job(run.pk, run.organisation_id)

    run.refresh_from_db()
    assert run.state == RunState.FAILED
    assert "a fault in Kanon itself" in run.failure_reason
    assert run.metrics is None


@pytest.mark.django_db
def test_a_document_deleted_during_the_evaluation_fails_it_instead_of_mixing_two_states(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with use_fake_models():
        without_rerank()
        gold_set, owner = frozen_set()
        run = start_evaluation(gold_set, owner)

        def read_before_the_deletion(of: GoldSet) -> list[GoldPair]:
            pairs = gold_pairs(of)
            delete(marked_document(of), owner)
            return pairs

        monkeypatch.setattr(runner, "gold_pairs", read_before_the_deletion)
        with pytest.raises(DocumentsChangedError):
            evaluate_job(run.pk, run.organisation_id)

    run.refresh_from_db()
    assert run.state == RunState.FAILED
    assert "was deleted during the evaluation" in run.failure_reason


@pytest.mark.django_db
@pytest.mark.usefixtures("fake_models_without_rerank")
def test_a_ready_evaluation_keeps_its_figures_when_its_job_runs_again() -> None:
    gold_set, owner = frozen_set()
    run = evaluated(gold_set, owner)
    set_floor(1.5)

    evaluate(run.pk, run.organisation_id)

    run.refresh_from_db()
    assert run.floor_score is None
    assert recall_at(run, 5) == 1.0


@pytest.mark.usefixtures("committed_db", "fake_models_without_rerank")
def test_an_evaluation_whose_worker_died_is_measured_by_a_later_sweep() -> None:
    gold_set, owner = frozen_set()
    run = start_evaluation(gold_set, owner)
    (job,) = queued_jobs(EVALUATE_TASK)
    start_on_dead_worker(job)

    sweep()
    run_queued_jobs()

    run.refresh_from_db()
    assert run.state == RunState.READY


@pytest.mark.usefixtures("committed_db", "fake_models_without_rerank")
def test_an_evaluation_that_kills_every_worker_fails_with_a_reason() -> None:
    gold_set, owner = frozen_set()
    run = start_evaluation(gold_set, owner)

    for _attempt in range(MAX_ATTEMPTS):
        (job,) = queued_jobs(EVALUATE_TASK)
        start_on_dead_worker(job)
        sweep()

    run.refresh_from_db()
    (job,) = queued_jobs(EVALUATE_TASK)
    assert (run.state, job.status) == (RunState.FAILED, "failed")
    assert "after several attempts Kanon stopped trying" in run.failure_reason


def sweep() -> None:
    sweep_evaluations(timestamp=0)


# The floor score


@pytest.mark.django_db
@pytest.mark.usefixtures("fake_models_without_rerank")
def test_staff_set_a_floor_that_the_next_ranking_uses_and_the_log_keeps() -> None:
    gold_set, owner = frozen_set()
    run = evaluated(gold_set, owner)
    staff = make_user(is_staff=True)
    make_membership(staff, gold_set.organisation, Role.VIEWER)
    highest = results(run).calibration.floors[-1].floor_score

    choose_floor_score(run, staff, highest)
    later = evaluated(gold_set, owner)
    choose_floor_score(run, staff, None)

    run.refresh_from_db()
    assert (run.floor_score, later.floor_score) == (None, highest)
    assert (recall_at(run, 5), recall_at(later, 5)) == (1.0, 0.0)
    assert EmbeddingSpace.objects.get().floor_score is None
    events = AuditEvent.objects.filter(action=actions.EMBEDDING_SPACE_FLOOR_SET).order_by("id")
    assert [(event.actor, event.data) for event in events] == [
        (staff, {"before": None, "after": highest, "evaluation_run_id": run.pk}),
        (staff, {"before": highest, "after": None, "evaluation_run_id": run.pk}),
    ]


@pytest.mark.django_db
@pytest.mark.usefixtures("fake_models_without_rerank")
def test_only_staff_set_a_floor_and_only_one_the_evaluation_weighed() -> None:
    gold_set, owner = frozen_set()
    run = evaluated(gold_set, owner)
    staff = make_user(is_staff=True)
    make_membership(staff, gold_set.organisation, Role.OWNER)

    with pytest.raises(StaffRequiredError):
        choose_floor_score(run, owner, None)
    with pytest.raises(FloorNotShownError):
        choose_floor_score(run, staff, 0.123)
    with pytest.raises(FloorNotShownError):
        choose_floor_score(start_evaluation(gold_set, owner), staff, None)

    assert EmbeddingSpace.objects.get().floor_score is None


@pytest.mark.django_db
@pytest.mark.usefixtures("fake_models_without_rerank")
def test_no_floor_is_set_from_an_evaluation_whose_space_is_no_longer_current(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gold_set, owner = frozen_set()
    run = evaluated(gold_set, owner)
    staff = make_user(is_staff=True)
    make_membership(staff, gold_set.organisation, Role.OWNER)
    floor = results(run).calibration.floors[0].floor_score
    monkeypatch.setattr(spaces, "CHUNKER_VERSION", "next")

    for chosen in (floor, None):
        with pytest.raises(SpaceNotCurrentError, match="Evaluate the gold set again"):
            choose_floor_score(run, staff, chosen)

    run.space.refresh_from_db()
    assert run.space.floor_score is None
    assert not AuditEvent.objects.filter(action=actions.EMBEDDING_SPACE_FLOOR_SET).exists()
