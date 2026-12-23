"""`set_floor_score`: the similarity under which a passage is not proposed."""

from django.db import transaction
from django.utils.translation import gettext as _

from kanon.accounts.errors import StaffRequiredError
from kanon.accounts.models import User
from kanon.accounts.permissions import is_active_staff
from kanon.audit import actions
from kanon.audit import services as audit
from kanon.matching.models import EmbeddingSpace


def set_floor_score(
    space: EmbeddingSpace, actor: User, floor_score: float | None, evaluation_run_id: int
) -> None:
    """Set the space's floor score, or remove it with None. Rankings made from now on use it, in
    every organisation; a run already ranked keeps its proposals and the floor it records.

    Nothing calls this but a person's request: `evaluation_run_id` is the evaluation whose
    figures that person was shown, kept in the audit event. The space belongs to no organisation,
    so only active staff may do this."""
    if not is_active_staff(actor):
        raise StaffRequiredError(_("Only staff can set the floor score of an embedding space."))
    with transaction.atomic():
        locked = EmbeddingSpace.objects.select_for_update().get(pk=space.pk)
        before = locked.floor_score
        locked.floor_score = floor_score
        locked.save(update_fields=["floor_score"])
        audit.record(
            actor,
            actions.EMBEDDING_SPACE_FLOOR_SET,
            locked,
            {"before": before, "after": floor_score, "evaluation_run_id": evaluation_run_id},
            None,
        )
