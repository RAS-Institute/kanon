"""`choose_floor_score`: a member of staff sets the floor score of an embedding space from the
figures of an evaluation."""

from kanon.accounts.models import User
from kanon.accounts.permissions import Capability
from kanon.evaluation.errors import FloorNotShownError, SpaceNotCurrentError
from kanon.evaluation.models import EvaluationRun
from kanon.evaluation.services.access import require_evaluation
from kanon.matching.services.floor import set_floor_score
from kanon.matching.spaces import current_space


def choose_floor_score(run: EvaluationRun, actor: User, floor_score: float | None) -> None:
    """Set the floor score of the run's embedding space, or remove it with None.

    Refused unless the actor is active staff and a member of the evaluation organisation, the
    run is ready, its embedding space is the current one, and the floor is one of those whose
    effect the run reports: nobody sets a floor without the trade-off in front of them, or one
    that no later ranking reads."""
    require_evaluation(actor, run.organisation, Capability.READ)
    results = run.results
    shown = [] if results is None else [each.floor_score for each in results.calibration.floors]
    if results is None or (floor_score is not None and floor_score not in shown):
        raise FloorNotShownError
    if run.space != current_space():
        raise SpaceNotCurrentError
    set_floor_score(run.space, actor, floor_score, run.pk)
