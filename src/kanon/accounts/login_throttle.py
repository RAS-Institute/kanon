"""The login throttle: Kanon's side of django-axes, which counts failed logins and refuses more.

Every place that checks a password calls Django's `authenticate()`: the login page, the admin's
login page and the own-password page. The axes backend, first in `AUTHENTICATION_BACKENDS`,
refuses there, before the password is looked at, once `AXES_FAILURE_LIMIT` failures within
`AXES_COOLOFF_TIME` name the same account or come from the same address. The answer is the same
whether or not the account exists, and whether or not the password was right.

The functions named by an `AXES_*` setting are at the top; the use cases of the staff page and
of the worker follow. The figures are in `kanon.config.settings`, the reasons for them and what
the throttle cannot do in `docs/THREAT_MODEL.md`.
"""

import logging
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from ipaddress import ip_address
from typing import Final

from axes.attempts import get_cool_off_threshold
from axes.models import AccessAttempt
from django.conf import settings
from django.db import models, transaction
from django.db.models import Max, Sum
from django.http import HttpRequest
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy

from kanon.accounts.errors import StaffRequiredError
from kanon.accounts.models import User
from kanon.accounts.services import is_staff_or_operator
from kanon.audit import actions
from kanon.audit import services as audit

logger = logging.getLogger(__name__)

# Stands for "no usable client address": the unspecified address, which no client has. Not
# None, because the database lets two rows with a null address be the same attempt, and axes
# then fails on the pair instead of counting.
UNKNOWN_ADDRESS: Final = "::"


def client_address(request: HttpRequest) -> str:
    """The address a login comes from, or `UNKNOWN_ADDRESS`.

    In production the connection comes from the operator's reverse proxy, so its own address
    says nothing: every client would share it, and one stranger's failures would lock everyone
    out. The proxy states the client's address as the last entry of `X-Forwarded-For`. Entries
    before it are what the client sent and are never read, so a client cannot choose its
    address. This holds with exactly one proxy that sets or appends to the header, and Kanon
    reachable only through it. Outside production there is no proxy, and the header, which
    anyone can send, is ignored.
    """
    if settings.KANON_BEHIND_PROXY:
        stated = request.META.get("HTTP_X_FORWARDED_FOR", "").rpartition(",")[2]
    else:
        stated = request.META.get("REMOTE_ADDR", "")
    try:
        return str(ip_address(stated.strip()))
    except ValueError:
        if settings.KANON_BEHIND_PROXY:
            logger.warning(
                "The reverse proxy stated no client address in X-Forwarded-For: "
                "failed logins are counted per account only."
            )
        return UNKNOWN_ADDRESS


def account_name(_request: HttpRequest, credentials: Mapping[str, str] | None) -> str:
    """The name failures are counted under: the name typed, folded by the rule the login itself
    finds an account by. Counting it as typed would give each letter case its own ten guesses.
    Whether there is such an account is not asked: a rule of its own for a name that finds none
    would let a stranger tell the two apart by the spellings that share a count."""
    given = credentials or {}
    # Django's forms call the field `username`; axes itself also uses the model's `email`.
    typed = given.get("username") or given.get("email") or ""
    return User.objects.folded(typed)


def lockout_parameters(request: HttpRequest, _credentials: object) -> list[str]:
    """What locks: the account or the address, each on its own. An unknown address locks
    nothing, since clients that have nothing in common would share it."""
    known = client_address(request) != UNKNOWN_ADDRESS
    return ["username", "ip_address"] if known else ["username"]


def drop_what_is_not_needed(instance: AccessAttempt, **_kwargs: object) -> None:
    """Before an attempt is saved, empty the copies axes makes of the query string, the posted
    form and the Accept header. The throttle reads none of them, and axes masks only the form
    fields it knows as passwords: those of the own-password page would be stored in clear."""
    instance.get_data = ""
    instance.post_data = ""
    instance.http_accept = ""


class LockoutKind(models.TextChoices):
    ACCOUNT = "account", gettext_lazy("Account")
    ADDRESS = "address", gettext_lazy("Network address")


_COLUMNS: Final = {LockoutKind.ACCOUNT: "username", LockoutKind.ADDRESS: "ip_address"}


@dataclass(frozen=True)
class Lockout:
    """An account name or a network address that may not log in now. The name need not be an
    account's: names nobody has lock too, so that a lockout says nothing about them."""

    kind: LockoutKind
    value: str
    failures: int
    last_failure: datetime

    @property
    def ends_by(self) -> datetime:
        """When it ends at the latest, if nobody lifts it: a refused login does not extend it."""
        ends: datetime = self.last_failure + settings.AXES_COOLOFF_TIME
        return ends


def current_lockouts() -> list[Lockout]:
    """The lockouts in force, counted as axes counts them: accounts, then addresses."""
    live = AccessAttempt.objects.filter(attempt_time__gte=get_cool_off_threshold())
    return [
        Lockout(kind, row[column], row["failures"], row["last_failure"])
        for kind, column in _COLUMNS.items()
        for row in live.exclude(**{column: UNKNOWN_ADDRESS})
        .values(column)
        .annotate(failures=Sum("failures_since_start"), last_failure=Max("attempt_time"))
        .filter(failures__gte=settings.AXES_FAILURE_LIMIT)
        .order_by(column)
    ]


def lift_lockout(actor: User, kind: LockoutKind, value: str) -> bool:
    """End a lockout by forgetting the failures behind it; staff only. False when it had ended
    already, and then nothing changes.

    The event names the account by its public identifier, when there is one, and never holds
    the name typed or the address: the audit log is kept for good, and these are not."""
    if not is_staff_or_operator(actor):
        raise StaffRequiredError(_("Only staff can lift a lockout."))
    with transaction.atomic():
        lockout = next(
            (one for one in current_lockouts() if (one.kind, one.value) == (kind, value)), None
        )
        if lockout is None:
            return False
        attempts = AccessAttempt.objects.filter(**{_COLUMNS[kind]: value})
        user = User.objects.with_email(value).first() if kind == LockoutKind.ACCOUNT else None
        audit.record(
            actor,
            actions.LOGIN_LOCKOUT_LIFTED,
            attempts.latest("pk"),
            {
                "kind": kind.value,
                "user": None if user is None else str(user.public_id),
                "failures": lockout.failures,
            },
            None,
        )
        attempts.delete()
    return True


def forget_expired_attempts() -> None:
    """Delete the failed logins that no longer count. Axes does so at the next login, which on
    a quiet server may be days away; the worker calls this every five minutes."""
    AccessAttempt.objects.filter(attempt_time__lt=get_cool_off_threshold()).delete()
