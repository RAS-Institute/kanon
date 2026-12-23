"""Forms of the gold set pages: creating one, one person's labels on a document, and the import of
an exported file; and of the evaluation pages: comparing two runs, and setting the floor score."""

from collections.abc import Iterable, Mapping
from typing import Any, Final, cast

from django import forms
from django.db.models import QuerySet
from django.utils.translation import gettext_lazy as _

from kanon.catalogue.models import CatalogueVersion
from kanon.documents.models import Document
from kanon.evaluation.models import EvaluationRun, GoldSet

NAME_MAX_LENGTH: Final = GoldSet._meta.get_field("name").max_length


class CreateGoldSetForm(forms.Form):
    name = forms.CharField(label=_("Name of the gold set"), max_length=NAME_MAX_LENGTH)
    catalogue_version = forms.ModelChoiceField(
        label=_("Catalogue version"), queryset=CatalogueVersion.objects.none(), empty_label=None
    )
    documents = forms.ModelMultipleChoiceField(
        label=_("Documents"),
        queryset=Document.objects.none(),
        widget=forms.CheckboxSelectMultiple,
        error_messages={"required": _("Choose at least one document.")},
    )

    def __init__(
        self,
        data: Mapping[str, Any] | None = None,
        *,
        versions: QuerySet[CatalogueVersion],
        documents: QuerySet[Document],
    ) -> None:
        super().__init__(data)
        version_field = cast(
            "forms.ModelChoiceField[CatalogueVersion]", self.fields["catalogue_version"]
        )
        version_field.queryset = versions
        document_field = cast("forms.ModelMultipleChoiceField[Document]", self.fields["documents"])
        document_field.queryset = documents


class LabelForm(forms.Form):
    """The passages ticked, and which button was pressed: the document is read to its end for the
    requirement, or not yet. Only passages of the document are valid."""

    READ = "read"
    UNFINISHED = "unfinished"

    passages = forms.TypedMultipleChoiceField(coerce=int, required=False)
    reading = forms.ChoiceField(choices=[(READ, READ), (UNFINISHED, UNFINISHED)])

    def __init__(self, data: Mapping[str, Any], *, passage_ids: Iterable[int]) -> None:
        super().__init__(data)
        field = cast(forms.TypedMultipleChoiceField, self.fields["passages"])
        field.choices = [(passage_id, passage_id) for passage_id in passage_ids]

    def is_read(self) -> bool:
        """Call after `is_valid()`."""
        return bool(self.cleaned_data["reading"] == self.READ)


class ImportGoldSetForm(forms.Form):
    """An exported file, and whose labels it holds, which the file does not say."""

    name = forms.CharField(label=_("Name of the new gold set"), max_length=NAME_MAX_LENGTH)
    file = forms.FileField(
        label=_("Exported gold set (JSON)"),
        widget=forms.ClearableFileInput(attrs={"accept": ".json"}),
    )
    labellers = forms.CharField(
        label=_("Labellers"),
        max_length=5000,
        widget=forms.Textarea(attrs={"rows": 3}),
        help_text=_(
            "The email address of the person who made each labeller's labels, one per line, in "
            "the file's order: the numbered list of labellers on the page it was exported from. "
            "Each must be a member of this organisation who may label."
        ),
    )

    def labeller_emails(self) -> list[str]:
        """Call after `is_valid()`."""
        lines = (line.strip() for line in self.cleaned_data["labellers"].splitlines())
        return [line for line in lines if line]


class CompareForm(forms.Form):
    """Two evaluations to show side by side."""

    first = forms.ModelChoiceField(
        label=_("First evaluation"),
        queryset=EvaluationRun.all_organisations.none(),
        to_field_name="public_id",
        empty_label=None,
    )
    second = forms.ModelChoiceField(
        label=_("Second evaluation"),
        queryset=EvaluationRun.all_organisations.none(),
        to_field_name="public_id",
        empty_label=None,
    )

    def __init__(
        self, data: Mapping[str, Any] | None = None, *, runs: QuerySet[EvaluationRun]
    ) -> None:
        super().__init__(data)
        for name in ("first", "second"):
            cast("forms.ModelChoiceField[EvaluationRun]", self.fields[name]).queryset = runs


class FloorForm(forms.Form):
    """One of the floor scores whose effect the evaluation reports, or none."""

    NO_FLOOR = "none"

    floor_score = forms.ChoiceField(label=_("Floor score"))

    def __init__(
        self, data: Mapping[str, Any] | None = None, *, floor_scores: Iterable[float]
    ) -> None:
        super().__init__(data)
        cast(forms.ChoiceField, self.fields["floor_score"]).choices = [
            (self.NO_FLOOR, _("No floor")),
            *((str(floor), f"{floor:.2f}") for floor in floor_scores),
        ]

    def chosen(self) -> float | None:
        """Call after `is_valid()`."""
        value = self.cleaned_data["floor_score"]
        return None if value == self.NO_FLOOR else float(value)
