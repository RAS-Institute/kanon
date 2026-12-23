"""Use cases for model providers and profiles: staff only, and each change audited.

Every service checks the acting user itself, so that a caller other than a view (a management
command, a test, a shell) cannot skip the check (docs/ARCHITECTURE.md section 10), and records one
audit event in the same transaction as the change it makes. No event carries an API key, plain or
encrypted; an event says only whether a key was given or replaced.
"""

from dataclasses import asdict, dataclass
from typing import Any, Final, Self

from django.db import transaction
from django.utils import timezone

from kanon.accounts.models import User
from kanon.accounts.services import is_staff_or_operator
from kanon.ai import gateway, residency
from kanon.ai.errors import (
    AdapterKindUnsupportedError,
    ConnectionTestRequiredError,
    DeclaredEndpointChangedError,
    ProfileEndpointChangedError,
    ProviderDisabledError,
    ProviderNameInUseError,
    RegionDeclarationRequiredError,
    StaffRequiredError,
)
from kanon.ai.models import AdapterKind, ModelProfile, ModelRole, Provider
from kanon.ai.residency import Region
from kanon.ai.secrets import has_api_key, set_api_key
from kanon.ai.selectors import active_profile
from kanon.ai.urlcheck import validate_base_url
from kanon.audit import actions
from kanon.audit import services as audit


@dataclass(frozen=True)
class ProviderDetails:
    """What staff edit on a provider, apart from its API key and its declared region, which
    are given to the services beside them."""

    name: str
    adapter_kind: AdapterKind
    base_url: str
    is_enabled: bool = False

    @classmethod
    def of(cls, provider: Provider) -> Self:
        return cls(
            name=provider.name,
            adapter_kind=AdapterKind(provider.adapter_kind),
            base_url=provider.base_url,
            is_enabled=provider.is_enabled,
        )


def require_staff(actor: User | None) -> None:
    """Raise unless the actor is active staff, or the operator at the server's command line
    (`kanon.accounts.services.is_staff_or_operator`, the rule `accounts` applies too). No
    actor from any other origin is refused. Also checked by
    `kanon.ai.services_test_connection`."""
    if not is_staff_or_operator(actor):
        raise StaffRequiredError


def create_provider(
    actor: User | None, details: ProviderDetails, *, region: Region, api_key: str | None
) -> Provider:
    """Create a provider. Giving its region is declaring it, so the actor is recorded as the
    one who attested the region."""
    require_staff(actor)
    validate_base_url(details.base_url, region)
    if Provider.objects.filter(name=details.name).exists():
        raise ProviderNameInUseError(details.name)
    provider = Provider(**asdict(details))
    _attest(provider, actor, region)
    set_api_key(provider, api_key)
    with transaction.atomic():
        provider.save()
        audit.record(
            actor,
            actions.PROVIDER_CREATED,
            provider,
            {
                "provider": str(provider.public_id),
                "details": asdict(details),
                "region": str(region),
                "has_api_key": api_key is not None,
            },
            None,
        )
    return provider


def update_provider(
    actor: User | None,
    provider: Provider,
    details: ProviderDetails,
    *,
    new_api_key: str | None = None,
    declared_region: Region | None = None,
) -> Provider:
    """Give the provider these details, the new API key when one is given, and the actor's
    declaration of its region when one is given. Records one event naming each detail that
    changed, and none when nothing did; a declaration has its own event. Refused when the new
    adapter kind cannot serve the role of one of the provider's profiles.

    The stored region was declared for the stored base URL, and the stored key was given to it. So a
    new base URL is refused without a new declaration, and never keeps the stored key: `new_api_key`
    replaces it, and None then removes it. While the base URL stays the same, None keeps the stored
    key.

    A new base URL or adapter kind is another endpoint, which no test of the provider's profiles has
    reached and which may serve another model under the same name: in the same transaction, its
    active profiles are deactivated, its embed profiles' dimensions are cleared, and every profile
    of it is retired, so that the new endpoint is served only by a new profile, whose new identity
    gives it a new embedding space (`activate_profile` refuses a retired profile)."""
    require_staff(actor)
    validate_base_url(details.base_url, declared_region or provider.region)
    with transaction.atomic():
        stored = Provider.objects.select_for_update().get(pk=provider.pk)
        _require_applicable(details, stored)
        before, after = asdict(ProviderDetails.of(stored)), asdict(details)
        changes = {
            name: {"from": before[name], "to": value}
            for name, value in after.items()
            if before[name] != value
        }
        if "base_url" in changes and declared_region is None:
            raise RegionDeclarationRequiredError(stored.name)
        if changes or new_api_key is not None:
            _save_changes(actor, stored, changes, new_api_key)
        if declared_region is not None:
            _declare_region(actor, stored, declared_region)
    return stored


def _require_applicable(details: ProviderDetails, stored: Provider) -> None:
    if details.name != stored.name and Provider.objects.filter(name=details.name).exists():
        raise ProviderNameInUseError(details.name)
    for role in stored.profiles.values_list("role", flat=True).distinct():
        _require_servable(details.adapter_kind, ModelRole(role))


def _save_changes(
    actor: User | None,
    stored: Provider,
    changes: dict[str, dict[str, Any]],
    new_api_key: str | None,
) -> None:
    for name, change in changes.items():
        setattr(stored, name, change["to"])
    key_removed = "base_url" in changes and new_api_key is None and has_api_key(stored)
    if key_removed or new_api_key is not None:
        set_api_key(stored, new_api_key)
    stored.save()
    moved = bool(_ENDPOINT_DETAILS & changes.keys())
    retired = _retire_profiles(actor, stored) if moved else []
    audit.record(
        actor,
        actions.PROVIDER_UPDATED,
        stored,
        {
            "provider": str(stored.public_id),
            "changes": changes,
            "api_key_replaced": new_api_key is not None,
            "api_key_removed": key_removed,
            "profiles_retired": retired,
        },
        None,
    )


# The details that decide which endpoint, speaking which wire format, a call reaches.
_ENDPOINT_DETAILS: Final = frozenset({"base_url", "adapter_kind"})


def _retire_profiles(actor: User | None, provider: Provider) -> list[str]:
    """Deactivate the provider's active profiles, each with its own audit event, clear the
    dimensions of its embed profiles, and retire the profiles not yet retired; return the
    public ids of those."""
    profiles = ModelProfile.objects.select_for_update().filter(provider=provider)
    for active in profiles.filter(is_active=True):
        deactivate_profile(actor, active)
    profiles.filter(role=ModelRole.EMBED).update(dimensions=None)
    newly_retired = profiles.filter(endpoint_changed=False)
    retired = [str(public_id) for public_id in newly_retired.values_list("public_id", flat=True)]
    newly_retired.update(endpoint_changed=True)
    return retired


def attest_region(
    actor: User | None, provider: Provider, region: Region, *, base_url: str
) -> Provider:
    """Record the actor's declaration of where the endpoint at `base_url` is hosted, and when.

    Kanon cannot verify the declaration; the operator is responsible for it. The base URL is
    checked against the declared region first, so declaring a `local` provider `eu` is refused
    while its URL is plain http or private. Refused when the provider no longer has that base
    URL: a declaration is never recorded for an endpoint the actor was not shown.
    """
    require_staff(actor)
    validate_base_url(base_url, region)
    with transaction.atomic():
        stored = Provider.objects.select_for_update().get(pk=provider.pk)
        if stored.base_url != base_url:
            raise DeclaredEndpointChangedError(stored.name)
        _declare_region(actor, stored, region)
    return stored


def _declare_region(actor: User | None, stored: Provider, region: Region) -> None:
    previous = stored.region
    _attest(stored, actor, region)
    stored.save(update_fields=["region", "region_attested_by", "region_attested_at"])
    audit.record(
        actor,
        actions.PROVIDER_REGION_ATTESTED,
        stored,
        {"provider": str(stored.public_id), "from": previous, "to": str(region)},
        None,
    )


def _require_servable(adapter_kind: str, role: ModelRole) -> None:
    if not gateway.adapter_kind_serves(adapter_kind, role):
        raise AdapterKindUnsupportedError(adapter_kind, role)


def _attest(provider: Provider, actor: User | None, region: Region) -> None:
    provider.region = region
    provider.region_attested_by = actor
    provider.region_attested_at = timezone.now()


@dataclass(frozen=True)
class ProfileDetails:
    """What staff give a new model profile. Its dimensions are not among them: the connection
    test measures them (`kanon.ai.services_test_connection`)."""

    provider: Provider
    role: ModelRole
    model_name: str
    # 1 for a chat profile, whose every request holds one conversation.
    max_batch: int
    max_input_chars: int
    query_prefix: str = ""
    passage_prefix: str = ""


def create_profile(actor: User | None, details: ProfileDetails) -> ModelProfile:
    """Create an inactive model profile; refused when its provider's adapter kind cannot serve
    the role. It serves its role only once activated, and an embed profile only after a
    connection test (`activate_profile`)."""
    require_staff(actor)
    _require_servable(details.provider.adapter_kind, details.role)
    with transaction.atomic():
        # vars, not asdict: asdict would deep-copy the provider row.
        profile = ModelProfile.objects.create(**vars(details))
        audit.record(
            actor,
            actions.MODEL_PROFILE_CREATED,
            profile,
            {
                "profile": str(profile.public_id),
                "provider": str(details.provider.public_id),
                "role": details.role,
                "model_name": details.model_name,
                "query_prefix": details.query_prefix,
                "passage_prefix": details.passage_prefix,
                "max_batch": details.max_batch,
                "max_input_chars": details.max_input_chars,
            },
            None,
        )
    return profile


def activate_profile(actor: User | None, profile: ModelProfile) -> ModelProfile:
    """Make the profile the active one of its role, deactivating the role's other active profile in
    the same transaction. Refused when the provider is disabled or its adapter kind cannot serve the
    profile's role, when the profile was retired because its provider's endpoint changed
    (`update_provider`), when the residency policy forbids its declared region (docs/ARCHITECTURE.md
    constraint 4), and for an embed profile without recorded dimensions.

    Only a connection test that passes fills an embed profile's dimensions; a test that made its
    call and failed clears them, and so does a change of its provider's endpoint; no form sets
    them. So recorded dimensions mean that the latest test to call its provider's present
    endpoint passed."""
    require_staff(actor)
    with transaction.atomic():
        stored = (
            ModelProfile.objects.select_for_update().select_related("provider").get(pk=profile.pk)
        )
        if not stored.provider.is_enabled:
            raise ProviderDisabledError(stored.provider.name)
        if stored.endpoint_changed:
            raise ProfileEndpointChangedError(stored.model_name, stored.provider.name)
        _require_servable(stored.provider.adapter_kind, ModelRole(stored.role))
        residency.check(stored.provider)
        if stored.role == ModelRole.EMBED and stored.dimensions is None:
            raise ConnectionTestRequiredError(stored.model_name)
        previous = active_profile(ModelRole(stored.role))
        if previous is not None and previous.pk == stored.pk:
            return stored
        if previous is not None:
            ModelProfile.objects.filter(pk=previous.pk).update(is_active=False)
        stored.is_active = True
        stored.save(update_fields=["is_active"])
        audit.record(
            actor,
            actions.MODEL_PROFILE_ACTIVATED,
            stored,
            {
                "profile": str(stored.public_id),
                "role": stored.role,
                "model_name": stored.model_name,
                "provider": str(stored.provider.public_id),
                "previous_profile": None if previous is None else str(previous.public_id),
            },
            None,
        )
    return stored


def deactivate_profile(actor: User | None, profile: ModelProfile) -> ModelProfile:
    """Take the profile out of service; its role then has no active profile. Nothing changes,
    and nothing is recorded, when it was not active."""
    require_staff(actor)
    with transaction.atomic():
        stored = ModelProfile.objects.select_for_update().get(pk=profile.pk)
        if not stored.is_active:
            return stored
        stored.is_active = False
        stored.save(update_fields=["is_active"])
        audit.record(
            actor,
            actions.MODEL_PROFILE_DEACTIVATED,
            stored,
            {"profile": str(stored.public_id), "role": stored.role},
            None,
        )
    return stored
