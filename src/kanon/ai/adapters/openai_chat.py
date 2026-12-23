"""`OpenAICompatibleChat`: the OpenAI chat completions wire format, non-streaming.

`POST {base}/chat/completions` with a system and a user message; the reply is
`choices[0].message.content`. `max_tokens` is the parameter OpenAI-compatible servers (vLLM,
Ollama, llama.cpp server, Mistral, OpenRouter) accept.
"""

from django.utils.translation import gettext as _
from pydantic import BaseModel

from kanon.ai.adapters import reply_limits
from kanon.ai.errors import ProviderResponseError
from kanon.ai.http import Endpoint, post_json


class _Message(BaseModel, strict=True):
    content: str


class _Choice(BaseModel, strict=True):
    message: _Message


class _CompletionReply(BaseModel, strict=True):
    choices: list[_Choice]


class OpenAICompatibleChat:
    """Asks one model of an OpenAI-compatible endpoint for a reply. The reply is untrusted text:
    the caller shows it escaped and never parses it (docs/ARCHITECTURE.md section 6)."""

    def __init__(self, endpoint: Endpoint, model: str) -> None:
        self._endpoint = endpoint
        self._model = model

    def complete(self, system: str, user: str, max_tokens: int) -> str:
        reply = post_json(
            self._endpoint,
            "/chat/completions",
            {
                "model": self._model,
                "messages": [
                    {"role": "system", "content": system},
                    {"role": "user", "content": user},
                ],
                "max_tokens": max_tokens,
                "stream": False,
            },
            _CompletionReply,
            reply_limits.chat_reply(max_tokens),
        )
        if not reply.choices:
            raise ProviderResponseError(_("the reply holds no message."))
        return reply.choices[0].message.content
