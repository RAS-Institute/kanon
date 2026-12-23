"""The security headers of every answer, and how long a login lasts."""

from datetime import timedelta

import pytest
from django.contrib.sessions.models import Session
from django.test import Client
from django.urls import reverse
from django.utils import timezone
from pytest_django import Settings

from kanon.accounts.permissions import Role
from tests.factories import (
    TEST_PASSWORD,
    make_membership,
    make_organisation,
    make_superuser,
    make_user,
)

LOGIN = reverse("accounts:login")
ORGANISATIONS = reverse("accounts:organisations")

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize(
    ("path", "status"),
    [
        ("/", 200),
        ("/healthz", 200),
        ("/accounts/lockouts/", 200),
        ("/admin/accounts/user/", 200),
        ("/api/v1/docs", 200),
        ("/api/v1/whoami", 401),
        ("/no-such-page/", 404),
    ],
)
def test_every_answer_carries_the_security_headers(client: Client, path: str, status: int) -> None:
    client.force_login(make_superuser())

    response = client.get(path)

    assert response.status_code == status
    policy = response["Content-Security-Policy"].split("; ")
    assert "default-src 'self'" in policy
    assert "frame-ancestors 'none'" in policy
    assert "unsafe" not in response["Content-Security-Policy"]
    assert response["Referrer-Policy"] == "same-origin"
    assert response["X-Content-Type-Options"] == "nosniff"
    assert "camera=()" in response["Permissions-Policy"].split(", ")


def test_a_request_refused_before_any_view_carries_the_headers_too(
    client: Client, settings: Settings
) -> None:
    settings.KANON_UPLOAD_MAX_BYTES = 1

    response = client.post(LOGIN, {"username": "x" * (2 * 1024 * 1024)})

    assert response.status_code == 413
    assert "default-src 'self'" in response["Content-Security-Policy"]


def test_logging_in_changes_the_session_key(client: Client) -> None:
    """A session key planted in the browser before the login is worth nothing after it."""
    user = make_user(password=TEST_PASSWORD)
    session = client.session
    session["planted"] = True
    session.save()
    before = session.session_key

    client.post(LOGIN, {"username": user.email, "password": TEST_PASSWORD})

    assert client.get(ORGANISATIONS).status_code == 200
    assert client.session.session_key != before
    assert not Session.objects.filter(session_key=before).exists()


def test_nothing_done_in_a_session_moves_its_end(client: Client) -> None:
    organisation = make_organisation()
    user = make_user(password=TEST_PASSWORD, is_staff=True)
    make_membership(user, organisation, Role.OWNER)
    client.force_login(user)
    end = Session.objects.get().expire_date

    switched = client.post(
        reverse("accounts:switch-organisation", args=[organisation.public_id]), follow=True
    )
    after_switch = Session.objects.get().expire_date
    client.post(reverse("accounts:create-organisation"), {"name": "New", "slug": "new"})
    changed = {"new_password1": "a quite different passphrase"}
    changed["new_password2"] = changed["new_password1"]
    client.post(reverse("accounts:password"), {"old_password": TEST_PASSWORD, **changed})

    assert organisation.name in switched.content.decode()
    user.refresh_from_db()
    assert user.check_password(changed["new_password1"])
    assert (after_switch, Session.objects.get().expire_date) == (end, end)


def test_logging_in_again_starts_twelve_new_hours(client: Client) -> None:
    user = make_user()
    client.force_login(user)
    first = Session.objects.get().expire_date

    client.force_login(user)

    assert Session.objects.get().expire_date > first


def test_a_login_lasts_twelve_hours_on_the_server_too(client: Client) -> None:
    client.force_login(make_user())
    session = Session.objects.get()
    lasts = session.expire_date - timezone.now()

    # As the server would find it once the twelve hours are over, whatever the browser kept.
    Session.objects.update(expire_date=timezone.now())

    assert timedelta(hours=11, minutes=59) < lasts <= timedelta(hours=12)
    assert client.get(ORGANISATIONS).status_code == 302
