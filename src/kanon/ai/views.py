"""Staff pages for model providers and profiles: the status panel, the provider pages, the
profile pages and the connection test.

These are not organisation pages: providers and profiles are shared configuration, and only
active staff reach them. Every change goes through `kanon.ai.services` (or
`services_test_connection`), which check the acting user again and record the audit event.
"""

import dataclasses
from typing import Any, ClassVar
from uuid import UUID

from django import forms
from django.contrib import messages
from django.http import HttpRequest, HttpResponse, HttpResponseRedirect
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse_lazy
from django.utils.functional import Promise
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy
from django.views import View
from django.views.generic import TemplateView

from kanon.accounts.middleware import current_user
from kanon.ai import residency, services
from kanon.ai.errors import AiError
from kanon.ai.forms import AddProviderForm, EditProviderForm, ModelProfileForm, RegionForm
from kanon.ai.models import ModelProfile, Provider
from kanon.ai.selectors import active_profiles, model_profiles, providers
from kanon.ai.services import ProviderDetails
from kanon.ai.services_test_connection import ConnectionTestResult, run_connection_test
from kanon.web.django_bases import FormView
from kanon.web.mixins import StaffRequiredMixin


class StatusView(StaffRequiredMixin, TemplateView):
    """The active profile of each role and the residency policy in force."""

    template_name = "ai/status.html"

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context = super().get_context_data(**kwargs)
        context["active_profiles"] = active_profiles()
        context["policy"] = residency.policy()
        return context


class ProviderListView(StaffRequiredMixin, TemplateView):
    template_name = "ai/providers.html"

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context = super().get_context_data(**kwargs)
        context["providers"] = providers()
        return context


class ModelProfileListView(StaffRequiredMixin, TemplateView):
    template_name = "ai/profiles.html"

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context = super().get_context_data(**kwargs)
        context["profiles"] = model_profiles()
        return context


class _ServiceFormView(StaffRequiredMixin, FormView[forms.Form]):
    """A form whose valid data goes to one service. A refusal by the service shows on the form
    with its reason, and nothing is changed."""

    template_name = "ai/form.html"
    heading: ClassVar[Promise]

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context = super().get_context_data(**kwargs)
        context["heading"] = self.heading
        return context

    def form_valid(self, form: forms.Form) -> HttpResponse:
        try:
            done = self.perform(form)
        except AiError as error:
            form.add_error(None, str(error))
            return self.form_invalid(form)
        messages.success(self.request, done)
        return super().form_valid(form)

    def perform(self, form: Any) -> str:
        """Call the service; return the message that says what was done."""
        raise NotImplementedError


class AddProviderView(_ServiceFormView):
    form_class = AddProviderForm
    heading = gettext_lazy("Add a provider")
    success_url = reverse_lazy("ai:providers")

    def perform(self, form: AddProviderForm) -> str:
        provider = services.create_provider(
            current_user(self.request),
            form.details(),
            region=form.declared_region(),
            api_key=form.entered_api_key(),
        )
        return _("Added provider %(name)s.") % {"name": provider.name}


def _provider(provider_id: UUID) -> Provider:
    return get_object_or_404(providers(), public_id=provider_id)


class _ProviderMixin(StaffRequiredMixin):
    kwargs: dict[str, Any]

    def provider(self) -> Provider:
        return _provider(self.kwargs["provider_id"])


class EditProviderView(_ProviderMixin, _ServiceFormView):
    form_class = EditProviderForm
    heading = gettext_lazy("Edit a provider")
    success_url = reverse_lazy("ai:providers")

    def get_initial(self) -> dict[str, Any]:
        # The API key is not among the details, so it is never an initial value.
        return dataclasses.asdict(ProviderDetails.of(self.provider()))

    def perform(self, form: EditProviderForm) -> str:
        provider = services.update_provider(
            current_user(self.request),
            self.provider(),
            form.details(),
            new_api_key=form.entered_api_key(),
            declared_region=form.declared_region(),
        )
        saved = _("Saved provider %(name)s.") % {"name": provider.name}
        if "base_url" not in form.changed_data:
            return saved
        if form.entered_api_key() is None:
            return saved + " " + _("Its base URL changed, so it now has no stored API key.")
        return saved + " " + _("Its base URL changed; the API key you entered is stored for it.")


class AttestRegionView(_ProviderMixin, _ServiceFormView):
    form_class = RegionForm
    heading = gettext_lazy("Declare where a provider is hosted")
    success_url = reverse_lazy("ai:providers")

    def get_initial(self) -> dict[str, Any]:
        provider = self.provider()
        return {"region": provider.region, "base_url": provider.base_url}

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context = super().get_context_data(**kwargs)
        context["provider"] = self.provider()
        return context

    def perform(self, form: RegionForm) -> str:
        provider = services.attest_region(
            current_user(self.request),
            self.provider(),
            form.declared_region(),
            base_url=form.cleaned_data["base_url"],
        )
        return _("Recorded your declaration of the region of provider %(name)s.") % {
            "name": provider.name
        }


class _ActionView(StaffRequiredMixin, View):
    """A button that calls one service and returns to `return_to` with a message saying what
    was done or why it was refused."""

    return_to: ClassVar[str]

    def post(self, request: HttpRequest, **kwargs: UUID) -> HttpResponseRedirect:
        try:
            done = self.perform(**kwargs)
        except AiError as error:
            messages.error(request, str(error))
        else:
            messages.success(request, done)
        return redirect(self.return_to)

    def perform(self, **kwargs: UUID) -> str:
        """Call the service; return the message that says what was done."""
        raise NotImplementedError


class EnableProviderView(_ActionView):
    return_to = "ai:providers"

    def perform(self, **kwargs: UUID) -> str:
        provider = _provider(kwargs["provider_id"])
        enabled = dataclasses.replace(ProviderDetails.of(provider), is_enabled=True)
        services.update_provider(current_user(self.request), provider, enabled)
        return _("Enabled provider %(name)s.") % {"name": provider.name}


class DisableProviderView(_ActionView):
    """A disabled provider is never called, whatever profiles of it are active."""

    return_to = "ai:providers"

    def perform(self, **kwargs: UUID) -> str:
        provider = _provider(kwargs["provider_id"])
        disabled = dataclasses.replace(ProviderDetails.of(provider), is_enabled=False)
        services.update_provider(current_user(self.request), provider, disabled)
        return _("Disabled provider %(name)s.") % {"name": provider.name}


class AddModelProfileView(_ServiceFormView):
    form_class = ModelProfileForm
    heading = gettext_lazy("Add a model profile")
    success_url = reverse_lazy("ai:profiles")

    def perform(self, form: ModelProfileForm) -> str:
        profile = services.create_profile(current_user(self.request), form.details())
        return _("Added model profile %(profile)s. Test its connection before activating it.") % {
            "profile": profile
        }


def _profile(profile_id: UUID) -> ModelProfile:
    return get_object_or_404(model_profiles(), public_id=profile_id)


class ActivateModelProfileView(_ActionView):
    return_to = "ai:profiles"

    def perform(self, **kwargs: UUID) -> str:
        profile = services.activate_profile(
            current_user(self.request), _profile(kwargs["profile_id"])
        )
        return _("Activated %(profile)s.") % {"profile": profile}


class DeactivateModelProfileView(_ActionView):
    return_to = "ai:profiles"

    def perform(self, **kwargs: UUID) -> str:
        profile = services.deactivate_profile(
            current_user(self.request), _profile(kwargs["profile_id"])
        )
        return _("Deactivated %(profile)s.") % {"profile": profile}


class ConnectionTestView(StaffRequiredMixin, View):
    """Runs the profile's connection test and shows its result as a message on the list."""

    def post(self, request: HttpRequest, profile_id: UUID) -> HttpResponseRedirect:
        profile = _profile(profile_id)
        result = run_connection_test(current_user(request), profile)
        if result.succeeded:
            messages.success(request, _succeeded_message(profile, result))
        elif result.refused:
            messages.error(
                request,
                _(
                    "The connection test of %(profile)s was refused before any call, and the "
                    "profile is as it was: %(error)s"
                )
                % {"profile": profile, "error": result.error},
            )
        else:
            messages.error(
                request,
                _("The connection test of %(profile)s did not succeed after %(ms)d ms: %(error)s")
                % {"profile": profile, "ms": result.duration_ms, "error": result.error},
            )
        return redirect("ai:profiles")


def _succeeded_message(profile: ModelProfile, result: ConnectionTestResult) -> str:
    done = _("The connection test of %(profile)s succeeded in %(ms)d ms.") % {
        "profile": profile,
        "ms": result.duration_ms,
    }
    if result.dimensions is not None:
        return done + " " + _("It returns %(n)d dimensions.") % {"n": result.dimensions}
    if result.score is not None:
        return done + " " + _("It scored the test pair %(score).4f.") % {"score": result.score}
    return done + " " + _("Machine-generated reply: %(reply)s") % {"reply": result.reply}
