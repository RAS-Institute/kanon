"""`manage.py endaccess`, which a restore runs, ends every token and session."""

import pytest
from django.contrib.sessions.models import Session
from django.core.management import call_command
from django.test import Client
from django.urls import reverse

from kanon.accounts import services, tokens
from kanon.accounts.errors import SuperuserRequiredError
from kanon.accounts.permissions import Scope
from kanon.audit import actions
from kanon.audit.models import AuditEvent
from kanon.audit.origins import Origin
from tests.factories import make_api_token, make_user

pytestmark = pytest.mark.django_db


def test_no_token_and_no_session_works_afterwards(client: Client) -> None:
    client.force_login(make_user())
    issued = [make_api_token(make_user(), [Scope.CATALOGUE_READ]).plaintext for _ in range(2)]

    call_command("endaccess")

    assert [tokens.authenticate(plaintext) for plaintext in issued] == [None, None]
    assert client.get(reverse("accounts:organisations")).status_code == 302
    assert not Session.objects.exists()


def test_each_token_it_revokes_has_an_event_of_the_operator_and_no_other_has() -> None:
    first, second = (make_api_token(make_user(), [Scope.CATALOGUE_READ]).token for _ in range(2))
    earlier = make_api_token(make_user(), [Scope.CATALOGUE_READ]).token
    services.revoke_token(earlier.user, earlier)
    before = set(AuditEvent.objects.values_list("pk", flat=True))

    call_command("endaccess")

    events = AuditEvent.objects.exclude(pk__in=before).order_by("pk")
    assert [
        (event.action, event.actor, event.origin, event.target_id, event.data) for event in events
    ] == [
        (
            actions.API_TOKEN_REVOKED,
            None,
            Origin.CLI,
            str(token.pk),
            {"user": str(token.user.public_id), "reason": "all_access_ended"},
        )
        for token in (first, second)
    ]


def test_staff_who_are_not_superusers_cannot_end_everyones_access() -> None:
    issued = make_api_token(make_user(), [Scope.CATALOGUE_READ])

    with pytest.raises(SuperuserRequiredError):
        services.end_all_access(make_user(is_staff=True))

    assert tokens.authenticate(issued.plaintext) is not None
