"""Staff forms for model providers and profiles.

The API key field is write-only: it renders empty whatever was typed or stored, so no page
ever carries a key back to a browser. A key reaches `kanon.ai.secrets` through the services and
nowhere else.
"""

from typing import Any, Final

from django import forms
from django.utils.translation import gettext_lazy as _

from kanon.ai.models import AdapterKind, ModelRole, Provider
from kanon.ai.residency import Region
from kanon.ai.services import ProfileDetails, ProviderDetails

REGION_DECLARATION = _(
    "I declare that this provider's endpoint is hosted in the region chosen above. Kanon cannot "
    "check where an endpoint is hosted: the residency policy relies on this declaration, and the "
    "operator is responsible for it."
)


class _ApiKeyField(forms.CharField):
    """An optional key in a password input that renders empty, even after a refused
    submission."""

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(required=False, widget=forms.PasswordInput(render_value=False), **kwargs)


class _ProviderForm(forms.Form):
    name = forms.CharField(label=_("Name"), max_length=100)
    adapter_kind = forms.ChoiceField(label=_("Wire format"), choices=AdapterKind.choices)
    base_url = forms.CharField(
        label=_("Base URL"),
        max_length=500,
        help_text=_(
            "For example https://api.example.eu/v1. Plain http is accepted only for a provider "
            "declared local."
        ),
    )
    is_enabled = forms.BooleanField(label=_("Enabled"), required=False)
    api_key = _ApiKeyField(
        label=_("API key"),
        help_text=_("Leave empty for a provider that takes no key. The key is never shown again."),
    )

    def details(self) -> ProviderDetails:
        data = self.cleaned_data
        return ProviderDetails(
            name=data["name"],
            adapter_kind=AdapterKind(data["adapter_kind"]),
            base_url=data["base_url"],
            is_enabled=data["is_enabled"],
        )

    def entered_api_key(self) -> str | None:
        """The key typed, or None when the field was left empty."""
        return self.cleaned_data["api_key"] or None


class _RegionDeclarationFields(forms.Form):
    region = forms.ChoiceField(label=_("Declared region"), choices=Region.choices)
    declaration = forms.BooleanField(label=REGION_DECLARATION)

    def declared_region(self) -> Region:
        return Region(self.cleaned_data["region"])


class AddProviderForm(_RegionDeclarationFields, _ProviderForm):
    """A new provider; the region is declared with it, so the creator attests it."""


class EditProviderForm(_ProviderForm):
    """The region and its declaration are needed only when the base URL changes, and start
    empty: the stored declaration was made for the stored base URL. The service
    refuses the change without them."""

    api_key = _ApiKeyField(
        label=_("New API key"),
        help_text=_(
            "While the base URL stays the same, leave empty to keep the stored key. When the "
            "base URL changes, the stored key is removed and never sent to the new address: "
            "enter the key the new endpoint needs, if it needs one. The stored key is never "
            "shown."
        ),
    )
    region = forms.ChoiceField(
        label=_("Declared region of the new endpoint"),
        choices=[("", _("Not declared again")), *Region.choices],
        required=False,
        help_text=_(
            "Needed when the base URL changes: the region declared before is that of the old "
            "endpoint."
        ),
    )
    declaration = forms.BooleanField(label=REGION_DECLARATION, required=False)

    def clean(self) -> None:
        super().clean()
        if bool(self.cleaned_data.get("region")) != self.cleaned_data.get("declaration", False):
            raise forms.ValidationError(
                _("To declare the region, both choose it and tick the declaration.")
            )

    def declared_region(self) -> Region | None:
        region = self.cleaned_data["region"]
        return Region(region) if region else None


class RegionForm(_RegionDeclarationFields):
    """A new declaration of where an existing provider's endpoint is hosted. It carries the base
    URL the page showed, so that it is not recorded for another."""

    base_url = forms.CharField(widget=forms.HiddenInput)


# A chat call sends one conversation, so a chat profile has no batch size to ask for.
_CHAT_MAX_BATCH: Final = 1


class ModelProfileForm(forms.Form):
    provider = forms.ModelChoiceField(
        label=_("Provider"), queryset=Provider.objects.all(), to_field_name="public_id"
    )
    role = forms.ChoiceField(label=_("Role"), choices=ModelRole.choices)
    model_name = forms.CharField(label=_("Model name"), max_length=200)
    # Not stripped: a prefix such as "query: " ends in a space the model expects.
    query_prefix = forms.CharField(
        label=_("Query prefix"),
        max_length=100,
        required=False,
        strip=False,
        help_text=_(
            "Put before each requirement text sent to an embedding model, if it needs one."
        ),
    )
    passage_prefix = forms.CharField(
        label=_("Passage prefix"),
        max_length=100,
        required=False,
        strip=False,
        help_text=_("Put before each passage sent to an embedding model, if it needs one."),
    )
    max_batch = forms.IntegerField(
        label=_("Largest batch"),
        min_value=1,
        required=False,
        help_text=_(
            "For the embed and rerank roles, which need it: the most texts the provider accepts "
            "in one request. More texts are sent in several requests. Leave empty for the chat "
            "role, which sends one conversation per request."
        ),
    )
    max_input_chars = forms.IntegerField(
        label=_("Longest input, in characters"),
        min_value=1,
        help_text=_(
            "Each longer text is cut to this length, and the cut is counted. Embed: each text "
            "with its prefix. Rerank: the requirement text and each passage. Chat: the "
            "instructions and the message, each."
        ),
    )

    def clean_max_batch(self) -> int:
        # `role` is cleaned first, in field order; it is absent when it was invalid.
        entered: int | None = self.cleaned_data["max_batch"]
        if self.cleaned_data.get("role") == ModelRole.CHAT:
            if entered is not None:
                raise forms.ValidationError(_("Leave this empty: the chat role has no batches."))
            return _CHAT_MAX_BATCH
        if entered is None:
            raise forms.ValidationError(_("Enter the largest batch for this role."))
        return entered

    def details(self) -> ProfileDetails:
        data = self.cleaned_data
        return ProfileDetails(
            provider=data["provider"],
            role=ModelRole(data["role"]),
            model_name=data["model_name"],
            max_batch=data["max_batch"],
            max_input_chars=data["max_input_chars"],
            query_prefix=data["query_prefix"],
            passage_prefix=data["passage_prefix"],
        )
