"""Publish a catalogue version or a national layer version: from here on it never changes."""

from dataclasses import dataclass

from django.db import transaction
from django.utils import timezone

from kanon.accounts.models import User
from kanon.audit import actions
from kanon.audit import services as audit
from kanon.catalogue.errors import (
    CatalogueError,
    CatalogueNotPublishedError,
    NotDraftError,
    RejectedRecordsError,
    ReplacedLayerChangedError,
    UnvalidatedCountMismatchError,
    ValidatorRequiredError,
)
from kanon.catalogue.models import CatalogueVersion, NationalLayerVersion, VersionState
from kanon.catalogue.permissions import is_catalogue_validator
from kanon.catalogue.selectors import VersionSummary, layers_replaced_by, version_summary
from kanon.catalogue.services.withdraw import mark_withdrawn


@dataclass(frozen=True)
class Publication:
    """A version as published, and the layer its publication withdrew, if any."""

    published: CatalogueVersion | NationalLayerVersion
    withdrew: NationalLayerVersion | None


def publish(
    version: CatalogueVersion | NationalLayerVersion,
    actor: User,
    *,
    acknowledge_unvalidated: int | None = None,
    withdraws: str = "",
) -> Publication:
    """Publish a draft version; return it as published, with the layer it withdrew.

    Only active staff validators may publish. A version with a rejected record is refused. A version
    with unvalidated records is published only when `acknowledge_unvalidated` equals their current
    count, so the person publishing has seen the number that reports will show (docs/ARCHITECTURE.md
    constraint 8); the count goes into the audit event. A national layer is published only on a
    published catalogue version, because its provisions point at that version's requirements, which
    change while it is a draft.

    At most one layer of a Member State is published on a catalogue version: publishing
    a layer withdraws the one of its Member State published before it, in the same transaction,
    and both audit events name the other version. `withdraws` is the version of the layer the
    person publishing was shown as withdrawn, empty when none was: a publication that would
    withdraw another layer, or one when none was named, is refused, as a changed unvalidated
    count is.
    """
    if not is_catalogue_validator(actor):
        raise ValidatorRequiredError
    with transaction.atomic():
        locked = _locked(version)
        summary = version_summary(locked)
        if (refusal := publish_refusal(locked, summary)) is not None:
            raise refusal
        if (acknowledge_unvalidated or 0) != summary.unvalidated:
            raise UnvalidatedCountMismatchError(summary.unvalidated, acknowledge_unvalidated)
        replaced = _withdraw_replaced_layer(locked, actor, withdraws)
        locked.state = VersionState.PUBLISHED
        locked.published_by = actor
        locked.published_at = timezone.now()
        locked.save(update_fields=("state", "published_by", "published_at"))
        action = (
            actions.NATIONAL_LAYER_VERSION_PUBLISHED
            if isinstance(locked, NationalLayerVersion)
            else actions.CATALOGUE_VERSION_PUBLISHED
        )
        data: dict[str, object] = {
            "hash": locked.bundle_hash,
            "accepted": summary.accepted,
            "acknowledged_unvalidated": summary.unvalidated,
        }
        if replaced is not None:
            data["replaces"] = replaced.version
        audit.record(actor, action, locked, data, None)
    return Publication(published=locked, withdrew=replaced)


def _locked(
    version: CatalogueVersion | NationalLayerVersion,
) -> CatalogueVersion | NationalLayerVersion:
    """The version, locked for the transaction. A layer's catalogue version is locked first: two
    layers of one Member State published at once then take turns, so the second withdraws the
    first instead of failing on the unique index, and the catalogue version cannot be withdrawn
    while a layer on it is being published."""
    if isinstance(version, NationalLayerVersion):
        CatalogueVersion.objects.select_for_update().get(pk=version.catalogue_version_id)
    return type(version).objects.select_for_update().get(pk=version.pk)


def _withdraw_replaced_layer(
    version: CatalogueVersion | NationalLayerVersion, actor: User, named: str
) -> NationalLayerVersion | None:
    """Withdraw the layer that publishing `version` replaces, when it is the one `named`;
    return it, or None when there is none."""
    # Locked, and read again under the lock: a layer withdrawn meanwhile is not found.
    replaced = layers_replaced_by(version).select_for_update().first()
    current = "" if replaced is None else replaced.version
    if current != named:
        raise ReplacedLayerChangedError(named, current)
    if replaced is not None:
        mark_withdrawn(replaced, actor, {"replaced_by": version.version})
    return replaced


def replaced_layer(version: CatalogueVersion | NationalLayerVersion) -> NationalLayerVersion | None:
    """The published layer that publishing the draft `version` would withdraw, or None."""
    return layers_replaced_by(version).first()


def publish_refusal(
    version: CatalogueVersion | NationalLayerVersion, summary: VersionSummary
) -> CatalogueError | None:
    """Why `publish` refuses the version with its unvalidated count acknowledged, or None.

    Only a draft is published; a national layer only on a published catalogue version, because
    its provisions point at that version's requirements, which change while it is a draft; and
    no version while a record is rejected.
    """
    if version.state != VersionState.DRAFT:
        return NotDraftError(str(version))
    if isinstance(version, NationalLayerVersion):
        catalogue_version = version.catalogue_version
        if catalogue_version.state != VersionState.PUBLISHED:
            return CatalogueNotPublishedError(str(catalogue_version))
    if summary.rejected:
        return RejectedRecordsError(summary.rejected)
    return None


def may_publish(version: CatalogueVersion | NationalLayerVersion, summary: VersionSummary) -> bool:
    """Whether the pages offer the publish button: `publish` would accept the version once its
    unvalidated count is acknowledged."""
    return publish_refusal(version, summary) is None
