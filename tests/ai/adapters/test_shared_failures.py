"""What every adapter shares, run against each through the gateway: retries with backoff on
429, 5xx and timeouts, then `ProviderUnavailableError`; no retry for a reply retrying cannot
mend; no redirect followed."""

import time

import httpx
import pytest
import respx

from kanon.ai.errors import ProviderUnavailableError
from tests.ai.adapters.cases import CASES, AdapterCase

pytestmark = pytest.mark.django_db
each_adapter = pytest.mark.parametrize("case", CASES, ids=[case.name for case in CASES])


def record_sleeps(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    sleeps: list[float] = []
    monkeypatch.setattr(time, "sleep", sleeps.append)
    return sleeps


@each_adapter
def test_a_429_is_retried_after_a_pause_and_the_next_reply_used(
    case: AdapterCase, monkeypatch: pytest.MonkeyPatch
) -> None:
    sleeps = record_sleeps(monkeypatch)
    case.activate()
    with respx.mock() as router:
        route = router.post(case.url).mock(
            side_effect=[httpx.Response(429), httpx.Response(200, json=case.good_reply)]
        )
        assert case.call() == case.expected
    assert route.call_count == 2
    assert sleeps == [1.0]


@each_adapter
def test_three_server_errors_make_the_provider_unavailable(
    case: AdapterCase, monkeypatch: pytest.MonkeyPatch
) -> None:
    sleeps = record_sleeps(monkeypatch)
    profile = case.activate()
    with respx.mock() as router:
        route = router.post(case.url).mock(return_value=httpx.Response(500))
        with pytest.raises(ProviderUnavailableError) as raised:
            case.call()
    assert route.call_count == 3
    assert sleeps == [1.0, 2.0]
    assert raised.value.provider_name == profile.provider.name
    assert "500" in raised.value.reason


@each_adapter
def test_a_timeout_on_every_attempt_makes_the_provider_unavailable(
    case: AdapterCase, monkeypatch: pytest.MonkeyPatch
) -> None:
    record_sleeps(monkeypatch)
    case.activate()
    with respx.mock() as router:
        route = router.post(case.url).mock(side_effect=httpx.ReadTimeout("slow"))
        with pytest.raises(ProviderUnavailableError, match="timed out"):
            case.call()
    assert route.call_count == 3


@each_adapter
def test_a_reply_that_is_not_json_is_refused_without_a_retry(
    case: AdapterCase, monkeypatch: pytest.MonkeyPatch
) -> None:
    record_sleeps(monkeypatch)
    case.activate()
    with respx.mock() as router:
        route = router.post(case.url).mock(return_value=httpx.Response(200, text="<html>"))
        with pytest.raises(ProviderUnavailableError, match="expected format"):
            case.call()
    assert route.call_count == 1


@each_adapter
def test_a_refused_request_is_not_retried(
    case: AdapterCase, monkeypatch: pytest.MonkeyPatch
) -> None:
    record_sleeps(monkeypatch)
    case.activate()
    with respx.mock() as router:
        route = router.post(case.url).mock(return_value=httpx.Response(401))
        with pytest.raises(ProviderUnavailableError, match="401"):
            case.call()
    assert route.call_count == 1


@each_adapter
def test_a_redirect_is_not_followed(case: AdapterCase) -> None:
    case.activate()
    elsewhere = "http://127.0.0.1:8002/v1/collect"
    with respx.mock(assert_all_called=False) as router:
        router.post(case.url).mock(
            return_value=httpx.Response(307, headers={"Location": elsewhere})
        )
        followed = router.post(elsewhere).mock(return_value=httpx.Response(200))
        with pytest.raises(ProviderUnavailableError, match="redirect"):
            case.call()
    assert not followed.called


@each_adapter
def test_a_lost_connection_on_every_attempt_makes_the_provider_unavailable(
    case: AdapterCase, monkeypatch: pytest.MonkeyPatch
) -> None:
    record_sleeps(monkeypatch)
    case.activate()
    with respx.mock() as router:
        route = router.post(case.url).mock(side_effect=httpx.ConnectError("refused"))
        with pytest.raises(ProviderUnavailableError, match="connection"):
            case.call()
    assert route.call_count == 3
