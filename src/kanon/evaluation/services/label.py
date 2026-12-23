"""`save_labels`: what one person marked in one document for one requirement; and `freeze`."""

from collections.abc import Collection

from django.db import transaction

from kanon.accounts.models import User
from kanon.accounts.permissions import Capability
from kanon.audit import actions
from kanon.audit import services as audit
from kanon.evaluation.errors import GoldSetIncompleteError, NotInGoldSetError
from kanon.evaluation.models import GoldLabel, GoldReading, GoldSet, GoldSetState
from kanon.evaluation.selectors import Pair, left_to_read, pairs_of, passages_to_label
from kanon.evaluation.services.access import lock_open, require_evaluation


def save_labels(
    gold_set: GoldSet, pair: Pair, labeller: User, marked: Collection[int], *, read: bool
) -> None:
    """Make `marked` (passage ids) the labeller's own labels on the pair, whole, and record
    whether they have read the document to its end for the requirement.

    Only the labeller's rows change. Refused unless the labeller may decide in the evaluation
    organisation, the set is open, the pair is the set's and each passage is the pair's
    document's."""
    organisation = gold_set.organisation
    require_evaluation(labeller, organisation, Capability.DECIDE)
    wanted = set(marked)
    with transaction.atomic():
        lock_open(gold_set)
        if pair.key not in {each.key for each in pairs_of(gold_set)}:
            raise NotInGoldSetError
        if not wanted <= set(passages_to_label(pair.document).values_list("pk", flat=True)):
            raise NotInGoldSetError
        _replace_labels(gold_set, pair, labeller, wanted)
        _set_reading(gold_set, pair, labeller, read=read)
        audit.record(
            labeller,
            actions.GOLD_SET_LABELLED,
            gold_set,
            {
                "requirement_id": pair.requirement.pk,
                "document_id": pair.document.document_id,
                "passage_ids": sorted(wanted),
                "read": read,
            },
            organisation,
        )


def _replace_labels(gold_set: GoldSet, pair: Pair, labeller: User, wanted: set[int]) -> None:
    labels = GoldLabel.objects.for_organisation(gold_set.organisation).filter(
        gold_set=gold_set,
        requirement=pair.requirement,
        passage__document=pair.document.document,
        labeller=labeller,
    )
    labels.exclude(passage__in=wanted).delete()
    kept = set(labels.values_list("passage_id", flat=True))
    GoldLabel.objects.bulk_create(
        GoldLabel(
            organisation=gold_set.organisation,
            gold_set=gold_set,
            requirement=pair.requirement,
            passage_id=passage_id,
            labeller=labeller,
        )
        for passage_id in sorted(wanted - kept)
    )


def _set_reading(gold_set: GoldSet, pair: Pair, labeller: User, *, read: bool) -> None:
    readings = GoldReading.objects.for_organisation(gold_set.organisation).filter(
        gold_set=gold_set,
        requirement=pair.requirement,
        document=pair.document.document,
        labeller=labeller,
    )
    if not read:
        readings.delete()
    elif not readings.exists():
        GoldReading.objects.create(
            organisation=gold_set.organisation,
            gold_set=gold_set,
            requirement=pair.requirement,
            document=pair.document.document,
            labeller=labeller,
        )


def freeze(gold_set: GoldSet, actor: User) -> None:
    """Close the gold set for good: no label or mark changes afterwards, which the database
    holds too (`kanon.evaluation.models`). Refused until one person has marked every pair of it
    as read; the refusal names the pairs missing."""
    require_evaluation(actor, gold_set.organisation, Capability.DECIDE)
    with transaction.atomic():
        locked = lock_open(gold_set)
        missing = left_to_read(locked)
        if missing or not pairs_of(locked):
            raise GoldSetIncompleteError([str(pair) for pair in missing])
        locked.state = GoldSetState.FROZEN
        locked.save(update_fields=["state"])
        audit.record(actor, actions.GOLD_SET_FROZEN, locked, {}, locked.organisation)
