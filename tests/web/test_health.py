import pytest
from django.test import Client

import kanon


@pytest.mark.django_db
def test_healthz_returns_ok_and_the_version_without_login(client: Client) -> None:
    response = client.get("/healthz")

    assert response.status_code == 200
    assert response.json() == {"status": "ok", "version": kanon.__version__}


@pytest.mark.django_db
def test_healthz_is_not_cached(client: Client) -> None:
    response = client.get("/healthz")

    assert "no-cache" in response["Cache-Control"]


def test_healthz_refuses_post(client: Client) -> None:
    assert client.post("/healthz").status_code == 405
