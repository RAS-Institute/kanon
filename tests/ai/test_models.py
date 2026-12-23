"""Invariants the database holds for providers and model profiles."""

import pytest
from django.db import IntegrityError

from kanon.ai.models import ModelProfile, ModelRole, Provider
from tests.factories import make_model_profile, make_provider


@pytest.mark.django_db
def test_the_database_refuses_a_second_active_profile_for_a_role() -> None:
    provider = make_provider()
    make_model_profile(provider, ModelRole.EMBED)
    ModelProfile.objects.update(is_active=True)
    second = make_model_profile(provider, ModelRole.EMBED)

    with pytest.raises(IntegrityError, match="ai_modelprofile_one_active_per_role"):
        ModelProfile.objects.filter(pk=second.pk).update(is_active=True)


@pytest.mark.django_db
def test_each_role_may_have_its_own_active_profile() -> None:
    provider = make_provider()
    for role in ModelRole:
        make_model_profile(provider, role)

    ModelProfile.objects.update(is_active=True)

    assert ModelProfile.objects.filter(is_active=True).count() == len(ModelRole)


@pytest.mark.django_db
def test_the_database_refuses_an_unknown_region() -> None:
    provider = make_provider()

    with pytest.raises(IntegrityError, match="ai_provider_region_valid"):
        Provider.objects.filter(pk=provider.pk).update(region="somewhere")
