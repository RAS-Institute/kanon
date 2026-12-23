"""Model providers and the model profiles that give each role (embed, rerank, chat) its model.

Both are provider configuration, a record of origin (docs/ARCHITECTURE.md section 4), shared by
every organisation and changed only by staff through `kanon.ai.services`.
"""

import uuid

from django.conf import settings
from django.db import models
from django.utils.translation import gettext_lazy as _

from kanon.ai.residency import Region


class AdapterKind(models.TextChoices):
    """The wire format a provider speaks; `ai.registry` gives each member its adapter. A provider
    that speaks one of these formats is added by configuration, not code (docs/ARCHITECTURE.md
    section 6)."""

    OPENAI_COMPATIBLE = "openai_compatible", _("OpenAI-compatible (embeddings and chat)")
    TEI_RERANK = "tei_rerank", _("Text Embeddings Inference reranker")
    COHERE_COMPATIBLE_RERANK = "cohere_compatible_rerank", _("Cohere-compatible reranker")


class ModelRole(models.TextChoices):
    EMBED = "embed", _("Embed")
    RERANK = "rerank", _("Rerank")
    CHAT = "chat", _("Chat")


class Provider(models.Model):
    """An endpoint Kanon may send text to, with the region the operator declares for it.

    The API key is stored encrypted and is read and written only by `kanon.ai.secrets`; it is
    not editable through a form, so no form, admin page or template can show it.
    """

    public_id = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    name = models.CharField(_("name"), max_length=100, unique=True)
    adapter_kind = models.CharField(_("adapter kind"), max_length=40, choices=AdapterKind.choices)
    base_url = models.CharField(_("base URL"), max_length=500)
    # Empty when the provider takes no key (a local server, typically).
    api_key_encrypted = models.TextField(blank=True, default="", editable=False)
    region = models.CharField(_("declared region"), max_length=20, choices=Region.choices)
    region_attested_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        editable=False,
        related_name="+",
    )
    region_attested_at = models.DateTimeField(null=True, editable=False)
    is_enabled = models.BooleanField(_("enabled"), default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("name", "id")
        constraints = (
            models.CheckConstraint(
                condition=models.Q(adapter_kind__in=AdapterKind.values),
                name="ai_provider_adapter_kind_valid",
            ),
            models.CheckConstraint(
                condition=models.Q(region__in=Region.values), name="ai_provider_region_valid"
            ),
        )

    def __str__(self) -> str:
        return self.name


class ModelProfile(models.Model):
    """A model of a provider, configured for one role. At most one profile per role is active,
    and the database enforces it.

    A profile names the model at the endpoint its provider had when the profile was created. When
    the provider's base URL or wire format changes, the profile is retired for good
    (`endpoint_changed`): the new endpoint may serve another model under the same name, so it needs
    a new profile, whose new identity gives it a new embedding space. The database refuses a retired
    profile that is active.
    """

    public_id = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    provider = models.ForeignKey(Provider, on_delete=models.PROTECT, related_name="profiles")
    role = models.CharField(_("role"), max_length=20, choices=ModelRole.choices)
    model_name = models.CharField(_("model name"), max_length=200)
    dimensions = models.PositiveIntegerField(_("dimensions"), null=True, blank=True)
    query_prefix = models.CharField(_("query prefix"), max_length=100, blank=True)
    passage_prefix = models.CharField(_("passage prefix"), max_length=100, blank=True)
    max_batch = models.PositiveIntegerField(_("largest batch"))
    max_input_chars = models.PositiveIntegerField(_("longest input, in characters"))
    is_active = models.BooleanField(_("active"), default=False, editable=False)
    endpoint_changed = models.BooleanField(
        _("retired: its provider's endpoint changed"), default=False, editable=False
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("role", "model_name", "id")
        constraints = (
            models.UniqueConstraint(
                fields=("role",),
                condition=models.Q(is_active=True),
                name="ai_modelprofile_one_active_per_role",
            ),
            models.CheckConstraint(
                condition=models.Q(role__in=ModelRole.values), name="ai_modelprofile_role_valid"
            ),
            models.CheckConstraint(
                condition=models.Q(max_batch__gte=1, max_input_chars__gte=1)
                & (models.Q(dimensions__isnull=True) | models.Q(dimensions__gte=1)),
                name="ai_modelprofile_sizes_positive",
            ),
            models.CheckConstraint(
                condition=~models.Q(is_active=True, endpoint_changed=True),
                name="ai_modelprofile_retired_never_active",
            ),
        )

    def __str__(self) -> str:
        return f"{self.model_name} ({self.role})"
