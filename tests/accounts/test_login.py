import pytest
from asgiref.sync import async_to_sync
from django.contrib.auth import SESSION_KEY
from django.test import Client
from django.urls import reverse

from kanon.accounts.models import User
from tests.factories import TEST_PASSWORD, make_user


@pytest.mark.django_db
def test_user_logs_in_with_email_and_password(client: Client) -> None:
    user = make_user("person@example.org", password=TEST_PASSWORD)

    response = client.post(
        reverse("accounts:login"), {"username": "person@example.org", "password": TEST_PASSWORD}
    )

    assert response.status_code == 302
    assert response["Location"] == reverse("accounts:organisations")
    assert client.session[SESSION_KEY] == str(user.pk)


@pytest.mark.django_db
def test_login_with_the_address_in_another_case_reaches_the_same_account(
    client: Client,
) -> None:
    user = make_user("Person@example.org", password=TEST_PASSWORD)

    response = client.post(
        reverse("accounts:login"), {"username": "PERSON@EXAMPLE.ORG", "password": TEST_PASSWORD}
    )

    assert response.status_code == 302
    assert client.session[SESSION_KEY] == str(user.pk)


@pytest.mark.django_db
def test_asynchronous_login_finds_the_account_in_another_case() -> None:
    user = make_user("Person@example.org")

    assert async_to_sync(User.objects.aget_by_natural_key)("PERSON@example.org") == user


@pytest.mark.django_db
def test_wrong_password_does_not_log_in(client: Client) -> None:
    make_user("person@example.org", password=TEST_PASSWORD)

    response = client.post(
        reverse("accounts:login"), {"username": "person@example.org", "password": "wrong"}
    )

    assert response.status_code == 200
    assert SESSION_KEY not in client.session


@pytest.mark.django_db
def test_passwords_are_hashed_with_argon2() -> None:
    user = make_user(password=TEST_PASSWORD)

    assert user.password.startswith("argon2$")


@pytest.mark.django_db
def test_logout_ends_the_session(client: Client) -> None:
    client.force_login(make_user())

    response = client.post(reverse("accounts:logout"))

    assert response.status_code == 302
    assert SESSION_KEY not in client.session
