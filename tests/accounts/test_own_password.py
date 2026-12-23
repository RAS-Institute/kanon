"""Every logged-in user changes their own password, giving their current one."""

import logging

import pytest
from django.contrib.auth import SESSION_KEY
from django.contrib.auth.signals import user_login_failed
from django.test import Client, RequestFactory
from django.urls import reverse

from kanon.accounts import services
from kanon.accounts.errors import WeakPasswordError, WrongPasswordError
from kanon.accounts.models import User
from kanon.audit import actions
from kanon.audit.models import AuditEvent
from tests.factories import TEST_PASSWORD, make_user

PASSWORD_PAGE = reverse("accounts:password")
NEW_PASSWORD = "a quite different passphrase"  # noqa: S105 -- test data, not a secret


def change_form(current: str = TEST_PASSWORD, new: str = NEW_PASSWORD) -> dict[str, str]:
    return {"old_password": current, "new_password1": new, "new_password2": new}


def logged_in(client: Client, **flags: object) -> User:
    user = make_user(None, password=TEST_PASSWORD, **flags)
    client.force_login(user)
    return user


def password_events() -> list[AuditEvent]:
    return list(AuditEvent.objects.filter(action=actions.USER_PASSWORD_CHANGED).order_by("pk"))


@pytest.mark.django_db
def test_a_user_who_is_not_staff_changes_their_own_password_and_stays_logged_in(
    client: Client,
) -> None:
    user = logged_in(client)

    response = client.post(PASSWORD_PAGE, change_form())

    assert response.status_code == 302
    user.refresh_from_db()
    assert user.check_password(NEW_PASSWORD)
    assert client.get(reverse("accounts:organisations")).status_code == 200


@pytest.mark.django_db
def test_staff_who_are_not_superusers_change_their_own_password(client: Client) -> None:
    user = logged_in(client, is_staff=True)

    client.post(PASSWORD_PAGE, change_form())

    user.refresh_from_db()
    assert user.check_password(NEW_PASSWORD)


@pytest.mark.django_db
def test_changing_ones_own_password_leaves_one_event_without_the_password(
    client: Client,
) -> None:
    user = logged_in(client)

    client.post(PASSWORD_PAGE, change_form())

    [event] = password_events()
    assert (event.actor, event.target_id) == (user, str(user.pk))
    assert event.data == {"user": str(user.public_id), "usable": True}
    user.refresh_from_db()
    for secret in (TEST_PASSWORD, NEW_PASSWORD, user.password):
        assert secret not in str(event.data)


@pytest.mark.django_db
def test_no_log_line_carries_the_passwords(
    client: Client, caplog: pytest.LogCaptureFixture
) -> None:
    logged_in(client)
    caplog.set_level(logging.DEBUG)

    client.post(PASSWORD_PAGE, change_form())
    client.post(PASSWORD_PAGE, change_form(current="a wrong guess at it"))

    for secret in (TEST_PASSWORD, NEW_PASSWORD, "a wrong guess at it"):
        assert secret not in caplog.text


@pytest.mark.django_db
def test_changing_ones_own_password_ends_the_users_other_sessions(client: Client) -> None:
    logged_in(client)
    other_device = Client()
    other_device.force_login(User.objects.get())

    client.post(PASSWORD_PAGE, change_form())

    assert SESSION_KEY in client.session
    assert other_device.get(reverse("accounts:organisations")).status_code == 302


@pytest.mark.django_db
def test_a_wrong_current_password_is_refused_on_the_page_and_changes_nothing(
    client: Client,
) -> None:
    user = logged_in(client)

    response = client.post(PASSWORD_PAGE, change_form(current="not my password"))

    assert response.status_code == 200
    assert "incorrectly" in response.content.decode()
    user.refresh_from_db()
    assert user.check_password(TEST_PASSWORD)
    assert password_events() == []


@pytest.mark.django_db
def test_a_weak_new_password_is_refused_on_the_page(client: Client) -> None:
    user = logged_in(client)

    response = client.post(PASSWORD_PAGE, change_form(new="12345678"))

    assert response.status_code == 200
    user.refresh_from_db()
    assert user.check_password(TEST_PASSWORD)


@pytest.mark.django_db
def test_an_anonymous_visitor_is_sent_to_log_in(client: Client) -> None:
    response = client.get(PASSWORD_PAGE)

    assert response.status_code == 302
    assert response["Location"].startswith(reverse("accounts:login"))


@pytest.mark.django_db
def test_a_post_without_the_csrf_token_is_refused() -> None:
    client = Client(enforce_csrf_checks=True)
    user = logged_in(client)

    response = client.post(PASSWORD_PAGE, change_form())

    assert response.status_code == 403
    user.refresh_from_db()
    assert user.check_password(TEST_PASSWORD)


@pytest.mark.django_db
def test_the_service_checks_the_current_password_itself() -> None:
    user = make_user(password=TEST_PASSWORD)

    with pytest.raises(WrongPasswordError):
        services.change_own_password(
            RequestFactory().post(PASSWORD_PAGE), user, "not my password", NEW_PASSWORD
        )

    assert user.check_password(TEST_PASSWORD)
    assert password_events() == []


@pytest.mark.django_db
def test_the_service_refuses_a_deactivated_user() -> None:
    user = make_user(password=TEST_PASSWORD, is_active=False)

    with pytest.raises(WrongPasswordError):
        services.change_own_password(
            RequestFactory().post(PASSWORD_PAGE), user, TEST_PASSWORD, NEW_PASSWORD
        )


@pytest.mark.django_db
def test_the_service_refuses_a_weak_password() -> None:
    user = make_user(password=TEST_PASSWORD)

    with pytest.raises(WeakPasswordError):
        services.change_own_password(
            RequestFactory().post(PASSWORD_PAGE), user, TEST_PASSWORD, "12345678"
        )


@pytest.mark.django_db
def test_a_wrong_current_password_on_the_page_is_a_failed_login(client: Client) -> None:
    user = logged_in(client)
    failures: list[dict[str, object]] = []

    def count(**kwargs: object) -> None:
        failures.append(kwargs)

    user_login_failed.connect(count)
    try:
        client.post(PASSWORD_PAGE, change_form(current="not my password"))
        client.post(PASSWORD_PAGE, change_form())
    finally:
        user_login_failed.disconnect(count)

    [failure] = failures
    assert failure["credentials"] == {"username": user.email, "password": "********************"}
    assert failure["request"] is not None
