"""Declares the audit origin of every request (`kanon.audit.origins`)."""

from collections.abc import Callable

from django.http import HttpRequest, HttpResponse

from kanon.audit.origins import Origin, declared_origin


class AuditOriginMiddleware:
    """Runs each request with origin `web` declared. The API declares `api` inside it for the
    requests it serves (`kanon.api.router.build_api`)."""

    def __init__(self, get_response: Callable[[HttpRequest], HttpResponse]) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        with declared_origin(Origin.WEB):
            return self.get_response(request)
