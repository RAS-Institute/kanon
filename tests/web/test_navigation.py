"""The navigation links each page shows follow the one statement of each rule, not the
raw flags."""

import pytest
from django.test import Client
from django.urls import reverse

from kanon.accounts.models import User
from tests.factories import make_user, make_validator

VALIDATION = reverse("catalogue:validation")
MODEL_PROVIDERS = reverse("ai:status")


def links_seen_by(client: Client, user: User) -> str:
    client.force_login(user)
    return client.get(reverse("catalogue:browse")).content.decode()


@pytest.mark.django_db
def test_a_staff_validator_is_shown_the_validation_and_model_provider_links(
    client: Client,
) -> None:
    page = links_seen_by(client, make_validator())

    assert f'href="{VALIDATION}"' in page
    assert f'href="{MODEL_PROVIDERS}"' in page


@pytest.mark.django_db
def test_a_validator_who_is_not_staff_is_shown_neither_staff_link(client: Client) -> None:
    page = links_seen_by(client, make_user(is_validator=True))

    assert f'href="{VALIDATION}"' not in page
    assert f'href="{MODEL_PROVIDERS}"' not in page


@pytest.mark.django_db
def test_every_logged_in_user_is_shown_the_link_to_change_their_password(
    client: Client,
) -> None:
    page = links_seen_by(client, make_user())

    assert f'href="{reverse("accounts:password")}"' in page


@pytest.mark.django_db
def test_an_anonymous_visitor_is_shown_no_staff_link(client: Client) -> None:
    page = client.get(reverse("web:home")).content.decode()

    assert f'href="{VALIDATION}"' not in page
    assert f'href="{MODEL_PROVIDERS}"' not in page
