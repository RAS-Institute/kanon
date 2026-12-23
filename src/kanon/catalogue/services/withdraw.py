"""Withdraw a published catalogue version or national layer version.

Withdrawal is the one change a published version accepts (docs/ARCHITECTURE.md constraint 7): its
state moves from published to withdrawn and nothing else about it changes, so a report that cited it
still finds the same text and hash. A withdrawn version is never published again; a correction is a
new version. The version trigger of migration 0005 refuses any other change.
"""

from django.db import transaction

from kanon.accounts.models import User
from kanon.audit import actions
from kanon.audit import services as audit
from kanon.catalogue.errors import NotPublishedError, ValidatorRequiredError
from kanon.catalogue.models import CatalogueVersion, NationalLayerVersion, VersionState
from kanon.catalogue.permissions import is_catalogue_validator


def withdraw(
    version: CatalogueVersion | NationalLayerVersion, actor: User
) -> CatalogueVersion | NationalLayerVersion:
    """Withdraw a published version; return it as withdrawn. Only active staff validators may.

    Withdrawing a catalogue version leaves the states of its national layers as they are: a
    layer counts only on a published catalogue version.
    """
    if not is_catalogue_validator(actor):
        raise ValidatorRequiredError
    with transaction.atomic():
        locked = type(version).objects.select_for_update().get(pk=version.pk)
        if locked.state != VersionState.PUBLISHED:
            raise NotPublishedError(str(locked))
        mark_withdrawn(locked, actor, {})
    return locked


def mark_withdrawn(
    locked: CatalogueVersion | NationalLayerVersion, actor: User, data: dict[str, str]
) -> None:
    """Move a published version, already locked by the caller's transaction, to withdrawn, and
    record the audit event with `data` added to it. The caller has checked the actor's right."""
    locked.state = VersionState.WITHDRAWN
    locked.save(update_fields=("state",))
    action = (
        actions.NATIONAL_LAYER_VERSION_WITHDRAWN
        if isinstance(locked, NationalLayerVersion)
        else actions.CATALOGUE_VERSION_WITHDRAWN
    )
    audit.record(actor, action, locked, {"hash": locked.bundle_hash, **data}, None)
