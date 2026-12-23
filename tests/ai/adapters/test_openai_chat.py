"""The OpenAI-compatible chat adapter: its request, and the replies it refuses."""

import json

import httpx
import pytest
import respx

from kanon.ai import gateway
from kanon.ai.errors import ProviderUnavailableError
from kanon.ai.models import AdapterKind, ModelRole
from tests.ai.adapters.cases import BASE_URL
from tests.ai.expected import active
from tests.factories import make_active_profile

pytestmark = pytest.mark.django_db
URL = BASE_URL + "/chat/completions"


def test_a_system_and_a_user_message_are_sent_without_streaming() -> None:
    profile = make_active_profile(ModelRole.CHAT, AdapterKind.OPENAI_COMPATIBLE, BASE_URL)
    reply = {"choices": [{"index": 0, "message": {"role": "assistant", "content": "Short."}}]}
    with respx.mock() as router:
        route = router.post(URL).mock(return_value=httpx.Response(200, json=reply))
        answer = gateway.explain(active(ModelRole.CHAT), "Be brief.", "Why?", 64)
    assert answer.text == "Short."
    assert json.loads(route.calls.last.request.content) == {
        "model": profile.model_name,
        "messages": [
            {"role": "system", "content": "Be brief."},
            {"role": "user", "content": "Why?"},
        ],
        "max_tokens": 64,
        "stream": False,
    }


def test_a_reply_without_a_choice_is_refused() -> None:
    make_active_profile(ModelRole.CHAT, AdapterKind.OPENAI_COMPATIBLE, BASE_URL)
    with respx.mock() as router:
        router.post(URL).mock(return_value=httpx.Response(200, json={"choices": []}))
        with pytest.raises(ProviderUnavailableError, match="no message"):
            gateway.explain(active(ModelRole.CHAT), "Be brief.", "Why?", 64)
