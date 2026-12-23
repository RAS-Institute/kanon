"""Forms of the validation interface: a decision on a record, publication and withdrawal of a
version, the record filter."""

from collections.abc import Iterable, Mapping
from typing import Any, cast

from django import forms
from django.utils.translation import gettext_lazy as _
from django.utils.translation import ngettext

from kanon.catalogue.models import RecordType, ValidationState, Verdict
from kanon.catalogue.selectors import RecordFilter

ANY = ("", _("Any"))


class DecisionForm(forms.Form):
    """The verdict comes from the button pressed. `content_hash` and `source_hash` are the
    hashes of the text and the source the page showed, so that a decision never signs off text
    the validator has not read (`services.validate.Reading`)."""

    verdict = forms.ChoiceField(choices=Verdict.choices)
    note = forms.CharField(
        label=_("Note"),
        required=False,
        widget=forms.Textarea(attrs={"rows": 3}),
        help_text=_("Required to reject: say what is wrong, so that the files can be corrected."),
    )
    content_hash = forms.CharField(max_length=64, widget=forms.HiddenInput)
    # Empty for a record that quotes nothing (a provision with relation none_found).
    source_hash = forms.CharField(max_length=64, required=False, widget=forms.HiddenInput)


class PublishForm(forms.Form):
    """Publication of a version with `unvalidated` unvalidated records. The validator types
    their number, which `services.publish` compares with the count at the time of publishing; a
    version with none has no field to fill. `withdraws` carries the version of the layer the
    page named as withdrawn by the publication, which `services.publish` compares with the one
    it would withdraw. The page renders this form, and the view validates the post with
    it, so the fields are defined once."""

    acknowledge_unvalidated = forms.IntegerField(min_value=0)
    withdraws = forms.CharField(max_length=50, required=False, widget=forms.HiddenInput)

    def __init__(
        self,
        data: Mapping[str, Any] | None = None,
        *,
        unvalidated: int,
        withdraws: str = "",
        auto_id: str = "id_%s",
    ) -> None:
        super().__init__(data, initial={"withdraws": withdraws}, auto_id=auto_id)
        if not unvalidated:
            del self.fields["acknowledge_unvalidated"]
            return
        self.fields["acknowledge_unvalidated"].label = ngettext(
            "%(count)d record is unvalidated. Type %(count)d to publish it unvalidated:",
            "%(count)d records are unvalidated. Type %(count)d to publish them unvalidated:",
            unvalidated,
        ) % {"count": unvalidated}

    def acknowledged(self) -> int | None:
        """The number typed, or None when the version had nothing to acknowledge. Call after
        `is_valid()`."""
        value: int | None = self.cleaned_data.get("acknowledge_unvalidated")
        return value

    def named_withdrawal(self) -> str:
        """The version of the layer the page named as withdrawn, empty when it named none.
        Call after `is_valid()`."""
        value: str = self.cleaned_data["withdraws"]
        return value


class WithdrawForm(forms.Form):
    """Withdrawal of a published version, which is final: the box must be ticked."""

    confirm = forms.BooleanField(
        label=_(
            "Withdraw this version. A withdrawn version is never published again; a correction "
            "is a new version."
        )
    )


class RecordFilterForm(forms.Form):
    """Narrows a version's records by validation state, kind and Member State (GET)."""

    state = forms.ChoiceField(
        label=_("State"), choices=[ANY, *ValidationState.choices], required=False
    )
    kind = forms.ChoiceField(label=_("Kind"), choices=[ANY, *RecordType.choices], required=False)
    member_state = forms.ChoiceField(label=_("Member State"), required=False)

    def __init__(self, data: Any, member_states: Iterable[str]) -> None:
        super().__init__(data)
        field = cast(forms.ChoiceField, self.fields["member_state"])
        field.choices = [ANY, *((code, code) for code in sorted(set(member_states)))]

    def record_filter(self) -> RecordFilter:
        """The filter the form describes; a value the form refuses filters nothing."""
        if not self.is_valid():
            return RecordFilter()
        data = self.cleaned_data
        return RecordFilter(
            state=ValidationState(data["state"]) if data["state"] else None,
            record_type=RecordType(data["kind"]) if data["kind"] else None,
            member_state=data["member_state"] or None,
        )
