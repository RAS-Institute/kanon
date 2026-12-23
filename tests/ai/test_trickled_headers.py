"""A provider that trickles its response headers is cut off at the call's deadline.

httpx bounds each read, and a header line that arrives inside each read's timeout keeps the
reply alive past any deadline; respx cannot fake that, because it hands httpx whole headers.
So these tests talk to a real socket server on the loopback address, in a thread.
"""

import dataclasses
import ipaddress
import socket
import threading
import time
from collections.abc import Iterator
from typing import Final

import pytest
from pydantic import BaseModel

from kanon.ai.errors import ProviderResponseError
from kanon.ai.gateway import probe
from kanon.ai.http import Deadline, Endpoint, post_json
from kanon.ai.models import AdapterKind, ModelRole
from kanon.ai.services_test_connection import run_connection_test
from kanon.audit import actions
from kanon.audit.models import AuditEvent
from tests.factories import make_active_profile, make_user

LOOPBACK: Final = "127.0.0.1"
SECONDS_PER_HEADER_LINE: Final = 0.2
# Without the cut, a call would wait for all these lines: far past every deadline below.
HEADER_LINES: Final = 40
READ_TIMEOUT_SECONDS: Final = 0.5
DEADLINE_SECONDS: Final = 1.0


class _Reply(BaseModel):
    pass


def _trickle_headers(listener: socket.socket, stop: threading.Event) -> None:
    connection, _address = listener.accept()
    with connection:
        connection.recv(65536)
        try:
            connection.sendall(b"HTTP/1.1 200 OK\r\n")
            for line in range(HEADER_LINES):
                if stop.wait(SECONDS_PER_HEADER_LINE):
                    return
                connection.sendall(f"X-Line-{line}: x\r\n".encode())
            connection.sendall(b"Content-Length: 2\r\n\r\n{}")
        except OSError:
            return  # the client shut the connection down: what the test waits for


@pytest.fixture
def trickling_server() -> Iterator[int]:
    """The port of a server that answers one request with a header line every 0.2 s."""
    stop = threading.Event()
    with socket.create_server((LOOPBACK, 0)) as listener:
        server = threading.Thread(target=_trickle_headers, args=(listener, stop), daemon=True)
        server.start()
        yield listener.getsockname()[1]
        stop.set()
        server.join(timeout=5)


def test_a_reply_whose_headers_trickle_is_refused_at_the_deadline(trickling_server: int) -> None:
    endpoint = Endpoint(
        base_url=f"http://{LOOPBACK}:{trickling_server}",
        api_key=None,
        addresses=frozenset({ipaddress.ip_address(LOOPBACK)}),
        read_timeout_seconds=READ_TIMEOUT_SECONDS,
        deadline=Deadline.starting_now(DEADLINE_SECONDS),
    )
    started = time.monotonic()

    with pytest.raises(ProviderResponseError, match="deadline of 1 seconds"):
        post_json(endpoint, "/embeddings", {}, _Reply, max_reply_bytes=1024)

    assert time.monotonic() - started < DEADLINE_SECONDS + READ_TIMEOUT_SECONDS


@pytest.mark.django_db
def test_a_connection_test_whose_headers_trickle_ends_by_its_deadline_and_is_audited(
    trickling_server: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        probe,
        "PROBE_LIMITS",
        dataclasses.replace(
            probe.PROBE_LIMITS,
            read_timeout_seconds=READ_TIMEOUT_SECONDS,
            deadline_seconds=DEADLINE_SECONDS,
        ),
    )
    profile = make_active_profile(
        ModelRole.EMBED, AdapterKind.OPENAI_COMPATIBLE, f"http://{LOOPBACK}:{trickling_server}/v1"
    )
    started = time.monotonic()

    result = run_connection_test(make_user(is_staff=True), profile)

    assert time.monotonic() - started < DEADLINE_SECONDS + READ_TIMEOUT_SECONDS
    assert not result.succeeded
    assert "deadline" in result.error
    assert AuditEvent.objects.filter(action=actions.MODEL_PROFILE_CONNECTION_TESTED).exists()
    event = AuditEvent.objects.filter(action=actions.MODEL_CALLED).order_by("id").last()
    assert event is not None
    assert event.data["outcome"] == "provider_unavailable"
