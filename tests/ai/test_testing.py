"""The fake models tests use: deterministic, and served through the whole gateway path."""

import math

import pytest

from kanon.ai import gateway
from kanon.ai.models import ModelRole
from kanon.ai.testing import EchoChat, FixedReranker, HashEmbedder, use_fake_models
from kanon.audit import actions
from kanon.audit.models import AuditEvent
from tests.ai.expected import active, active_embed


def cosine(left: list[float], right: list[float]) -> float:
    return sum(a * b for a, b in zip(left, right, strict=True))


def test_the_hash_embedder_gives_the_same_unit_vector_for_the_same_text() -> None:
    first, again, empty = HashEmbedder(64).embed(["Backup policy", "Backup policy", ""])
    assert first == again
    assert math.isclose(sum(value * value for value in first), 1.0)
    assert math.isclose(sum(value * value for value in empty), 1.0)


def test_a_text_whose_words_cancel_out_still_gets_a_deterministic_unit_vector() -> None:
    # "w8" and "w40" hash to the same coordinate of 384 with opposite signs.
    vector, again = HashEmbedder(384).embed(["w8 w40", "w8 w40"])
    assert vector == again
    assert math.isclose(sum(value * value for value in vector), 1.0)


def test_texts_sharing_words_are_closer_than_texts_sharing_none() -> None:
    query, related, unrelated = HashEmbedder().embed(
        ["backup and recovery policy", "the recovery policy for backups", "annual staff party"]
    )
    assert cosine(query, related) > cosine(query, unrelated)


def test_the_fixed_reranker_scores_by_document_text() -> None:
    reranker = FixedReranker({"relevant": 0.9}, default=0.1)
    assert reranker.rerank("query", ["other", "relevant"]) == [0.1, 0.9]


def test_echo_chat_replies_with_the_user_message() -> None:
    assert EchoChat().complete("system", "user message", 10) == "user message"


@pytest.mark.django_db
def test_the_fakes_serve_every_role_through_the_gateway() -> None:
    with use_fake_models(dimensions=16) as fakes:
        fakes.reranker.scores = {"relevant": 0.8}
        [vector] = gateway.embed_passages(active_embed(), ["text"])
        reranking = gateway.rerank(active(ModelRole.RERANK), "query", ["relevant", "other"])
        explanation = gateway.explain(active(ModelRole.CHAT), "system", "why", 20)
    assert len(vector) == 16
    assert reranking.scores == [0.8, 0.0]
    assert explanation.text == "why"
    assert AuditEvent.objects.filter(action=actions.MODEL_CALLED).count() == 3
