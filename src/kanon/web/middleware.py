"""Middleware that every request passes through before any view."""

from collections.abc import Callable
from typing import Final

from django.conf import settings
from django.http import HttpRequest, HttpResponse
from django.utils.translation import gettext as _

# Room for what a request carries besides the file: multipart boundaries, each part's headers
# and the form's other fields (the CSRF token, a title, a language).
REQUEST_BODY_MARGIN_BYTES: Final = 1024 * 1024


# Everything a page loads comes from this server, and nothing is inline: a script or a style that
# reached a page through a document's text would not run. The directives after the first do not
# fall back to it. `data:` images are not allowed; the API documentation page loses the arrow it
# draws in select boxes, and works.
CONTENT_SECURITY_POLICY: Final = "; ".join(
    (
        "default-src 'self'",
        "object-src 'none'",
        "base-uri 'none'",
        "form-action 'self'",
        "frame-ancestors 'none'",
    )
)
# Browser features no page of Kanon uses, denied to every origin, this one included.
PERMISSIONS_POLICY: Final = ", ".join(
    f"{feature}=()"
    for feature in (
        "accelerometer",
        "autoplay",
        "bluetooth",
        "camera",
        "display-capture",
        "geolocation",
        "gyroscope",
        "hid",
        "magnetometer",
        "microphone",
        "midi",
        "payment",
        "publickey-credentials-get",
        "screen-wake-lock",
        "serial",
        "usb",
        "web-share",
        "xr-spatial-tracking",
    )
)


class SecurityHeadersMiddleware:
    """Sets the two headers Django 5.2 has no setting for on every answer, the admin's and the
    API documentation page's included. Django's own middleware sets `X-Content-Type-Options`,
    `Referrer-Policy` and `X-Frame-Options` (`kanon.config.settings`)."""

    def __init__(self, get_response: Callable[[HttpRequest], HttpResponse]) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        response = self.get_response(request)
        response["Content-Security-Policy"] = CONTENT_SECURITY_POLICY
        response["Permissions-Policy"] = PERMISSIONS_POLICY
        return response


class RequestBodyLimitMiddleware:
    """Answers 413 to a request whose `Content-Length` exceeds the upload limit plus a margin,
    before anything reads its body.

    Django spools a multipart body to its temporary directory as soon as anything reads
    `request.POST`, which `CsrfViewMiddleware` does before the view checks the login: without
    this, an anonymous client could make the server write a body of any size to disk. The
    declared length is enough: Django never reads past it, so a client that understates it
    sends a body Django cuts short, and a request with no `Content-Length` (a chunked body) is
    read as empty. The reverse proxy should refuse such a request first (the operator runbook
    sets its limit); this holds when it does not.

    The guard holds because Kanon runs under WSGI only (gunicorn, `kanon.config.wsgi`), where
    the request's stream is cut to the declared length before any middleware runs. Django's
    ASGI handler instead reads the whole body to a temporary file first, so an ASGI entry point
    would have no such guard; there is none.

    The limit is the one for a single file (`KANON_UPLOAD_MAX_BYTES`), so one request of the
    upload form carries files adding up to that much at most. A packed catalogue bundle (16 MiB
    at most) fits under the default; an operator who lowers the upload limit below that lowers
    the bundle's with it.
    """

    def __init__(self, get_response: Callable[[HttpRequest], HttpResponse]) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        if _declared_length(request) > settings.KANON_UPLOAD_MAX_BYTES + REQUEST_BODY_MARGIN_BYTES:
            return HttpResponse(
                _("The request is too large. Upload fewer or smaller files at a time."),
                status=413,
                content_type="text/plain; charset=utf-8",
            )
        return self.get_response(request)


def _declared_length(request: HttpRequest) -> int:
    """The request's `Content-Length`, read as Django reads it: absent or malformed is 0."""
    try:
        return int(request.META.get("CONTENT_LENGTH") or 0)
    except ValueError:
        return 0
