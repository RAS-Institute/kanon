"""Forms of the review interface: a decision on one proposal, the rejection of the remaining
proposals of a requirement, and the search for a passage to add by hand; and the form that
starts an assessment run."""

from collections.abc import Iterable, Mapping
from typing import Any, cast

from django import forms
from django.db.models import QuerySet
from django.utils.translation import gettext_lazy as _

from kanon.catalogue.models import CatalogueVersion, EvidenceExample
from kanon.documents.models import Document, Passage
from kanon.matching.models import NOTE_MAX_LENGTH, ReviewVerdict


class DecisionForm(forms.Form):
    """The verdict comes from the button pressed. `evidence_examples` are the requirement's
    examples; the page ticks beforehand those among the proposal's drivers, and the reviewer
    confirms or changes them. None ticked is evidence for the requirement in general. The page
    shows two of these forms, the acceptance with its checklist and the rejection or reset
    without one, so each takes its own `auto_id`."""

    verdict = forms.ChoiceField(choices=ReviewVerdict.choices)
    evidence_examples = forms.ModelMultipleChoiceField(
        label=_("Evidence examples this passage shows"),
        queryset=EvidenceExample.objects.none(),
        required=False,
        widget=forms.CheckboxSelectMultiple,
    )
    note = forms.CharField(
        label=_("Note"),
        required=False,
        max_length=NOTE_MAX_LENGTH,
        widget=forms.Textarea(attrs={"rows": 2}),
    )

    def __init__(
        self,
        data: Mapping[str, Any] | None = None,
        *,
        examples: QuerySet[EvidenceExample],
        ticked: Iterable[int] = (),
        auto_id: str = "id_%s",
    ) -> None:
        super().__init__(data, initial={"evidence_examples": list(ticked)}, auto_id=auto_id)
        field = cast(
            "forms.ModelMultipleChoiceField[EvidenceExample]", self.fields["evidence_examples"]
        )
        field.queryset = examples

    def chosen_verdict(self) -> ReviewVerdict:
        """Call after `is_valid()`."""
        return ReviewVerdict(self.cleaned_data["verdict"])

    def chosen_examples(self) -> list[EvidenceExample]:
        """The ticked examples, in catalogue order. Call after `is_valid()`."""
        return list(self.cleaned_data["evidence_examples"])


class RejectRemainingForm(forms.Form):
    """Rejection of the proposals of one requirement that are still undecided. `shown` carries
    the ids of those the page listed, so that the rejection covers only what the reviewer saw;
    the box must be ticked (docs/ARCHITECTURE.md constraint 2)."""

    shown = forms.TypedMultipleChoiceField(coerce=int, widget=forms.MultipleHiddenInput)
    confirm = forms.BooleanField(
        label=_("Reject every proposal listed here that is still undecided.")
    )
    note = forms.CharField(label=_("Note"), required=False, max_length=NOTE_MAX_LENGTH)

    def __init__(
        self,
        data: Mapping[str, Any] | None = None,
        *,
        proposal_ids: Iterable[int],
        undecided: Iterable[int] = (),
    ) -> None:
        super().__init__(data, initial={"shown": list(undecided)})
        field = cast(forms.TypedMultipleChoiceField, self.fields["shown"])
        field.choices = [(proposal_id, proposal_id) for proposal_id in proposal_ids]

    def shown_ids(self) -> set[int]:
        """Call after `is_valid()`."""
        return set(self.cleaned_data["shown"])


class PassageSearchForm(forms.Form):
    """Words to find a passage the ranking missed, read as a web search (GET)."""

    words = forms.CharField(label=_("Find a passage in this run's documents"), max_length=200)


class AddPassageForm(forms.Form):
    """A passage found by the search, to propose by hand. Only the run's passages are valid."""

    passage = forms.ModelChoiceField(queryset=Passage.objects.none(), widget=forms.HiddenInput)

    def __init__(
        self, data: Mapping[str, Any] | None = None, *, passages: QuerySet[Passage]
    ) -> None:
        super().__init__(data)
        field = cast("forms.ModelChoiceField[Passage]", self.fields["passage"])
        field.queryset = passages

    def chosen_passage(self) -> Passage:
        """Call after `is_valid()`."""
        passage: Passage = self.cleaned_data["passage"]
        return passage


class StartRunForm(forms.Form):
    """What a person chooses to start an assessment run. The catalogue version is chosen first, by a
    plain GET, because the Member States offered are those with a published layer on it; the form
    carries it hidden. The documents offered are the organisation's ready ones; `create_run` refuses
    any not yet wholly embedded, and every other refusal, with a reason the page shows on the
    form."""

    name = forms.CharField(label=_("Name of the run"), max_length=200)
    catalogue_version = forms.ModelChoiceField(
        queryset=CatalogueVersion.objects.none(),
        widget=forms.HiddenInput,
        error_messages={
            "invalid_choice": _(
                "This catalogue version is not published. Choose a published version."
            )
        },
    )
    member_states = forms.MultipleChoiceField(
        label=_("Member States"), required=False, widget=forms.CheckboxSelectMultiple
    )
    documents = forms.ModelMultipleChoiceField(
        label=_("Documents"),
        queryset=Document.objects.none(),
        error_messages={"required": _("Choose at least one document.")},
    )

    def __init__(
        self,
        data: Mapping[str, Any] | None = None,
        *,
        versions: QuerySet[CatalogueVersion],
        member_states: Iterable[str],
        documents: QuerySet[Document],
        initial: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(data, initial=initial)
        version_field = cast(
            "forms.ModelChoiceField[CatalogueVersion]", self.fields["catalogue_version"]
        )
        version_field.queryset = versions
        states = cast(forms.MultipleChoiceField, self.fields["member_states"])
        states.choices = [(member_state, member_state) for member_state in member_states]
        document_field = cast("forms.ModelMultipleChoiceField[Document]", self.fields["documents"])
        document_field.queryset = documents

    def chosen_version(self) -> CatalogueVersion:
        """Call after `is_valid()`."""
        version: CatalogueVersion = self.cleaned_data["catalogue_version"]
        return version

    def chosen_documents(self) -> list[Document]:
        """Call after `is_valid()`."""
        return list(self.cleaned_data["documents"])
