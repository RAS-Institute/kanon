"""`manage.py changepassword` does what an administrator's reset in the admin does."""

from io import StringIO

import pytest
from django.core.management import CommandError, call_command, get_commands

from kanon.accounts import tokens
from kanon.accounts.models import User
from kanon.accounts.permissions import Scope
from kanon.audit import actions
from kanon.audit.models import AuditEvent
from kanon.audit.origins import Origin
from tests.factories import make_api_token, make_user

NEW_PASSWORD = "a new battery staple horse"  # noqa: S105 -- test data, not a secret


def answer_password_prompts(monkeypatch: pytest.MonkeyPatch, *answers: str) -> None:
    replies = iter(answers)
    monkeypatch.setattr("getpass.getpass", lambda _prompt: next(replies))


def test_kanons_command_runs_in_place_of_djangos() -> None:
    assert get_commands()["changepassword"] == "kanon.accounts"


@pytest.mark.django_db
def test_changepassword_revokes_the_users_tokens_and_records_the_operator(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user = make_user()
    issued = make_api_token(user, [Scope.CATALOGUE_READ])
    before = set(AuditEvent.objects.values_list("pk", flat=True))
    answer_password_prompts(monkeypatch, NEW_PASSWORD, NEW_PASSWORD)
    output = StringIO()

    call_command("changepassword", user.email, stdout=output)

    assert User.objects.get(pk=user.pk).check_password(NEW_PASSWORD)
    assert tokens.authenticate(issued.plaintext) is None
    events = AuditEvent.objects.exclude(pk__in=before).order_by("pk")
    assert [(event.action, event.actor, event.origin) for event in events] == [
        (actions.USER_PASSWORD_CHANGED, None, Origin.CLI),
        (actions.API_TOKEN_REVOKED, None, Origin.CLI),
    ]
    assert "Password changed successfully" in output.getvalue()
    assert NEW_PASSWORD not in output.getvalue()


@pytest.mark.django_db
def test_changepassword_asks_again_after_passwords_that_differ_or_are_weak(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user = make_user()
    answer_password_prompts(
        monkeypatch, NEW_PASSWORD, "different", "short", "short", NEW_PASSWORD, NEW_PASSWORD
    )
    output, errors = StringIO(), StringIO()

    call_command("changepassword", user.email, stdout=output, stderr=errors)

    assert "do not match" in output.getvalue()
    assert "too short" in errors.getvalue()
    assert User.objects.get(pk=user.pk).check_password(NEW_PASSWORD)


@pytest.mark.django_db
def test_changepassword_gives_up_after_three_attempts_and_changes_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user = make_user()
    answer_password_prompts(monkeypatch, *["short"] * 6)

    with pytest.raises(CommandError, match="after 3 attempts"):
        call_command("changepassword", user.email, stdout=StringIO(), stderr=StringIO())

    assert User.objects.get(pk=user.pk).password == user.password


@pytest.mark.django_db
def test_changepassword_refuses_an_unknown_user_before_asking_for_a_password(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    answer_password_prompts(monkeypatch)

    with pytest.raises(CommandError, match=r"'nobody@example\.org' does not exist"):
        call_command("changepassword", "nobody@example.org")
