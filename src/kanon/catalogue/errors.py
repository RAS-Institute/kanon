"""Errors raised by catalogue import, publication and the immutability of published versions."""

from collections.abc import Sequence

from django.utils.translation import gettext as _

from kanon_catalogue.errors import Problem, QuoteProblem


class CatalogueError(Exception):
    """Base class: a catalogue operation was refused."""


class BundleRejectedError(CatalogueError):
    """The server's own check of an uploaded bundle found problems: its format, or a quotation
    that does not occur in its source. Carries every problem, not only the first."""

    def __init__(self, problems: Sequence[Problem | QuoteProblem]) -> None:
        self.problems = tuple(problems)
        super().__init__(
            _("The catalogue bundle has %(count)d problem(s).") % {"count": len(self.problems)}
        )


class PublishedVersionReusedError(CatalogueError):
    """A bundle names a version that is already published, with different content."""

    def __init__(self, version_label: str) -> None:
        super().__init__(
            _(
                "%(version)s is already published with different content. A published version "
                "is never changed: give the bundle a new version number and upload it again."
            )
            % {"version": version_label}
        )


class PublishedRecordError(CatalogueError):
    """A record of a published or withdrawn version was about to be saved or deleted."""

    def __init__(self, model_label: str) -> None:
        super().__init__(
            f"{model_label} belongs to a version that is no longer a draft; it cannot change. "
            "A correction is a new version."
        )


class StaffRequiredError(CatalogueError):
    """Only active staff may upload a catalogue bundle."""

    def __init__(self) -> None:
        super().__init__(_("Only staff can upload a catalogue bundle."))


class ValidatorRequiredError(CatalogueError):
    """Only active staff who are validators may sign off records, or publish or withdraw a
    version."""

    def __init__(self) -> None:
        super().__init__(
            _(
                "Only staff validators can validate, publish or withdraw a catalogue or "
                "national layer."
            )
        )


class OwnUploadError(CatalogueError):
    """A validator was about to decide on a record of a version they uploaded themselves."""

    def __init__(self, version_label: str) -> None:
        super().__init__(
            _(
                "You uploaded %(version)s, so you cannot validate its records. Another "
                "validator must sign them off."
            )
            % {"version": version_label}
        )


class NoteRequiredError(CatalogueError):
    """A rejection without a note: the extraction side needs to know what to correct."""

    def __init__(self) -> None:
        super().__init__(_("Say in the note why the record is rejected."))


class RecordChangedError(CatalogueError):
    """The record's text or its source changed (a re-import), or the record went away, after
    the validator read it, so a decision would sign off text they have not seen."""

    def __init__(self, key: str) -> None:
        super().__init__(
            _("%(key)s changed since you opened it. Read it again before deciding.") % {"key": key}
        )


class NotDraftError(CatalogueError):
    """The version is already published or withdrawn."""

    def __init__(self, version_label: str) -> None:
        super().__init__(_("%(version)s is not a draft.") % {"version": version_label})


class NotPublishedError(CatalogueError):
    """Only a published version can be withdrawn: a draft is replaced by uploading it again,
    and a withdrawn version stays withdrawn."""

    def __init__(self, version_label: str) -> None:
        super().__init__(
            _("%(version)s is not published, so it cannot be withdrawn.")
            % {"version": version_label}
        )


class CatalogueNotPublishedError(CatalogueError):
    """A national layer was to be published on a catalogue version that is still a draft."""

    def __init__(self, version_label: str) -> None:
        super().__init__(
            _("Publish the catalogue version %(version)s before any national layer on it.")
            % {"version": version_label}
        )


class RejectedRecordsError(CatalogueError):
    """A version cannot be published while a validator has rejected one of its records."""

    def __init__(self, count: int) -> None:
        super().__init__(
            _(
                "%(count)d record(s) are rejected. Correct them in the catalogue files and "
                "upload the bundle again before publishing."
            )
            % {"count": count}
        )
        self.count = count


class ReplacedLayerChangedError(CatalogueError):
    """The layer a publication would withdraw is not the one the page named: another
    layer of that Member State was published or withdrawn since the page was shown."""

    def __init__(self, named: str, current: str) -> None:
        super().__init__(
            _(
                "The page named %(named)s as the layer this publication withdraws, and it would "
                "now withdraw %(current)s. Reload the page and publish again."
            )
            % {"named": named or _("no layer"), "current": current or _("no layer")}
        )


class UnvalidatedCountMismatchError(CatalogueError):
    """Publishing with unvalidated records needs the exact current count acknowledged."""

    def __init__(self, unvalidated: int, acknowledged: int | None) -> None:
        super().__init__(
            _(
                "%(unvalidated)d record(s) are unvalidated, and %(acknowledged)s were "
                "acknowledged. Acknowledge the current count to publish them unvalidated."
            )
            % {"unvalidated": unvalidated, "acknowledged": acknowledged or 0}
        )
        self.unvalidated = unvalidated
