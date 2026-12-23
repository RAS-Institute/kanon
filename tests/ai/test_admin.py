"""The provider admin: read-only, and never shows an API key."""

import pytest
from cryptography.fernet import Fernet
from django.test import Client
from pytest_django.fixtures import Settings

from kanon.ai.secrets import set_api_key
from tests.factories import make_provider, staff_client

API_KEY = "sk-test-only-not-a-real-key"


@pytest.mark.django_db
def test_the_admin_pages_of_a_provider_never_show_its_api_key(
    client: Client, settings: Settings
) -> None:
    settings.KANON_FERNET_KEY = Fernet.generate_key().decode()
    provider = make_provider()
    set_api_key(provider, API_KEY)
    provider.save()
    staff = staff_client(client)

    for page in ("/admin/ai/provider/", f"/admin/ai/provider/{provider.pk}/change/"):
        response = staff.get(page)
        assert response.status_code == 200
        assert provider.name in response.content.decode()
        assert API_KEY not in response.content.decode()
        assert provider.api_key_encrypted not in response.content.decode()


@pytest.mark.django_db
def test_the_admin_cannot_add_or_delete_a_provider(client: Client) -> None:
    provider = make_provider()
    staff = staff_client(client)

    assert staff.get("/admin/ai/provider/add/").status_code == 403
    assert staff.get(f"/admin/ai/provider/{provider.pk}/delete/").status_code == 403
