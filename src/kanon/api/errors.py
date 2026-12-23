"""API errors and the one shape every error response takes: `{"error": {"code", "message"}}`.

`code` is stable and meant for programs; `message` is for people and may be translated.
"""

from django.http import Http404, HttpRequest, HttpResponse
from django.utils.translation import gettext as _
from ninja import NinjaAPI
from ninja.errors import AuthenticationError, HttpError, ValidationError


class ApiError(HttpError):
    """An HTTP error with a stable code."""

    def __init__(self, status_code: int, code: str, message: str) -> None:
        super().__init__(status_code, message)
        self.code = code

    def body(self) -> dict[str, dict[str, object]]:
        """The response body. A subclass may add keys to the error, never remove one."""
        return error_body(self.code, self.message)


class ScopeRequiredError(ApiError):
    """The token is valid but does not carry the scope the route needs."""

    def __init__(self, scope: str) -> None:
        super().__init__(
            403, "scope_required", _("This token lacks the scope %(scope)s.") % {"scope": scope}
        )


def error_body(code: str, message: str) -> dict[str, dict[str, object]]:
    return {"error": {"code": code, "message": message}}


def install_error_handlers(api: NinjaAPI) -> None:
    """Replace django-ninja's default handlers, whose bodies are `{"detail": ...}`, with ones
    that answer in Kanon's error shape. Any other exception is left to Django, which logs it
    and returns a 500 page without detail."""

    def respond(request: HttpRequest, status: int, code: str, message: str) -> HttpResponse:
        return api.create_response(request, error_body(code, message), status=status)

    @api.exception_handler(ApiError)
    def api_error(request: HttpRequest, error: ApiError) -> HttpResponse:
        return api.create_response(request, error.body(), status=error.status_code)

    @api.exception_handler(AuthenticationError)
    def unauthenticated(request: HttpRequest, _error: AuthenticationError) -> HttpResponse:
        return respond(request, 401, "unauthenticated", _("A valid API token is required."))

    @api.exception_handler(HttpError)
    def http_error(request: HttpRequest, error: HttpError) -> HttpResponse:
        return respond(request, error.status_code, f"http_{error.status_code}", error.message)

    @api.exception_handler(Http404)
    def not_found(request: HttpRequest, _error: Http404) -> HttpResponse:
        return respond(request, 404, "not_found", _("Not found."))

    @api.exception_handler(ValidationError)
    def invalid_request(request: HttpRequest, error: ValidationError) -> HttpResponse:
        return respond(request, 422, "invalid_request", _describe_validation(error))


def _describe_validation(error: ValidationError) -> str:
    problems = (
        f"{'.'.join(str(part) for part in problem.get('loc', ()))}: {problem.get('msg', '')}"
        for problem in error.errors
    )
    return _("The request is not valid. %(problems)s") % {"problems": "; ".join(problems)}
