"""The review interface: the organisation's runs, the page that starts one, a run's
requirements with their progress, and the requirement page where a reviewer accepts, rejects or
resets each proposal.

Every run is looked up by `public_id`, and every proposal by id, on the organisation's own queryset,
so another organisation's identifier is a 404 (docs/ARCHITECTURE.md section 5). Decisions and
additions go through `kanon.matching.services`, which check the reviewer's capability again.

Everything works with plain links and form posts. With HTMX, choosing a proposal and deciding
on one replace only the review part of the page (`_review.html`), and a review action also the
evidence-example checklist, which it may change (`_evidence_checklist.html`, out of band); the
keyboard shortcuts (`matching/review.js`) press the same links and buttons.

When a chat profile is active, the chosen proposal also offers "Why was this proposed?": the worker
writes the explanation, and its part of the page (`_rationale.html`) asks for itself again while it
is being written; a plain reload shows the same.
"""

from typing import Any, Final
from uuid import UUID

from django.contrib import messages
from django.http import HttpRequest, HttpResponse, QueryDict
from django.shortcuts import get_object_or_404, redirect
from django.template.response import TemplateResponse
from django.urls import reverse
from django.utils.http import urlencode
from django.utils.translation import gettext as _
from django.utils.translation import ngettext
from django.views import View
from django.views.generic import TemplateView

from kanon.accounts.permissions import Capability, role_has_capability
from kanon.catalogue.models import CatalogueVersion, RecordType, Requirement
from kanon.catalogue.selectors import latest_decisions, published_versions, requirements_of
from kanon.matching.errors import MatchingError
from kanon.matching.forms import (
    AddPassageForm,
    DecisionForm,
    PassageSearchForm,
    RejectRemainingForm,
    StartRunForm,
)
from kanon.matching.models import (
    COVERAGE_STATUS_WORDING,
    AssessmentRun,
    Proposal,
    RationaleState,
    RunState,
)
from kanon.matching.parameters import RunParameters
from kanon.matching.selectors import (
    ProposalReview,
    decision_history,
    documents_to_assess,
    evidence_checklist,
    latest_rationale,
    passage_in_context,
    proposals_under_review,
    published_layer_member_states,
    ready_documents,
    requirement_evidence_examples,
    requirement_provisions,
    run_layers,
    run_overview,
    run_passages,
    runs_of_organisation,
    search_run_passages,
    version_to_offer,
)
from kanon.matching.services.create_run import RunInputs, create_run
from kanon.matching.services.decide import decide, reject_remaining
from kanon.matching.services.embed import retry_embedding
from kanon.matching.services.manual import add
from kanon.matching.services.rationale import explanations_offered
from kanon.matching.services.rationale import request as request_rationale
from kanon.matching.spaces import current_space
from kanon.web.mixins import RoleRequiredMixin
from kanon.web.posted_forms import posted_form_is_valid


def is_htmx(request: HttpRequest) -> bool:
    """Whether HTMX sent the request, so that it wants the review part of the page only."""
    return request.headers.get("HX-Request") == "true"


# The query parameter, and the field of a review form, that asks for every proposal of the
# requirement, not only the first `display_top`.
SHOW_ALL: Final = "all"


def asks_for_all(data: QueryDict) -> bool:
    """Whether the query string or the posted form asks for every proposal."""
    return data.get(SHOW_ALL) == "1"


def requirement_url(
    run: AssessmentRun, requirement: Requirement, proposal_id: int | None, *, show_all: bool
) -> str:
    url = reverse("matching:requirement", args=[run.public_id, requirement.key])
    query = {} if proposal_id is None else {"proposal": proposal_id}
    if show_all:
        query[SHOW_ALL] = 1
    return f"{url}?{urlencode(query)}" if query else url


class RunMixin(RoleRequiredMixin):
    def run(self, run_id: UUID) -> AssessmentRun:
        """A run of the current organisation; another organisation's is a 404."""
        return get_object_or_404(runs_of_organisation(self.organisation), public_id=run_id)

    def may_review(self, run: AssessmentRun) -> bool:
        """Whether the page shows the review actions: the role may decide and the run is
        ready. The services check both again."""
        return role_has_capability(self.role, Capability.DECIDE) and run.state == RunState.READY

    def requirement(self, run: AssessmentRun, key: str) -> Requirement:
        return get_object_or_404(requirements_of(run.catalogue_version), key=key)

    def proposal(self, run: AssessmentRun, proposal_id: int) -> Proposal:
        """A proposal of the run; one of another run or organisation is a 404."""
        return get_object_or_404(
            Proposal.objects.for_organisation(self.organisation)
            .filter(run=run)
            .select_related("requirement"),
            pk=proposal_id,
        )


class RunListView(RunMixin, TemplateView):
    capability = Capability.READ
    template_name = "matching/runs.html"

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context = super().get_context_data(**kwargs)
        context["runs"] = runs_of_organisation(self.organisation)
        context["can_start"] = role_has_capability(self.role, Capability.RUN_ASSESSMENT)
        return context


def _version_to_offer(data: QueryDict) -> CatalogueVersion | None:
    asked = data.get("catalogue_version", "")
    return version_to_offer(int(asked) if asked.isdigit() else None)


class StartRunView(RoleRequiredMixin, View):
    """Start an assessment run: a name, a published catalogue
    version, Member States with a published layer on it, and the organisation's ready
    documents, each shown with how far it is embedded, so that a person sees why one cannot be
    chosen yet. The version is chosen first by a plain GET, because the Member States offered
    depend on it. `create_run` checks everything again; its refusals show on the form.

    Starting a run takes the capability `run_assessment`, which owners and reviewers hold, as
    uploading takes `upload`: an action on the organisation's data short of a decision."""

    capability = Capability.RUN_ASSESSMENT

    def get(self, request: HttpRequest) -> HttpResponse:
        version = _version_to_offer(request.GET)
        form = self.form(None, version, initial={"catalogue_version": version})
        return self.render(form, version)

    def post(self, request: HttpRequest) -> HttpResponse:
        version = _version_to_offer(request.POST)
        form = self.form(request.POST, version)
        if not form.is_valid():
            return self.render(form, version)
        inputs = RunInputs(
            form.cleaned_data["name"],
            form.chosen_version(),
            form.cleaned_data["member_states"],
            form.chosen_documents(),
        )
        try:
            run = create_run(self.organisation, self.user, inputs)
        except MatchingError as error:
            form.add_error(None, str(error))
            return self.render(form, version)
        messages.success(
            request, _("Started the run. Its proposals appear here once the worker has ranked.")
        )
        return redirect("matching:run", run.public_id)

    def form(
        self,
        data: QueryDict | None,
        version: CatalogueVersion | None,
        initial: dict[str, Any] | None = None,
    ) -> StartRunForm:
        return StartRunForm(
            data,
            versions=published_versions(),
            member_states=[] if version is None else published_layer_member_states(version),
            documents=ready_documents(self.organisation),
            initial=initial,
        )

    def render(self, form: StartRunForm, version: CatalogueVersion | None) -> HttpResponse:
        chosen = form["documents"].value() or []
        context = {
            "form": form,
            "version": version,
            "versions": published_versions(),
            "documents": documents_to_assess(self.organisation, current_space()),
            "chosen_documents": [str(document_id) for document_id in chosen],
        }
        return TemplateResponse(self.request, "matching/start.html", context)


class RetryEmbeddingView(RoleRequiredMixin, View):
    """Embed again, at a person's request, a document Kanon gave up on; then the start page."""

    capability = Capability.RUN_ASSESSMENT

    def post(self, request: HttpRequest, document_id: UUID) -> HttpResponse:
        document = get_object_or_404(ready_documents(self.organisation), public_id=document_id)
        try:
            retry_embedding(document, self.user)
        except MatchingError as error:
            messages.error(request, str(error))
        else:
            messages.success(request, _("The document will be embedded again."))
        return redirect("matching:start")


class RunView(RunMixin, TemplateView):
    """The run's overview: its requirements in catalogue order, each with its coverage status,
    the accepted passages quoted and linked to their document, its review progress, and per
    Member State of the run the national provisions linked to it."""

    capability = Capability.READ
    template_name = "matching/run.html"

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context = super().get_context_data(**kwargs)
        run = self.run(kwargs["run_id"])
        context["run"] = run
        context["layers"] = run_layers(run)
        context["overview"] = run_overview(run) if run.state == RunState.READY else None
        context["statuses"] = list(COVERAGE_STATUS_WORDING.values())
        return context


class ReviewFragmentView(RunMixin, TemplateView):
    """The review part of a requirement's page: the proposals in rank order, and the chosen
    one in context with its decision form (`?proposal=<id>`; the first undecided otherwise)."""

    capability = Capability.READ
    template_name = "matching/_review.html"

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context = super().get_context_data(**kwargs)
        run = self.run(kwargs["run_id"])
        requirement = self.requirement(run, kwargs["key"])
        reviews = proposals_under_review(run, requirement)
        chosen = _chosen(reviews, self.request.GET.get("proposal", ""))
        context.update(
            review_context(
                run, requirement, reviews, chosen, show_all=asks_for_all(self.request.GET)
            ),
            can_decide=self.may_review(run),
        )
        return context


class RequirementView(ReviewFragmentView):
    """The whole page, in three columns that stack on a narrow screen: the requirement with
    its national provisions and evidence examples; the proposals; the chosen passage."""

    template_name = "matching/requirement.html"

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context = super().get_context_data(**kwargs)
        run, requirement = context["run"], context["requirement"]
        context.update(requirement_context(run, requirement, context["reviews"]))
        search = PassageSearchForm(self.request.GET if "words" in self.request.GET else None)
        context["search_form"] = search
        context["found"] = (
            search_run_passages(run, search.cleaned_data["words"]) if search.is_valid() else []
        )
        return context


def _chosen(reviews: list[ProposalReview], asked: str) -> ProposalReview | None:
    """The proposal asked for by id, else the first undecided, else the first."""
    for review in reviews:
        if str(review.proposal.pk) == asked:
            return review
    undecided = [review for review in reviews if review.verdict is None]
    return next(iter(undecided or reviews), None)


def _shown(
    reviews: list[ProposalReview],
    chosen: ProposalReview | None,
    display_top: int,
    *,
    show_all: bool,
) -> list[ProposalReview]:
    """The proposals the list shows: every one when asked for; otherwise the first
    `display_top`, and as far as the chosen one when it ranks lower, so that moving to it by
    keyboard or after a decision shows it."""
    if show_all:
        return reviews
    end = display_top if chosen is None else max(display_top, reviews.index(chosen) + 1)
    return reviews[:end]


def review_context(
    run: AssessmentRun,
    requirement: Requirement,
    reviews: list[ProposalReview],
    chosen: ProposalReview | None,
    *,
    show_all: bool,
) -> dict[str, Any]:
    """What `_review.html` shows: the proposals listed, with "show more" for the rest; the
    chosen one in context with its history and decision form; its neighbours in rank order
    for the keyboard; and the rejection of the undecided proposals listed, which covers only
    what the page shows (docs/ARCHITECTURE.md constraint 2)."""
    examples = requirement_evidence_examples(run, requirement)
    display_top = RunParameters.from_json(run.parameters).display_top
    shown = _shown(reviews, chosen, display_top, show_all=show_all)
    undecided = [review.proposal.pk for review in shown if review.verdict is None]
    context: dict[str, Any] = {
        "run": run,
        "requirement": requirement,
        "reviews": reviews,
        "shown": shown,
        "hidden": len(reviews) - len(shown),
        "show_all": show_all,
        # Carried by the list's links, so that a list shown whole stays whole.
        "list_query": f"&{SHOW_ALL}=1" if show_all else "",
        "chosen": chosen,
        "reject_form": RejectRemainingForm(
            proposal_ids=[review.proposal.pk for review in reviews], undecided=undecided
        ),
        "undecided": len(undecided),
        "explanations": explanations_offered(),
    }
    if chosen is None:
        return context
    proposal = chosen.proposal
    position = reviews.index(chosen)
    context.update(
        in_context=passage_in_context(proposal.passage),
        history=decision_history(proposal),
        accept_form=DecisionForm(
            examples=examples, ticked=_driving_examples(proposal), auto_id="accept-%s"
        ),
        decide_form=DecisionForm(examples=examples, auto_id="decide-%s"),
        previous=reviews[position - 1] if position > 0 else None,
        following=reviews[position + 1] if position + 1 < len(reviews) else None,
        **rationale_context(proposal, polls=0),
    )
    return context


# The explanation part asks for itself again every 2 s (`_rationale.html`) while the explanation
# is being written, at most this many times in a row: five minutes. Then, or as soon as chat is
# switched off, it stops and says to reload the page later; a reload counts from zero again.
# The job may run longer (the gateway's worker limits), and one whose worker died leaves its
# rationale pending until the sweep recovers it: either way the page stops asking.
RATIONALE_POLLS: Final = 150


def rationale_context(proposal: Proposal, *, polls: int) -> dict[str, Any]:
    """What `_rationale.html` shows of the proposal's latest explanation, after the part has
    asked for itself `polls` times. With chat off it shows no stored explanation, as the
    requirement's page shows none, only that one still being written is pending."""
    rationale = latest_rationale(proposal)
    offered = explanations_offered()
    pending = rationale is not None and rationale.state == RationaleState.PENDING
    return {
        "rationale": rationale if offered or pending else None,
        "offered": offered,
        "polling": pending and offered and polls < RATIONALE_POLLS,
        "next_poll": polls + 1,
    }


def _polls(request: HttpRequest) -> int:
    asked = request.GET.get("poll", "")
    return int(asked) if asked.isdigit() else 0


def _driving_examples(proposal: Proposal) -> list[int]:
    """The ids of the evidence examples among the proposal's drivers: the checklist's ticks
    before the reviewer confirms or changes them."""
    return [
        driver["record_id"]
        for driver in proposal.drivers
        if driver["kind"] == RecordType.EVIDENCE_EXAMPLE
    ]


def requirement_context(
    run: AssessmentRun, requirement: Requirement, reviews: list[ProposalReview]
) -> dict[str, Any]:
    """The requirement column: the requirement and its validation, the provisions of the run's
    national layers that implement it, and its evidence examples as a checklist."""
    (requirement_validation,) = latest_decisions([requirement])
    return {
        "requirement_validation": requirement_validation,
        "provisions": latest_decisions(requirement_provisions(run, requirement)),
        "examples": evidence_checklist(run, requirement, reviews),
    }


class ProposalActionView(RunMixin, View):
    """A post about one proposal or requirement, then the requirement's page again; with HTMX,
    its review part only. Errors and outcomes are messages."""

    capability = Capability.DECIDE

    def respond(
        self, run: AssessmentRun, requirement: Requirement, proposal_id: int | None
    ) -> HttpResponse:
        show_all = asks_for_all(self.request.POST)
        if not is_htmx(self.request):
            return redirect(requirement_url(run, requirement, proposal_id, show_all=show_all))
        reviews = proposals_under_review(run, requirement)
        chosen = _chosen(reviews, str(proposal_id))
        context = review_context(run, requirement, reviews, chosen, show_all=show_all)
        context.update(
            can_decide=self.may_review(run),
            show_messages=True,
            examples=evidence_checklist(run, requirement, reviews),
            refresh_checklist=True,
        )
        return TemplateResponse(self.request, "matching/_review.html", context)


class DecideView(ProposalActionView):
    """Accept, reject or reset one proposal; then the next undecided one is chosen."""

    def post(self, request: HttpRequest, run_id: UUID, proposal_id: int) -> HttpResponse:
        run = self.run(run_id)
        proposal = self.proposal(run, proposal_id)
        requirement = proposal.requirement
        form = DecisionForm(request.POST, examples=requirement_evidence_examples(run, requirement))
        if posted_form_is_valid(request, form):
            try:
                decide(
                    proposal,
                    form.chosen_verdict(),
                    form.chosen_examples(),
                    form.cleaned_data["note"],
                    self.user,
                )
            except MatchingError as error:
                messages.error(request, str(error))
            else:
                messages.success(request, _("Recorded your decision."))
        return self.respond(run, requirement, _next_undecided(run, requirement, proposal))


def _next_undecided(run: AssessmentRun, requirement: Requirement, proposal: Proposal) -> int:
    """The id of the first undecided proposal after `proposal` in rank order, else of the
    first undecided before it, else of `proposal` itself."""
    reviews = proposals_under_review(run, requirement)
    ids = [review.proposal.pk for review in reviews]
    position = ids.index(proposal.pk)
    for review in reviews[position + 1 :] + reviews[:position]:
        if review.verdict is None:
            return review.proposal.pk
    return proposal.pk


class RejectRemainingView(ProposalActionView):
    """Reject, after confirmation, the undecided proposals of the requirement that the page
    listed. There is no counterpart that accepts several (docs/ARCHITECTURE.md constraint 2)."""

    def post(self, request: HttpRequest, run_id: UUID, key: str) -> HttpResponse:
        run = self.run(run_id)
        requirement = self.requirement(run, key)
        reviews = proposals_under_review(run, requirement)
        form = RejectRemainingForm(
            request.POST, proposal_ids=[review.proposal.pk for review in reviews]
        )
        if posted_form_is_valid(request, form):
            try:
                rejected = reject_remaining(
                    run, requirement, form.shown_ids(), form.cleaned_data["note"], self.user
                )
            except MatchingError as error:
                messages.error(request, str(error))
            else:
                count = len(rejected)
                messages.success(
                    request,
                    ngettext("Rejected %(count)d proposal.", "Rejected %(count)d proposals.", count)
                    % {"count": count},
                )
        return self.respond(run, requirement, None)


class AddPassageView(ProposalActionView):
    """Propose by hand a passage the search found; it is then decided like any other."""

    def post(self, request: HttpRequest, run_id: UUID, key: str) -> HttpResponse:
        run = self.run(run_id)
        requirement = self.requirement(run, key)
        form = AddPassageForm(request.POST, passages=run_passages(run))
        if not posted_form_is_valid(request, form):
            return self.respond(run, requirement, None)
        try:
            proposal = add(run, requirement, form.chosen_passage(), self.user)
        except MatchingError as error:
            messages.error(request, str(error))
            return self.respond(run, requirement, None)
        messages.success(request, _("Added the passage as a proposal. Decide on it below."))
        return self.respond(run, requirement, proposal.pk)


class RationaleView(RunMixin, TemplateView):
    """The explanation part of the chosen proposal: what HTMX asks for again while the
    explanation is being written (`?poll=` counts the times). With chat switched off it still
    answers, without asking again, so that a page left open stops asking."""

    capability = Capability.READ
    template_name = "matching/_rationale.html"

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context = super().get_context_data(**kwargs)
        run = self.run(kwargs["run_id"])
        proposal = self.proposal(run, kwargs["proposal_id"])
        context.update(
            run=run,
            proposal=proposal,
            can_decide=self.may_review(run),
            **rationale_context(proposal, polls=_polls(self.request)),
        )
        return context


class ExplainView(RunMixin, View):
    """Ask why the proposal was proposed; then the requirement's page again, with the proposal
    chosen, or with HTMX the explanation part only."""

    capability = Capability.DECIDE

    def post(self, request: HttpRequest, run_id: UUID, proposal_id: int) -> HttpResponse:
        run = self.run(run_id)
        proposal = self.proposal(run, proposal_id)
        refusal = None
        try:
            request_rationale(proposal, self.user)
        except MatchingError as error:
            refusal = str(error)
        if not is_htmx(request):
            if refusal is not None:
                messages.error(request, refusal)
            return redirect(requirement_url(run, proposal.requirement, proposal.pk, show_all=False))
        context = {
            "run": run,
            "proposal": proposal,
            "can_decide": self.may_review(run),
            "refusal": refusal,
            **rationale_context(proposal, polls=0),
        }
        return TemplateResponse(request, "matching/_rationale.html", context)
