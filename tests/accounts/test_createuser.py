from collections.abc import Iterator

import pytest
from django.core.management import CommandError, call_command

from kanon.accounts.models import User
from kanon.audit import actions
from kanon.audit.models import AuditEvent
from kanon.audit.origins import Origin
from tests.factories import TEST_PASSWORD, make_user


def answer_password_prompts(monkeypatch: pytest.MonkeyPatch, *answers: str) -> None:
    replies: Iterator[str] = iter(answers)
    monkeypatch.setattr(
        "kanon.accounts.management.commands.createuser.getpass", lambda _prompt: next(replies)
    )


@pytest.mark.django_db
def test_createuser_creates_a_user_who_can_log_in(monkeypatch: pytest.MonkeyPatch) -> None:
    answer_password_prompts(monkeypatch, TEST_PASSWORD, TEST_PASSWORD)

    call_command("createuser", "person@example.org", "--name", "A Person", "--validator")

    user = User.objects.get(email="person@example.org")
    assert user.check_password(TEST_PASSWORD)
    assert (user.name, user.is_validator, user.is_staff) == ("A Person", True, False)


@pytest.mark.django_db
def test_createuser_refuses_two_different_passwords(monkeypatch: pytest.MonkeyPatch) -> None:
    answer_password_prompts(monkeypatch, TEST_PASSWORD, TEST_PASSWORD + "x")

    with pytest.raises(CommandError, match="differ"):
        call_command("createuser", "person@example.org")

    assert not User.objects.exists()


@pytest.mark.django_db
def test_createuser_refuses_a_weak_password(monkeypatch: pytest.MonkeyPatch) -> None:
    answer_password_prompts(monkeypatch, "short", "short")

    with pytest.raises(CommandError, match="too short"):
        call_command("createuser", "person@example.org")


@pytest.mark.django_db
def test_createuser_refuses_an_existing_email(monkeypatch: pytest.MonkeyPatch) -> None:
    make_user("person@example.org")
    answer_password_prompts(monkeypatch, TEST_PASSWORD, TEST_PASSWORD)

    with pytest.raises(CommandError, match="already exists"):
        call_command("createuser", "person@example.org")


@pytest.mark.django_db
def test_createuser_refuses_an_email_in_use_before_asking_for_a_password(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    make_user("person@example.org")

    def refuse_prompt(prompt: str) -> str:
        pytest.fail(f"prompted for {prompt!r} although the email is in use")

    monkeypatch.setattr("kanon.accounts.management.commands.createuser.getpass", refuse_prompt)

    with pytest.raises(CommandError, match="already exists"):
        call_command("createuser", "Person@example.org")


@pytest.mark.django_db
def test_createuser_records_one_event_with_no_actor(monkeypatch: pytest.MonkeyPatch) -> None:
    answer_password_prompts(monkeypatch, TEST_PASSWORD, TEST_PASSWORD)

    call_command("createuser", "person@example.org", "--staff")

    event = AuditEvent.objects.get()
    user = User.objects.get(email="person@example.org")
    assert (event.action, event.actor, event.target_id) == (
        actions.USER_CREATED,
        None,
        str(user.pk),
    )
    assert event.data["flags"]["is_staff"] is True


@pytest.mark.django_db
def test_createuser_records_the_operator_at_the_command_line(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    answer_password_prompts(monkeypatch, TEST_PASSWORD, TEST_PASSWORD)

    call_command("createuser", "person@example.org", "--staff")

    event = AuditEvent.objects.get(action=actions.USER_CREATED)
    assert (event.actor, event.origin) == (None, Origin.CLI)
