"""The upload form: one or more files, with an optional title and language."""

from typing import Any

from django import forms
from django.core.validators import RegexValidator
from django.utils.translation import gettext_lazy as _

from kanon.documents.validation import EXTENSIONS


class MultipleFileInput(forms.ClearableFileInput):
    allow_multiple_selected = True


class MultipleFileField(forms.FileField):
    """A file field that accepts several files and cleans each (Django's documented pattern)."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        kwargs.setdefault("widget", MultipleFileInput(attrs={"accept": ",".join(EXTENSIONS)}))
        super().__init__(*args, **kwargs)

    def clean(self, data: Any, initial: Any = None) -> Any:
        clean_one = super().clean
        if isinstance(data, list | tuple) and data:
            return [clean_one(each, initial) for each in data]
        # No file chosen arrives as an empty list; cleaning None reports the field as required.
        return [clean_one(data or None, initial)]


class UploadForm(forms.Form):
    # Not named `files`: that is the form attribute holding every uploaded file.
    chosen_files = MultipleFileField(label=_("Files (PDF, DOCX or Markdown)"))
    title = forms.CharField(
        label=_("Title"),
        max_length=255,
        required=False,
        help_text=_("Only when uploading one file. Leave empty to use the file's name."),
    )
    language = forms.CharField(
        label=_("Language"),
        max_length=35,
        required=False,
        validators=[
            RegexValidator(
                r"^[a-z]{2,3}(-[A-Za-z0-9]{1,8})*$",
                _("Give a language code such as “en”, “bg” or “it”."),
            )
        ],
        help_text=_("Optional: the documents' language, as a code such as “en”, “bg” or “it”."),
    )

    def clean(self) -> dict[str, Any]:
        cleaned = super().clean() or {}
        if cleaned.get("title") and len(cleaned.get("chosen_files", [])) > 1:
            self.add_error("title", _("A title can be given only when uploading one file."))
        return cleaned
