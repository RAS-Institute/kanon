"""The residency policy: which declared regions each policy lets a provider have."""

import pytest
from django.conf import settings as django_settings
from pytest_django.fixtures import Settings

from kanon.ai import residency
from kanon.ai.errors import ResidencyViolationError
from kanon.ai.models import Provider
from kanon.ai.residency import Region, ResidencyPolicy


def provider_in(region: Region) -> Provider:
    return Provider(name="Example provider", region=region)


@pytest.mark.parametrize(
    ("policy", "region", "allowed"),
    [
        (ResidencyPolicy.EU_ONLY, Region.LOCAL, True),
        (ResidencyPolicy.EU_ONLY, Region.EU, True),
        (ResidencyPolicy.EU_ONLY, Region.NON_EU, False),
        (ResidencyPolicy.EU_ONLY, Region.UNKNOWN, False),
        (ResidencyPolicy.ANY, Region.LOCAL, True),
        (ResidencyPolicy.ANY, Region.EU, True),
        (ResidencyPolicy.ANY, Region.NON_EU, True),
        (ResidencyPolicy.ANY, Region.UNKNOWN, True),
    ],
)
def test_residency_matrix(
    settings: Settings, policy: ResidencyPolicy, region: Region, *, allowed: bool
) -> None:
    settings.KANON_AI_RESIDENCY = policy.value

    if allowed:
        residency.check(provider_in(region))
    else:
        with pytest.raises(ResidencyViolationError):
            residency.check(provider_in(region))


def test_unknown_region_is_refused_under_eu_only_like_non_eu(settings: Settings) -> None:
    settings.KANON_AI_RESIDENCY = "eu_only"

    with pytest.raises(ResidencyViolationError, match="unknown") as refusal:
        residency.check(provider_in(Region.UNKNOWN))

    assert refusal.value.provider_name == "Example provider"


def test_policy_is_read_from_the_settings_at_each_call(settings: Settings) -> None:
    settings.KANON_AI_RESIDENCY = "any"
    assert residency.policy() is ResidencyPolicy.ANY

    settings.KANON_AI_RESIDENCY = "eu_only"
    assert residency.policy() is ResidencyPolicy.EU_ONLY


def test_the_settings_accept_exactly_the_policies_residency_knows() -> None:
    assert set(django_settings.AI_RESIDENCY_POLICIES) == {str(p) for p in ResidencyPolicy}
