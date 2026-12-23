"""The HTTP client the adapters use to reach a provider, and the one way they post to it.

`build_client` connects only to an address `urlcheck.validate_base_url` judged, follows no
redirect and ignores proxy settings from the environment, so a request goes where the check
said it would, and nowhere else.

A provider is another trust domain, so its reply is bounded: `post_json` reads it as a
stream, refuses one larger than the caller's maximum before holding more than that, asks for
it uncompressed and refuses a compressed one (a small compressed body can expand to any size),
and shuts the connection down when the call's deadline passes.
"""

import socket
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any, Final, Self

import httpx
from django.utils.translation import gettext as _
from pydantic import BaseModel, ValidationError

from kanon.ai.errors import ProviderResponseError, ProviderTransientError
from kanon.ai.urlcheck import IpAddress

_CONNECT_TIMEOUT_SECONDS: Final = 5.0
_WRITE_TIMEOUT_SECONDS: Final = 30.0

_TOO_MANY_REQUESTS: Final = 429
_SERVER_ERROR: Final = 500


@dataclass(frozen=True)
class Deadline:
    """When a whole gateway call, every request and retry of it, must end: a moment on the
    monotonic clock, so that no change of the wall clock moves it.

    httpx bounds each read, not a whole reply: a provider that sends its status line, a header
    line or a piece of body just inside each read's timeout is never timed out. So every
    timeout of a request is cut to the time left when it starts, and the connection is shut
    down when the deadline passes (`_DeadlineWatch`), which ends the read waiting on it: a
    call ends by its deadline, however the provider spreads its reply.
    """

    seconds: float
    ends_at: float

    @classmethod
    def starting_now(cls, seconds: float) -> Self:
        return cls(seconds=seconds, ends_at=time.monotonic() + seconds)

    def remaining(self) -> float:
        return self.ends_at - time.monotonic()


@dataclass(frozen=True)
class Endpoint:
    """Where and how to reach a provider: its base URL, its API key (None when it takes none),
    the addresses its host was checked to resolve to, how long to wait for each read of its
    reply, and the deadline of the call."""

    base_url: str
    api_key: str | None = field(repr=False)
    addresses: frozenset[IpAddress]
    read_timeout_seconds: float
    deadline: Deadline


def build_client(endpoint: Endpoint) -> httpx.Client:
    """A client for the endpoint, pinned to one of its checked addresses, whose every timeout
    ends by the call's deadline."""
    headers = {"Accept-Encoding": "identity"}
    if endpoint.api_key is not None:
        headers["Authorization"] = f"Bearer {endpoint.api_key}"
    host = httpx.URL(endpoint.base_url).host
    left = max(endpoint.deadline.remaining(), 0.0)
    return httpx.Client(
        base_url=endpoint.base_url,
        headers=headers,
        timeout=httpx.Timeout(
            connect=min(_CONNECT_TIMEOUT_SECONDS, left),
            read=min(endpoint.read_timeout_seconds, left),
            write=min(_WRITE_TIMEOUT_SECONDS, left),
            pool=min(_CONNECT_TIMEOUT_SECONDS, left),
        ),
        follow_redirects=False,
        trust_env=False,
        transport=_PinnedTransport(host, _first(endpoint.addresses)),
    )


def post_json[Reply: BaseModel](
    endpoint: Endpoint,
    path: str,
    body: dict[str, object],
    reply_type: type[Reply],
    max_reply_bytes: int,
) -> Reply:
    """POST `body` as JSON to `path` under the base URL and return the reply, validated.
    A reply longer than `max_reply_bytes` is refused.

    Raises `ProviderTransientError` for what may pass on a retry, `ProviderResponseError` for
    the rest. Neither carries the body sent or received: either may hold document text. For the
    same reason neither chains the error it replaces (`from None`): a logged traceback prints
    the whole chain, and pydantic's message quotes the start of the reply it refused.
    """
    content = _post(endpoint, path, body, max_reply_bytes)
    try:
        return reply_type.model_validate_json(content)
    except ValidationError:
        raise ProviderResponseError(_("the reply is not in the expected format.")) from None


def _post(endpoint: Endpoint, path: str, body: dict[str, object], max_reply_bytes: int) -> bytes:
    _refuse_past(endpoint.deadline)
    with _DeadlineWatch.over(endpoint.deadline) as watch:
        try:
            with (
                build_client(endpoint) as client,
                client.stream("POST", path, json=body, extensions={"trace": watch.trace}) as reply,
            ):
                _refuse_unsuccessful(reply)
                return _bounded_body(reply, max_reply_bytes, endpoint.deadline)
        except httpx.HTTPError as error:
            # An exchange the watch cut at the deadline ends with a broken connection; its
            # reason is the deadline, not the connection.
            failure = _past(endpoint.deadline) if watch.has_cut else _http_failure(error)
            raise failure from None


def _http_failure(error: httpx.HTTPError) -> ProviderTransientError | ProviderResponseError:
    if isinstance(error, httpx.TimeoutException):
        return ProviderTransientError(_("the request timed out."))
    if isinstance(error, httpx.TransportError):
        return ProviderTransientError(_("the connection could not be made or was lost."))
    # What remains (a redirect loop, a body that cannot be decoded) cannot come from this
    # client, which follows no redirect and reads the body raw: kept so that no httpx error
    # escapes as anything but a provider error.
    return ProviderResponseError(_("the reply could not be read."))


class _DeadlineWatch:
    """Shuts a call's connection down once its deadline passes, from a timer thread.

    The socket is learnt from httpx's `trace` request extension when the connection is made.
    Shutting it down (not closing it, which would free its descriptor for reuse while a read
    still holds it) ends the read waiting on it at once, wherever the reply is: status line,
    headers or body.
    """

    def __init__(self, deadline: Deadline) -> None:
        self._lock = threading.Lock()
        self._socket: socket.socket | None = None
        self.has_cut = False
        self._timer = threading.Timer(max(deadline.remaining(), 0.0), self._cut)
        self._timer.daemon = True

    @classmethod
    @contextmanager
    def over(cls, deadline: Deadline) -> Iterator[Self]:
        watch = cls(deadline)
        watch._timer.start()
        try:
            yield watch
        finally:
            watch._timer.cancel()

    def trace(self, event: str, info: dict[str, Any]) -> None:
        """httpx's trace callback; `info` is typed Any by httpcore, which calls it."""
        if event == "connection.connect_tcp.complete":
            with self._lock:
                self._socket = info["return_value"].get_extra_info("socket")
                if self.has_cut:
                    self._shut_down()

    def _cut(self) -> None:
        with self._lock:
            self.has_cut = True
            self._shut_down()

    def _shut_down(self) -> None:
        if self._socket is None:
            return
        try:
            self._socket.shutdown(socket.SHUT_RDWR)
        except OSError:
            # The exchange already ended and closed its socket: nothing is left to cut.
            return


def _bounded_body(response: httpx.Response, max_bytes: int, deadline: Deadline) -> bytes:
    """The raw reply, read piece by piece; refused once it would exceed `max_bytes` or the
    deadline has passed. Read raw because the reply was asked for uncompressed: a decoder would
    expand each piece before it could be counted."""
    if response.headers.get("Content-Encoding", "identity").strip().lower() != "identity":
        raise ProviderResponseError(_("the reply is compressed, which Kanon did not ask for."))
    declared = response.headers.get("Content-Length", "")
    if declared.isdigit() and int(declared) > max_bytes:
        raise _too_large(max_bytes)
    content = bytearray()
    for piece in response.iter_raw():
        if len(content) + len(piece) > max_bytes:
            raise _too_large(max_bytes)
        content += piece
        _refuse_past(deadline)
    return bytes(content)


def _too_large(max_bytes: int) -> ProviderResponseError:
    return ProviderResponseError(
        _("the reply is larger than the %(bytes)d bytes it may hold.") % {"bytes": max_bytes}
    )


def _refuse_past(deadline: Deadline) -> None:
    if deadline.remaining() <= 0:
        raise _past(deadline)


def _past(deadline: Deadline) -> ProviderResponseError:
    return ProviderResponseError(
        _("the call did not end within its deadline of %(seconds)d seconds.")
        % {"seconds": deadline.seconds}
    )


def _refuse_unsuccessful(response: httpx.Response) -> None:
    status = response.status_code
    if status == _TOO_MANY_REQUESTS or status >= _SERVER_ERROR:
        raise ProviderTransientError(
            _("the provider answered HTTP %(status)d.") % {"status": status}
        )
    if response.is_redirect:
        raise ProviderResponseError(
            _("the provider answered with a redirect (HTTP %(status)d), which is not followed.")
            % {"status": status}
        )
    if not response.is_success:
        raise ProviderResponseError(
            _("the provider refused the request with HTTP %(status)d.") % {"status": status}
        )


def _first(addresses: frozenset[IpAddress]) -> IpAddress:
    # A fixed choice among the checked addresses, so that the same answer from the resolver
    # gives the same connection; IPv4 first, then by value.
    return min(addresses, key=lambda address: (address.version, int(address)))


class _PinnedTransport(httpx.BaseTransport):
    """Sends each request to `address` instead of resolving `host` again. The Host header and
    the TLS server name stay `host`, so virtual hosting and certificate checks work as if the
    name had been resolved. The client is built for one endpoint and posts only paths under its
    base URL, so every request it sends is for `host`."""

    def __init__(self, host: str, address: IpAddress) -> None:
        self._host = host
        self._address = address
        self._inner = httpx.HTTPTransport(trust_env=False)

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        request.url = request.url.copy_with(host=str(self._address))
        request.extensions = {**request.extensions, "sni_hostname": self._host}
        return self._inner.handle_request(request)

    def close(self) -> None:
        self._inner.close()
