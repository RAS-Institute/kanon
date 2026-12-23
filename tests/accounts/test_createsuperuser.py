"""`manage.py createsuperuser` leaves an audit event, which Django's does not."""

import pytest
from django.core.management import CommandError, call_command, get_commands

from kanon.accounts.models import User
from kanon.audit import actions
from kanon.audit.models import AuditEvent
from kanon.audit.origins import Origin
from tests.factories import TEST_PASSWORD, make_user

EMAIL = "administrator@example.org"


def answer_prompts(monkeypatch: pytest.MonkeyPatch, email: str, *passwords: str) -> None:
    replies = iter(passwords)
    monkeypatch.setattr("sys.stdin.isatty", lambda: True, raising=False)
    monkeypatch.setattr("builtins.input", lambda _prompt: email)
    monkeypatch.setattr(
        "kanon.accounts.management.commands.createuser.getpass", lambda _prompt: next(replies)
    )


def assert_created_and_recorded() -> None:
    user = User.objects.get()
    assert (user.email, user.is_staff, user.is_superuser) == (EMAIL, True, True)
    assert user.check_password(TEST_PASSWORD)
    [event] = AuditEvent.objects.all()
    assert (event.action, event.actor, event.origin) == (actions.USER_CREATED, None, Origin.CLI)
    assert event.target_id == str(user.pk)
    assert event.data["flags"]["is_superuser"] is True


def test_kanons_command_runs_in_place_of_djangos() -> None:
    assert get_commands()["createsuperuser"] == "kanon.accounts"


@pytest.mark.django_db
def test_the_interactive_form_is_recorded(monkeypatch: pytest.MonkeyPatch) -> None:
    answer_prompts(monkeypatch, EMAIL, TEST_PASSWORD, TEST_PASSWORD)

    call_command("createsuperuser")

    assert_created_and_recorded()


@pytest.mark.django_db
@pytest.mark.parametrize("option", ["--noinput", "--no-input"])
def test_the_form_that_asks_nothing_is_recorded(
    monkeypatch: pytest.MonkeyPatch, option: str
) -> None:
    monkeypatch.setenv("DJANGO_SUPERUSER_PASSWORD", TEST_PASSWORD)

    call_command("createsuperuser", option, "--email", EMAIL)

    assert_created_and_recorded()


@pytest.mark.django_db
def test_without_a_password_the_administrator_cannot_log_in_yet(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("DJANGO_SUPERUSER_PASSWORD", raising=False)
    monkeypatch.setenv("DJANGO_SUPERUSER_EMAIL", EMAIL)

    call_command("createsuperuser", "--noinput")

    assert not User.objects.get(email=EMAIL).has_usable_password()


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("email", "password", "refusal"),
    [
        ("TAKEN@example.org", TEST_PASSWORD, "already exists"),
        ("no address", TEST_PASSWORD, "valid email address"),
        ("", TEST_PASSWORD, "cannot be"),
        (EMAIL, "short", "too short"),
    ],
)
def test_a_refused_administrator_leaves_no_user_and_no_event(
    monkeypatch: pytest.MonkeyPatch, email: str, password: str, refusal: str
) -> None:
    make_user("taken@example.org")
    monkeypatch.setenv("DJANGO_SUPERUSER_PASSWORD", password)

    with pytest.raises(CommandError, match=refusal):
        call_command("createsuperuser", "--noinput", "--email", email)
    answer_prompts(monkeypatch, email, password, password)
    with pytest.raises(CommandError, match=refusal):
        call_command("createsuperuser")

    assert User.objects.count() == 1
    assert not AuditEvent.objects.exists()


@pytest.mark.django_db
def test_with_no_terminal_the_interactive_form_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("sys.stdin.isatty", lambda: False, raising=False)

    with pytest.raises(CommandError, match="--noinput"):
        call_command("createsuperuser", "--email", EMAIL)

    assert not User.objects.exists()
