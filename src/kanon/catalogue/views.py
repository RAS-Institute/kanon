"""The validation interface for staff validators, and the read-only catalogue browser.

Validators walk a version's records, accept or reject each, and publish the version; they withdraw a
published version that is wrong. Every decision, publication and withdrawal goes through
`kanon.catalogue.services`, which check the validator's right again. The browser shows any logged-in
user the published versions only; the catalogue is shared by every organisation and holds no
organisation's data, so it needs no current organisation (docs/ARCHITECTURE.md section 5).

Keyboard path: the record page focuses "Accept and next" on load
(`autofocus`), so Enter accepts and opens the next unvalidated record, focused the same way.
When none is left the version page opens with its publish button focused. No script is
involved, so the strict Content-Security-Policy holds.
"""

from dataclasses import asdict, dataclass
from typing import Any, override

from django import forms
from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin
from django.core.exceptions import PermissionDenied
from django.http import Http404, HttpRequest, HttpResponseRedirect
from django.http.response import HttpResponseBase
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.utils.translation import gettext as _
from django.views import View
from django.views.generic import TemplateView

from kanon.accounts.middleware import current_user
from kanon.accounts.models import User
from kanon.catalogue.errors import CatalogueError
from kanon.catalogue.forms import DecisionForm, PublishForm, RecordFilterForm, WithdrawForm
from kanon.catalogue.models import (
    CatalogueVersion,
    NationalLayerVersion,
    NationalProvision,
    RecordType,
    Verdict,
    VersionState,
)
from kanon.catalogue.permissions import is_catalogue_validator
from kanon.catalogue.selectors import (
    RecordValidation,
    ValidatedRecord,
    VersionSummary,
    decision_history,
    evidence_examples_of,
    member_state_of,
    next_unvalidated,
    provisions_of,
    published_layers,
    published_versions,
    quotation_excerpt,
    records_of_catalogue,
    requirements_of,
    validation_state,
    version_summary,
    visible_versions,
)
from kanon.catalogue.services.publish import may_publish, publish, replaced_layer
from kanon.catalogue.services.validate import Reading, decide, may_decide, reading_of
from kanon.catalogue.services.withdraw import withdraw
from kanon.web.posted_forms import posted_form_is_valid

type Version = CatalogueVersion | NationalLayerVersion


@dataclass(frozen=True)
class VersionRow:
    """A version with its validation counts and the forms of what can be done with it now:
    publish it (a draft that `services.publish` would accept once its unvalidated count is
    acknowledged), or withdraw it (a published version). `replaces` is the layer that
    publishing this one would withdraw, which the publish form names."""

    version: Version
    summary: VersionSummary
    publish_form: PublishForm | None
    replaces: NationalLayerVersion | None
    withdraw_form: WithdrawForm | None

    @property
    def publishable(self) -> bool:
        return self.publish_form is not None


@dataclass(frozen=True)
class RecordRow:
    validation: RecordValidation
    url: str
    member_state: str | None


def record_url(catalogue: CatalogueVersion, record: ValidatedRecord) -> str:
    """The validation page of a record of `catalogue` or of a national layer on it."""
    if isinstance(record, NationalProvision):
        layer = record.layer_version
        args = [catalogue.framework, catalogue.version, layer.member_state, layer.version]
        return reverse("catalogue:provision", args=[*args, record.key])
    args = [catalogue.framework, catalogue.version, record.record_type, record.key]
    return reverse("catalogue:record", args=args)


def version_url(catalogue: CatalogueVersion) -> str:
    return reverse("catalogue:validation-version", args=[catalogue.framework, catalogue.version])


def version_row(version: Version) -> VersionRow:
    summary = version_summary(version)
    # Each row's forms get their own element ids: the version page shows several at once.
    auto_id = f"{type(version).__name__.lower()}-{version.pk}-%s"
    publishable = may_publish(version, summary)
    # The form carries the layer the page names, so that the publication refuses if it changed.
    replaces = replaced_layer(version) if publishable else None
    publish_form = PublishForm(
        unvalidated=summary.unvalidated,
        withdraws="" if replaces is None else replaces.version,
        auto_id=auto_id,
    )
    return VersionRow(
        version,
        summary,
        publish_form=publish_form if publishable else None,
        replaces=replaces,
        withdraw_form=(
            WithdrawForm(auto_id=auto_id) if version.state == VersionState.PUBLISHED else None
        ),
    )


class ValidatorRequiredMixin(LoginRequiredMixin):
    """Requires an active staff validator; anyone else logged in gets 403.

    The services check the same right again; this check keeps a refused page from rendering.
    Sets `self.user`.
    """

    user: User

    def dispatch(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponseBase:
        if not request.user.is_authenticated:
            return self.handle_no_permission()
        self.user = current_user(request)
        if not is_catalogue_validator(self.user):
            raise PermissionDenied
        return super().dispatch(request, *args, **kwargs)


class CatalogueVersionMixin(ValidatorRequiredMixin):
    kwargs: dict[str, Any]

    def catalogue_version(self) -> CatalogueVersion:
        return get_object_or_404(
            visible_versions(self.user),
            framework=self.kwargs["framework"],
            version=self.kwargs["version"],
        )

    def layer_version(self, catalogue: CatalogueVersion) -> NationalLayerVersion:
        return get_object_or_404(
            NationalLayerVersion.objects.select_related("catalogue_version"),
            catalogue_version=catalogue,
            member_state=self.kwargs["member_state"],
            version=self.kwargs["layer"],
        )

    def all_records(self, catalogue: CatalogueVersion) -> list[RecordValidation]:
        """Every record a validator walks through: the catalogue's and every layer's on it."""
        return records_of_catalogue(catalogue, catalogue.national_layers.all())


class ValidationVersionListView(ValidatorRequiredMixin, TemplateView):
    template_name = "catalogue/validation_versions.html"

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context = super().get_context_data(**kwargs)
        context["versions"] = [
            (version_row(version), [version_row(layer) for layer in version.national_layers.all()])
            for version in visible_versions(self.user)
        ]
        return context


class ValidationVersionView(CatalogueVersionMixin, TemplateView):
    """A version's records, filtered, with the way into the walk and the publish forms."""

    template_name = "catalogue/validation_version.html"

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context = super().get_context_data(**kwargs)
        catalogue = self.catalogue_version()
        layers = list(catalogue.national_layers.all())
        validations = records_of_catalogue(catalogue, layers)
        filter_form = RecordFilterForm(self.request.GET, [layer.member_state for layer in layers])
        record_filter = filter_form.record_filter()
        following = next_unvalidated(validations, None)
        rows = [version_row(catalogue), *(version_row(layer) for layer in layers)]
        context.update(
            catalogue=catalogue,
            version_rows=rows,
            filter_form=filter_form,
            records=[
                RecordRow(each, record_url(catalogue, each.record), member_state_of(each.record))
                for each in validations
                if record_filter.admits(each)
            ],
            next_url=None if following is None else record_url(catalogue, following),
            focused_publish=next((row.version for row in rows if row.publishable), None),
        )
        return context


class RecordView(CatalogueVersionMixin, TemplateView):
    """One record with its source, the quotation in context, its history and the decision
    form (GET); the decision, then the next unvalidated record (POST)."""

    template_name = "catalogue/record.html"

    def record(self, catalogue: CatalogueVersion) -> ValidatedRecord:
        """The record named by the URL; 404 if the version has no such record."""
        raise NotImplementedError

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context = super().get_context_data(**kwargs)
        catalogue = self.catalogue_version()
        record = self.record(catalogue)
        reading = reading_of(record)
        context.update(
            catalogue=catalogue,
            record=record,
            state=validation_state(record),
            excerpt=quotation_excerpt(record),
            history=decision_history(record),
            kind=RecordType(record.record_type),
            can_decide=may_decide(self.user, record),
            reading=reading,
            form=DecisionForm(initial=asdict(reading)),
        )
        return context

    def post(self, request: HttpRequest, **_kwargs: Any) -> HttpResponseRedirect:
        catalogue = self.catalogue_version()
        record = self.record(catalogue)
        form = DecisionForm(request.POST)
        if not posted_form_is_valid(request, form):
            return redirect(record_url(catalogue, record))
        data = form.cleaned_data
        read = Reading(data["content_hash"], data["source_hash"])
        try:
            decide(record, Verdict(data["verdict"]), data["note"], self.user, read)
        except CatalogueError as error:
            messages.error(request, str(error))
            return redirect(record_url(catalogue, record))
        messages.success(request, _("Recorded your decision on %(key)s.") % {"key": record.key})
        following = next_unvalidated(self.all_records(catalogue), record)
        if following is None:
            return redirect(version_url(catalogue))
        return redirect(record_url(catalogue, following))


class CatalogueRecordView(RecordView):
    """A requirement or an evidence example; the kind is in the URL."""

    def record(self, catalogue: CatalogueVersion) -> ValidatedRecord:
        kind, key = self.kwargs["kind"], self.kwargs["key"]
        if kind == RecordType.REQUIREMENT:
            return get_object_or_404(requirements_of(catalogue), key=key)
        if kind == RecordType.EVIDENCE_EXAMPLE:
            return get_object_or_404(evidence_examples_of(catalogue), key=key)
        raise Http404


class ProvisionView(RecordView):
    """A national provision of one layer version on the catalogue version."""

    def record(self, catalogue: CatalogueVersion) -> ValidatedRecord:
        return get_object_or_404(
            provisions_of(self.layer_version(catalogue)), key=self.kwargs["key"]
        )


class VersionActionView[F: forms.Form](CatalogueVersionMixin, View):
    """A post that publishes or withdraws a version, then the version page again. The services
    check the validator's right and the version's state again."""

    def target(self, catalogue: CatalogueVersion) -> Version:
        """The version named by the URL: the catalogue version or one layer on it."""
        raise NotImplementedError

    def form(self, target: Version) -> F:
        raise NotImplementedError

    def perform(self, target: Version, form: F) -> str:
        """Act on the version; return what to tell the validator."""
        raise NotImplementedError

    def post(self, request: HttpRequest, **_kwargs: Any) -> HttpResponseRedirect:
        catalogue = self.catalogue_version()
        target = self.target(catalogue)
        form = self.form(target)
        if not posted_form_is_valid(request, form):
            return redirect(version_url(catalogue))
        try:
            message = self.perform(target, form)
        except CatalogueError as error:
            messages.error(request, str(error))
        else:
            messages.success(request, message)
        return redirect(version_url(catalogue))


class PublishView(VersionActionView[PublishForm]):
    """Publishes a draft. The validator types the number of unvalidated records, which must be
    the current count (`services.publish`), so they publish knowing what is unchecked."""

    @override
    def form(self, target: Version) -> PublishForm:
        return PublishForm(self.request.POST, unvalidated=version_summary(target).unvalidated)

    @override
    def perform(self, target: Version, form: PublishForm) -> str:
        publication = publish(
            target,
            self.user,
            acknowledge_unvalidated=form.acknowledged(),
            withdraws=form.named_withdrawal(),
        )
        if publication.withdrew is None:
            return _("Published %(version)s.") % {"version": str(target)}
        return _("Published %(version)s and withdrew %(replaced)s.") % {
            "version": str(target),
            "replaced": str(publication.withdrew),
        }


class WithdrawView(VersionActionView[WithdrawForm]):
    """Withdraws a published version, once the validator has ticked the confirmation."""

    @override
    def form(self, target: Version) -> WithdrawForm:
        return WithdrawForm(self.request.POST)

    @override
    def perform(self, target: Version, form: WithdrawForm) -> str:
        withdraw(target, self.user)
        return _("Withdrew %(version)s.") % {"version": str(target)}


class PublishCatalogueView(PublishView):
    def target(self, catalogue: CatalogueVersion) -> Version:
        return catalogue


class PublishLayerView(PublishView):
    def target(self, catalogue: CatalogueVersion) -> Version:
        return self.layer_version(catalogue)


class WithdrawCatalogueView(WithdrawView):
    def target(self, catalogue: CatalogueVersion) -> Version:
        return catalogue


class WithdrawLayerView(WithdrawView):
    def target(self, catalogue: CatalogueVersion) -> Version:
        return self.layer_version(catalogue)


class BrowseVersionListView(LoginRequiredMixin, TemplateView):
    """Published catalogue versions and their published national layers, for every user."""

    template_name = "catalogue/browse_versions.html"

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context = super().get_context_data(**kwargs)
        context["versions"] = [
            (version, list(published_layers(version))) for version in published_versions()
        ]
        return context


class BrowseVersionView(LoginRequiredMixin, TemplateView):
    """A published version's records, read-only, each with its validation state. A draft or
    withdrawn version is a 404 here, whoever asks."""

    template_name = "catalogue/browse_version.html"

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context = super().get_context_data(**kwargs)
        catalogue = get_object_or_404(
            published_versions(), framework=kwargs["framework"], version=kwargs["version"]
        )
        context["catalogue"] = catalogue
        context["records"] = records_of_catalogue(catalogue, published_layers(catalogue))
        return context
