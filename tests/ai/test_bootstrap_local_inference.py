"""`manage.py bootstrap_local_inference`: the provider and embed profile for the bundled
inference container."""

from io import StringIO

import pytest
from django.core.management import CommandError, call_command

from kanon.ai.models import ModelProfile, ModelRole, Provider
from kanon.ai.residency import Region
from kanon.audit.models import AuditEvent
from kanon.audit.origins import Origin

pytestmark = pytest.mark.django_db


def bootstrap(*args: str) -> str:
    out = StringIO()
    call_command("bootstrap_local_inference", *args, stdout=out)
    return out.getvalue()


def test_it_creates_an_enabled_local_provider_and_an_inactive_embed_profile() -> None:
    bootstrap()

    provider = Provider.objects.get()
    profile = ModelProfile.objects.get()
    assert (provider.region, provider.is_enabled, provider.region_attested_by) == (
        Region.LOCAL,
        True,
        None,
    )
    assert provider.base_url == "http://127.0.0.1:8080/v1"
    assert (profile.role, profile.is_active, profile.dimensions) == (ModelRole.EMBED, False, None)


def test_the_profile_carries_the_prefixes_the_model_card_documents() -> None:
    bootstrap()

    profile = ModelProfile.objects.get()
    assert (profile.model_name, profile.query_prefix, profile.passage_prefix) == (
        "intfloat/multilingual-e5-small",
        "query: ",
        "passage: ",
    )


def test_it_prints_what_it_did() -> None:
    printed = bootstrap("--base-url", "http://127.0.0.1:18080/v1")

    assert "http://127.0.0.1:18080/v1" in printed
    assert "intfloat/multilingual-e5-small" in printed
    assert "Test connection" in printed


def test_a_second_run_changes_nothing_and_says_why() -> None:
    bootstrap()

    with pytest.raises(CommandError, match="already exists"):
        bootstrap()

    assert (Provider.objects.count(), ModelProfile.objects.count()) == (1, 1)


def test_its_audit_events_have_origin_cli() -> None:
    bootstrap()

    assert set(AuditEvent.objects.values_list("origin", flat=True)) == {Origin.CLI}
