"""Read queries over model providers and profiles."""

from django.db.models import QuerySet

from kanon.ai.models import ModelProfile, ModelRole, Provider


def active_profile(role: ModelRole) -> ModelProfile | None:
    """The active profile of the role with its provider, or None when the role is not
    configured."""
    return ModelProfile.objects.select_related("provider").filter(role=role, is_active=True).first()


def active_profiles() -> dict[ModelRole, ModelProfile | None]:
    """Each role, in the order `ModelRole` lists them, with its active profile or None."""
    return {role: active_profile(role) for role in ModelRole}


def providers() -> QuerySet[Provider]:
    return Provider.objects.select_related("region_attested_by")


def model_profiles() -> QuerySet[ModelProfile]:
    return ModelProfile.objects.select_related("provider")
