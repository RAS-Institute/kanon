from kanon.config import wsgi


def test_wsgi_entry_point_exposes_an_application() -> None:
    assert callable(wsgi.application)
