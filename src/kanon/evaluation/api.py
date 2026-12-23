"""The evaluation routes of the JSON API: start an evaluation of a frozen gold set, and read it.

Both take the organisation from the token and need the scope `evaluation:run`. A gold set or run of
another organisation is a 404, and so is every one while the token's organisation is not an
evaluation organisation, or the token has none (docs/ARCHITECTURE.md sections 4 and 5).
"""

from uuid import UUID

from django.http import Http404, HttpRequest
from django.shortcuts import get_object_or_404
from django.urls import reverse
from ninja import Router, Status

from kanon.accounts.errors import CapabilityRequiredError
from kanon.accounts.models import Organisation, User
from kanon.accounts.permissions import Scope
from kanon.api.auth import require_scope
from kanon.api.errors import ApiError
from kanon.catalogue.models import VersionState
from kanon.evaluation.errors import EvaluationError
from kanon.evaluation.models import EvaluationRun
from kanon.evaluation.runner import start_evaluation
from kanon.evaluation.selectors import evaluations_of_organisation, gold_sets_of_organisation
from kanon.matching.errors import MatchingError
from kanon_catalogue import wire

router = Router(tags=["evaluation"])


@router.post(
    "/gold-sets/{uuid:public_id}/runs",
    response={202: wire.EvaluationRun},
    summary="Start an evaluation of a frozen gold set",
    description=(
        "The worker ranks and measures; ask for the run until its state is `ready` or `failed`. "
        "409 with the code `evaluation_refused` says why none can start."
    ),
)
def start(request: HttpRequest, public_id: UUID) -> Status[wire.EvaluationRun]:
    user, organisation = _evaluation_organisation(request)
    gold_set = get_object_or_404(gold_sets_of_organisation(organisation), public_id=public_id)
    try:
        run = start_evaluation(gold_set, user)
    except CapabilityRequiredError as error:
        raise ApiError(403, "capability_required", str(error)) from error
    except (EvaluationError, MatchingError) as error:
        raise ApiError(409, "evaluation_refused", str(error)) from error
    return Status(202, _wire(run))


@router.get(
    "/runs/{uuid:public_id}",
    response=wire.EvaluationRun,
    summary="Read an evaluation: its state and, once ready, its figures and what produced them",
)
def read(request: HttpRequest, public_id: UUID) -> wire.EvaluationRun:
    _user, organisation = _evaluation_organisation(request)
    return _wire(get_object_or_404(evaluations_of_organisation(organisation), public_id=public_id))


def _evaluation_organisation(request: HttpRequest) -> tuple[User, Organisation]:
    identity = require_scope(request, Scope.EVALUATION_RUN)
    if identity.organisation is None or not identity.organisation.is_evaluation:
        raise Http404
    return identity.user, identity.organisation


def _wire(run: EvaluationRun) -> wire.EvaluationRun:
    metrics = run.results
    return wire.EvaluationRun(
        id=run.public_id,
        gold_set=run.gold_set.name,
        state=wire.EvaluationState(run.state),
        failure_reason=run.failure_reason,
        page=reverse("evaluation:evaluation", args=[run.gold_set.public_id, run.public_id]),
        results=None
        if metrics is None
        else wire.EvaluationResults(provenance=_provenance(run), metrics=metrics),
    )


def _provenance(run: EvaluationRun) -> wire.EvaluationProvenance:
    version = run.gold_set.catalogue_version
    importer = run.gold_set.imported_by
    return wire.EvaluationProvenance(
        catalogue_framework=version.framework,
        catalogue_version=version.version,
        catalogue_hash=version.bundle_hash,
        catalogue_withdrawn=version.state == VersionState.WITHDRAWN,
        embedding_model=run.space.model_name,
        space_fingerprint=run.space.fingerprint,
        rerank_model=run.rerank_model_name,
        rerank_model_declared=run.rerank_name_declared,
        floor_score=run.floor_score,
        parameters=run.parameters,
        kanon_version=run.kanon_version,
        labels_imported_by=None if importer is None else importer.shown_name,
    )
