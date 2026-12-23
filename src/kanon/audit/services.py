"""`record`: the only way an audit event is written."""

from collections.abc import Mapping
from typing import TYPE_CHECKING

from django.db import models

from kanon.audit.banned_keys import BANNED_KEYS
from kanon.audit.errors import BannedAuditKeyError, UndeclaredOriginError
from kanon.audit.models import AuditEvent
from kanon.audit.origins import current_origin

if TYPE_CHECKING:
    from kanon.accounts.models import Organisation, User


def record(
    actor: "User | None",
    action: str,
    target: models.Model,
    data: Mapping[str, object],
    organisation: "Organisation | None",
) -> AuditEvent:
    """Append one event: `actor` did `action` (a constant from `kanon.audit.actions`) to `target`.

    Call it inside the transaction of the change it records, so that the change and its event
    are committed together or not at all. `actor` is the person who started the change, or None
    when the writer knows none; the event's origin is the one its entry point declared, and
    `kanon.audit.origins` states how the two are read together. With no origin declared the
    event is refused (`UndeclaredOriginError`). `data` must not carry passage text, file names
    or keys (`BannedAuditKeyError`); it is checked at every depth, because a banned key nested
    in a list is stored all the same.
    """
    _refuse_banned_keys(data)
    origin = current_origin()
    if origin is None:
        raise UndeclaredOriginError(action)
    return AuditEvent.objects.create(
        actor=actor,
        origin=origin,
        organisation=organisation,
        action=action,
        target_type=target._meta.label_lower,
        target_id=str(target.pk),
        data=dict(data),
    )


def _refuse_banned_keys(value: object) -> None:
    if isinstance(value, Mapping):
        for key, item in value.items():
            if key in BANNED_KEYS:
                raise BannedAuditKeyError(key)
            _refuse_banned_keys(item)
    elif isinstance(value, list | tuple):
        for item in value:
            _refuse_banned_keys(item)
