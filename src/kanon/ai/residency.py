"""The residency policy: which providers' declared regions may receive passages
(docs/ARCHITECTURE.md constraint 4).

Kanon cannot detect where an endpoint is hosted. The operator declares each provider's region
and is responsible for that declaration; this module only refuses what the declaration and the
policy together do not allow.
"""

from enum import StrEnum
from typing import TYPE_CHECKING, Final

from django.conf import settings
from django.db import models
from django.utils.translation import gettext_lazy as _

from kanon.ai.errors import ResidencyViolationError

if TYPE_CHECKING:
    from kanon.ai.models import Provider


class Region(models.TextChoices):
    """Where the operator declares a provider's endpoint is hosted."""

    LOCAL = "local", _("Local (this machine or the operator's own network)")
    EU = "eu", _("European Union")
    NON_EU = "non_eu", _("Outside the European Union")
    UNKNOWN = "unknown", _("Unknown")


class ResidencyPolicy(StrEnum):
    """The values of KANON_AI_RESIDENCY. The settings module refuses any other value at
    startup (`settings.AI_RESIDENCY_POLICIES`)."""

    EU_ONLY = "eu_only"
    ANY = "any"


# An allowlist, not a denylist: `unknown`, and any region added later, is refused under
# `eu_only` until someone decides otherwise here.
_REGIONS_ALLOWED_UNDER_EU_ONLY: Final = frozenset({Region.LOCAL, Region.EU})


def policy() -> ResidencyPolicy:
    """The policy in force, read from the settings at each call."""
    return ResidencyPolicy(settings.KANON_AI_RESIDENCY)


def check(provider: "Provider") -> None:
    """Raise `ResidencyViolationError` unless the policy allows the provider's declared region.

    The one statement of the rule: called when a model profile is activated and again on every
    call to a model, so a policy or region changed after activation still takes effect.
    """
    current = policy()
    if current is ResidencyPolicy.ANY or provider.region in _REGIONS_ALLOWED_UNDER_EU_ONLY:
        return
    raise ResidencyViolationError(provider.name, provider.region, current)
