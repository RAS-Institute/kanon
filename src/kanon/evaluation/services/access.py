"""Who may do what with a gold set, by the roles' existing capabilities:

- creating one, and evaluating the ranking against one, takes `run_assessment`, as starting an
  assessment run does;
- labelling and freezing take `decide`: each is a person's judgement of what is evidence, or
  fixes one;
- importing takes `import_gold_set`, which only owners hold: it stores labels as other members'
  own;
- exporting takes `export`.

Owners and reviewers hold the others; a viewer may export. Setting a floor score changes the
ranking in every organisation, so it takes active staff (`services.floor`). Each use is also
refused outside an evaluation organisation.
"""

from kanon.accounts.models import Organisation, User
from kanon.accounts.permissions import Capability
from kanon.accounts.services import require_capability
from kanon.evaluation.errors import GoldSetFrozenError, NotEvaluationOrganisationError
from kanon.evaluation.models import GoldSet


def require_evaluation(actor: User, organisation: Organisation, capability: Capability) -> None:
    """Raise unless this is an evaluation organisation in which the actor holds the
    capability."""
    if not organisation.is_evaluation:
        raise NotEvaluationOrganisationError
    require_capability(actor, organisation, capability)


def lock_open(gold_set: GoldSet) -> GoldSet:
    """Lock the gold set until the end of the transaction and refuse unless it is open: what
    labelling and freezing take first, so that no label is saved while the set is being frozen.
    Call inside `transaction.atomic`."""
    locked = (
        GoldSet.objects.for_organisation(gold_set.organisation)
        .select_for_update()
        .get(pk=gold_set.pk)
    )
    if locked.is_frozen:
        raise GoldSetFrozenError
    return locked
