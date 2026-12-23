from django.test import Client
from django.urls import reverse


def test_home_page_renders_with_skip_link_and_vendored_htmx(client: Client) -> None:
    response = client.get(reverse("web:home"))

    assert response.status_code == 200
    html = response.content.decode()
    assert 'href="#main"' in html
    assert "/static/web/htmx.min.js" in html
    assert "/static/web/kanon.css" in html
