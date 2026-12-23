"""The gold set pages of an evaluation organisation: the list, creation and import, a set's
progress, the labelling page, freezing and export; and its evaluations: starting
one, its results, two side by side, and setting the floor score.

In an organisation that is not an evaluation organisation each of them is a 404. A gold set and its
documents are looked up by `public_id` on the organisation's own queryset, so another organisation's
identifier is a 404 too (docs/ARCHITECTURE.md section 5). The services check the flag and the acting
user's capability again.

The labelling page shows a requirement, one document in reading order and the labeller's own
labels. It shows no score, no proposal and nobody else's labels, and says of others only how much
they have read. Everything works with links and form posts; there is no script.
"""

from typing import Any
from uuid import UUID

from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.http import Http404, HttpRequest, HttpResponse, HttpResponseRedirect
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.utils.translation import gettext as _
from django.views import View
from django.views.generic import TemplateView

from kanon.accounts.permissions import Capability, is_active_staff, role_has_capability
from kanon.catalogue.models import Requirement
from kanon.catalogue.selectors import evidence_examples_of, published_versions, requirements_of
from kanon.evaluation.errors import EvaluationError, GoldSetFileError
from kanon.evaluation.forms import (
    CompareForm,
    CreateGoldSetForm,
    FloorForm,
    ImportGoldSetForm,
    LabelForm,
)
from kanon.evaluation.metrics import compare_languages, compare_overall
from kanon.evaluation.models import EvaluationRun, GoldSet
from kanon.evaluation.runner import start_evaluation
from kanon.evaluation.selectors import (
    Pair,
    agreements_of,
    documents_to_label,
    evaluations_of,
    gold_documents,
    gold_sets_of_organisation,
    has_read,
    labels_on,
    left_to_read,
    next_unread,
    passages_to_label,
    progress_of,
)
from kanon.evaluation.services.create import create_gold_set
from kanon.evaluation.services.floor import choose_floor_score
from kanon.evaluation.services.label import freeze, save_labels
from kanon.evaluation.services.transfer import export_gold_set, import_gold_set
from kanon.matching.errors import MatchingError
from kanon.matching.models import RunState
from kanon.matching.spaces import current_space
from kanon.web.django_bases import FormView
from kanon.web.mixins import RoleRequiredMixin
from kanon.web.posted_forms import posted_form_is_valid


def label_url(gold_set: GoldSet, pair: Pair) -> str:
    return reverse(
        "evaluation:label",
        args=[gold_set.public_id, pair.requirement.key, pair.document.document.public_id],
    )


class EvaluationMixin(RoleRequiredMixin):
    """A page that exists only in an evaluation organisation."""

    def refuse_unless_permitted(self) -> None:
        if not self.organisation.is_evaluation:
            raise Http404
        super().refuse_unless_permitted()

    def gold_set(self, gold_set_id: UUID) -> GoldSet:
        """A gold set of the current organisation; another organisation's is a 404."""
        return get_object_or_404(
            gold_sets_of_organisation(self.organisation), public_id=gold_set_id
        )

    def evaluation(self, gold_set: GoldSet, run_id: UUID) -> EvaluationRun:
        """An evaluation run of the gold set; any other is a 404."""
        return get_object_or_404(evaluations_of(gold_set), public_id=run_id)


class GoldSetListView(EvaluationMixin, TemplateView):
    capability = Capability.READ
    template_name = "evaluation/gold_sets.html"

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context = super().get_context_data(**kwargs)
        context["gold_sets"] = gold_sets_of_organisation(self.organisation)
        context["can_create"] = role_has_capability(self.role, Capability.RUN_ASSESSMENT)
        context["can_import"] = role_has_capability(self.role, Capability.IMPORT_GOLD_SET)
        return context


class CreateGoldSetView(EvaluationMixin, FormView[CreateGoldSetForm]):
    capability = Capability.RUN_ASSESSMENT
    template_name = "evaluation/create.html"
    form_class = CreateGoldSetForm

    def get_form_kwargs(self) -> dict[str, Any]:
        return {
            "data": self.request.POST or None,
            "versions": published_versions(),
            "documents": documents_to_label(self.organisation),
        }

    def form_valid(self, form: CreateGoldSetForm) -> HttpResponse:
        chosen = form.cleaned_data
        try:
            gold_set = create_gold_set(
                self.organisation,
                self.user,
                chosen["name"],
                chosen["catalogue_version"],
                chosen["documents"],
            )
        except EvaluationError as error:
            form.add_error(None, str(error))
            return self.form_invalid(form)
        return redirect("evaluation:gold-set", gold_set.public_id)


class ImportGoldSetView(EvaluationMixin, FormView[ImportGoldSetForm]):
    capability = Capability.IMPORT_GOLD_SET
    template_name = "evaluation/import.html"
    form_class = ImportGoldSetForm

    def form_valid(self, form: ImportGoldSetForm) -> HttpResponse:
        chosen = form.cleaned_data
        try:
            gold_set = import_gold_set(
                self.organisation,
                self.user,
                chosen["name"],
                chosen["file"],
                form.labeller_emails(),
            )
        except GoldSetFileError as error:
            for problem in error.problems:
                form.add_error(None, problem)
            return self.form_invalid(form)
        messages.success(self.request, _("Imported the gold set. It is open until it is frozen."))
        return redirect("evaluation:gold-set", gold_set.public_id)


class GoldSetView(EvaluationMixin, TemplateView):
    """The set's progress, per requirement and document, and, once it is frozen, how far its
    labellers agree. Before that nothing here depends on what anyone marked."""

    capability = Capability.READ
    template_name = "evaluation/gold_set.html"

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context = super().get_context_data(**kwargs)
        gold_set = self.gold_set(kwargs["gold_set_id"])
        can_label = role_has_capability(self.role, Capability.DECIDE)
        progress = progress_of(gold_set, self.user)
        following = None
        if can_label and not gold_set.is_frozen:
            following = next_unread(gold_set, self.user)
        context.update(
            gold_set=gold_set,
            progress=progress,
            deleted_documents=gold_set.document_count - len(progress.documents),
            can_label=can_label,
            can_export=role_has_capability(self.role, Capability.EXPORT),
            next_url=None if following is None else label_url(gold_set, following),
            agreements=agreements_of(gold_set) if gold_set.is_frozen else [],
        )
        return context


class LabelView(EvaluationMixin, TemplateView):
    """One document, passage by passage in reading order, for one requirement. The boxes ticked
    are the ones this person ticked and saved before; saving with "read" goes on to the next
    document they have not read."""

    capability = Capability.DECIDE
    template_name = "evaluation/label.html"

    def pair(self, gold_set: GoldSet, key: str, document_id: UUID) -> Pair:
        requirement: Requirement = get_object_or_404(
            requirements_of(gold_set.catalogue_version), key=key
        )
        document = get_object_or_404(gold_documents(gold_set), document__public_id=document_id)
        return Pair(requirement, document)

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context = super().get_context_data(**kwargs)
        gold_set = self.gold_set(kwargs["gold_set_id"])
        pair = self.pair(gold_set, kwargs["key"], kwargs["document_id"])
        examples = evidence_examples_of(gold_set.catalogue_version)
        context.update(
            gold_set=gold_set,
            requirement=pair.requirement,
            examples=examples.filter(requirement=pair.requirement).order_by("position", "id"),
            document=pair.document.document,
            passages=passages_to_label(pair.document),
            marked=labels_on(gold_set, pair, self.user),
            is_read=has_read(gold_set, pair, self.user),
        )
        return context

    def post(
        self, request: HttpRequest, gold_set_id: UUID, key: str, document_id: UUID
    ) -> HttpResponseRedirect:
        gold_set = self.gold_set(gold_set_id)
        pair = self.pair(gold_set, key, document_id)
        form = LabelForm(
            request.POST,
            passage_ids=passages_to_label(pair.document).values_list("pk", flat=True),
        )
        if not posted_form_is_valid(request, form):
            return redirect(label_url(gold_set, pair))
        try:
            save_labels(
                gold_set, pair, self.user, form.cleaned_data["passages"], read=form.is_read()
            )
        except EvaluationError as error:
            messages.error(request, str(error))
            return redirect(label_url(gold_set, pair))
        if not form.is_read():
            messages.success(request, _("Saved. The document is not marked as read."))
            return redirect(label_url(gold_set, pair))
        messages.success(request, _("Saved and marked as read: %(pair)s.") % {"pair": pair})
        following = next_unread(gold_set, self.user, after=pair)
        if following is None:
            messages.success(request, _("You have read every document for every requirement."))
            return redirect("evaluation:gold-set", gold_set.public_id)
        return redirect(label_url(gold_set, following))


class FreezeView(EvaluationMixin, TemplateView):
    """A confirmation page on GET, which says what is still to be read; the freeze on POST."""

    capability = Capability.DECIDE
    template_name = "evaluation/freeze.html"

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context = super().get_context_data(**kwargs)
        gold_set = self.gold_set(kwargs["gold_set_id"])
        context.update(
            gold_set=gold_set,
            missing=left_to_read(gold_set),
            progress=progress_of(gold_set, self.user),
        )
        return context

    def post(self, request: HttpRequest, gold_set_id: UUID) -> HttpResponseRedirect:
        gold_set = self.gold_set(gold_set_id)
        try:
            freeze(gold_set, self.user)
        except EvaluationError as error:
            messages.error(request, str(error))
        else:
            messages.success(request, _("The gold set is frozen."))
        return redirect("evaluation:gold-set", gold_set.public_id)


class ExportView(EvaluationMixin, View):
    capability = Capability.EXPORT

    def get(self, request: HttpRequest, gold_set_id: UUID) -> HttpResponse:
        gold_set = self.gold_set(gold_set_id)
        try:
            content = export_gold_set(gold_set, self.user)
        except EvaluationError as error:
            messages.error(request, str(error))
            return redirect("evaluation:gold-set", gold_set.public_id)
        return HttpResponse(
            content,
            content_type="application/json",
            headers={
                "Content-Disposition": (
                    f'attachment; filename="gold-set-{gold_set.public_id}.json"'
                ),
                "X-Content-Type-Options": "nosniff",
            },
        )


class EvaluationListView(EvaluationMixin, TemplateView):
    """The evaluations of a gold set, newest first; a form to compare two of them on GET, and a
    new one started on POST."""

    capability = Capability.READ
    template_name = "evaluation/evaluations.html"

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context = super().get_context_data(**kwargs)
        gold_set = self.gold_set(kwargs["gold_set_id"])
        runs = evaluations_of(gold_set)
        ready = runs.filter(state=RunState.READY)
        context.update(
            gold_set=gold_set,
            runs=runs,
            can_start=gold_set.is_frozen
            and role_has_capability(self.role, Capability.RUN_ASSESSMENT),
            compare_form=CompareForm(runs=ready) if len(ready) > 1 else None,
        )
        return context

    def post(self, request: HttpRequest, gold_set_id: UUID) -> HttpResponseRedirect:
        gold_set = self.gold_set(gold_set_id)
        if not role_has_capability(self.role, Capability.RUN_ASSESSMENT):
            raise PermissionDenied
        try:
            run = start_evaluation(gold_set, self.user)
        except (EvaluationError, MatchingError) as error:
            messages.error(request, str(error))
            return redirect("evaluation:evaluations", gold_set.public_id)
        return redirect("evaluation:evaluation", gold_set.public_id, run.public_id)


class EvaluationView(EvaluationMixin, TemplateView):
    """What an evaluation measured and what produced it, or how far it is. Staff also get the
    form that sets the floor score, below the table that shows what each floor would cut, unless
    the evaluation's embedding space is no longer the one rankings use."""

    capability = Capability.READ
    template_name = "evaluation/evaluation.html"

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context = super().get_context_data(**kwargs)
        gold_set = self.gold_set(kwargs["gold_set_id"])
        run = self.evaluation(gold_set, kwargs["run_id"])
        results = run.results
        space_is_current = run.space == current_space()
        context.update(
            gold_set=gold_set, run=run, results=results, space_is_current=space_is_current
        )
        if results is not None and space_is_current and is_active_staff(self.user):
            floors = [each.floor_score for each in results.calibration.floors]
            context["floor_form"] = FloorForm(floor_scores=floors)
        return context


class FloorView(EvaluationMixin, View):
    """Sets the floor score of the evaluation's embedding space: staff only."""

    capability = Capability.READ

    def post(self, request: HttpRequest, gold_set_id: UUID, run_id: UUID) -> HttpResponseRedirect:
        gold_set = self.gold_set(gold_set_id)
        run = self.evaluation(gold_set, run_id)
        if not is_active_staff(self.user):
            raise PermissionDenied
        results = run.results
        floors = [] if results is None else results.calibration.floors
        form = FloorForm(request.POST, floor_scores=[each.floor_score for each in floors])
        if posted_form_is_valid(request, form):
            try:
                choose_floor_score(run, self.user, form.chosen())
            except EvaluationError as error:
                messages.error(request, str(error))
            else:
                messages.success(request, _("The floor score is set. Later rankings use it."))
        return redirect("evaluation:evaluation", gold_set.public_id, run.public_id)


class CompareView(EvaluationMixin, TemplateView):
    """Two evaluations of the gold set side by side, chosen by `first` and `second`."""

    capability = Capability.READ
    template_name = "evaluation/compare.html"

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context = super().get_context_data(**kwargs)
        gold_set = self.gold_set(kwargs["gold_set_id"])
        form = CompareForm(
            self.request.GET, runs=evaluations_of(gold_set).filter(state=RunState.READY)
        )
        if not form.is_valid():
            raise Http404
        first, second = form.cleaned_data["first"], form.cleaned_data["second"]
        context.update(
            gold_set=gold_set,
            runs=[first, second],
            overall=compare_overall(first.results, second.results),
            languages=compare_languages(first.results, second.results),
            # Documents only ever leave a frozen set, so equal numbers are the same documents.
            same_documents=first.results.documents == second.results.documents,
        )
        return context
