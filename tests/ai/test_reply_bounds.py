"""A provider's reply is bounded in size and the whole call in time: an oversized reply is
refused before it is held, and a slow one is cut at the call's deadline, each with its audit
event. The clock is a fake one the provider's reply advances, so no test waits."""

import time
from collections.abc import Iterator

import httpx
import pytest
import respx

from kanon.ai import gateway
from kanon.ai.errors import ProviderUnavailableError
from kanon.ai.models import AdapterKind, ModelProfile, ModelRole
from kanon.ai.services_test_connection import run_connection_test
from kanon.audit import actions
from kanon.audit.models import AuditEvent
from tests.ai.expected import active_embed
from tests.factories import make_active_profile, make_user

pytestmark = pytest.mark.django_db

BASE_URL = "http://127.0.0.1:8001/v1"
EMBEDDINGS = BASE_URL + "/embeddings"
LARGE_PIECE = b" " * 65536
# The work calls' deadline (`WORK_CALL_LIMITS`) and the connection test's (`PROBE_LIMITS`).
WORK_DEADLINE_SECONDS = 300
PROBE_DEADLINE_SECONDS = 15


class FakeClock:
    """A monotonic clock that moves only when told."""

    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


class EndlessReply(httpx.SyncByteStream):
    """A reply that never ends, each piece arriving `seconds_per_piece` after the last."""

    def __init__(
        self, clock: FakeClock, piece: bytes = LARGE_PIECE, seconds_per_piece: float = 0.0
    ) -> None:
        self.clock = clock
        self.piece = piece
        self.seconds_per_piece = seconds_per_piece
        self.pieces_sent = 0

    def __iter__(self) -> Iterator[bytes]:
        while True:
            self.clock.now += self.seconds_per_piece
            self.pieces_sent += 1
            yield self.piece


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> FakeClock:
    fake = FakeClock()
    monkeypatch.setattr(time, "monotonic", fake)
    monkeypatch.setattr(time, "sleep", lambda seconds: setattr(fake, "now", fake.now + seconds))
    return fake


def embed_profile() -> ModelProfile:
    return make_active_profile(
        ModelRole.EMBED, AdapterKind.OPENAI_COMPATIBLE, BASE_URL, dimensions=4
    )


def last_call_outcome() -> str:
    event = AuditEvent.objects.filter(action=actions.MODEL_CALLED).order_by("id").last()
    assert event is not None
    return str(event.data["outcome"])


def test_an_oversized_reply_is_refused_before_it_is_held(clock: FakeClock) -> None:
    embed_profile()
    reply = EndlessReply(clock)
    with respx.mock() as router:
        route = router.post(EMBEDDINGS).mock(return_value=httpx.Response(200, stream=reply))
        with pytest.raises(ProviderUnavailableError, match="larger than"):
            gateway.embed_passages(active_embed(), ["text"])

    # One text of 4 dimensions may take the 64 KiB envelope and a little more: two pieces.
    assert reply.pieces_sent <= 3
    assert route.call_count == 1
    assert last_call_outcome() == "provider_unavailable"


def test_a_reply_declaring_an_oversized_length_is_refused_before_any_is_read(
    clock: FakeClock,
) -> None:
    embed_profile()
    reply = EndlessReply(clock)
    oversized = httpx.Response(200, headers={"Content-Length": str(10**9)}, stream=reply)
    with respx.mock() as router:
        router.post(EMBEDDINGS).mock(return_value=oversized)
        with pytest.raises(ProviderUnavailableError, match="larger than"):
            gateway.embed_passages(active_embed(), ["text"])

    assert reply.pieces_sent == 0
    assert last_call_outcome() == "provider_unavailable"


def test_a_trickled_reply_is_cut_off_at_the_deadline(clock: FakeClock) -> None:
    embed_profile()
    # Pieces too small to reach the size limit before the deadline: a byte every 100 s.
    reply = EndlessReply(clock, piece=b" ", seconds_per_piece=100.0)
    started = clock.now
    with respx.mock() as router:
        route = router.post(EMBEDDINGS).mock(return_value=httpx.Response(200, stream=reply))
        with pytest.raises(ProviderUnavailableError, match="deadline"):
            gateway.embed_passages(active_embed(), ["text"])

    assert clock.now - started <= WORK_DEADLINE_SECONDS + 100
    assert route.call_count == 1
    assert last_call_outcome() == "provider_unavailable"


def test_no_retry_starts_that_could_not_end_by_the_deadline(clock: FakeClock) -> None:
    embed_profile()

    def slow_busy_reply(_request: httpx.Request) -> httpx.Response:
        clock.now += WORK_DEADLINE_SECONDS - 0.5
        return httpx.Response(429)

    with respx.mock() as router:
        route = router.post(EMBEDDINGS).mock(side_effect=slow_busy_reply)
        with pytest.raises(ProviderUnavailableError, match="429"):
            gateway.embed_passages(active_embed(), ["text"])

    assert route.call_count == 1


def test_every_timeout_of_a_request_ends_by_the_deadline(clock: FakeClock) -> None:
    embed_profile()

    def nearly_out_of_time(_request: httpx.Request) -> httpx.Response:
        clock.now += WORK_DEADLINE_SECONDS - 2
        return httpx.Response(500)

    with respx.mock() as router:
        route = router.post(EMBEDDINGS).mock(side_effect=nearly_out_of_time)
        with pytest.raises(ProviderUnavailableError):
            gateway.embed_passages(active_embed(), ["text"])

    second = route.calls[1].request.extensions["timeout"]
    assert max(second.values()) <= 1.0


def test_a_trickled_connection_test_ends_by_its_deadline_and_is_audited(
    clock: FakeClock,
) -> None:
    profile = embed_profile()
    reply = EndlessReply(clock, piece=b" ", seconds_per_piece=5.0)
    started = clock.now
    with respx.mock() as router:
        router.post(EMBEDDINGS).mock(return_value=httpx.Response(200, stream=reply))
        result = run_connection_test(make_user(is_staff=True), profile)

    assert not result.succeeded
    assert "deadline" in result.error
    assert clock.now - started <= PROBE_DEADLINE_SECONDS + 5
    assert AuditEvent.objects.filter(action=actions.MODEL_PROFILE_CONNECTION_TESTED).exists()
