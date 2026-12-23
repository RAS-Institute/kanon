"""Errors raised by evaluation. Each is shown to the person who asked, so each is translated and
says what to do next."""

from collections.abc import Sequence
from typing import Final

from django.template.defaultfilters import filesizeformat
from django.utils.translation import gettext as _

# How many problems of an imported file are spelt out; the rest are counted.
PROBLEMS_SHOWN: Final = 50


class EvaluationError(Exception):
    """Base class: an evaluation operation was refused."""


class NotEvaluationOrganisationError(EvaluationError):
    """Gold sets exist only in organisations flagged as evaluation organisations."""

    def __init__(self) -> None:
        super().__init__(_("This organisation is not an evaluation organisation."))


class CatalogueVersionNotPublishedError(EvaluationError):
    """A gold set is made only on a published catalogue version."""

    def __init__(self, version_label: str) -> None:
        super().__init__(
            _("%(version)s is not published, so no gold set can use it.")
            % {"version": version_label}
        )


class NoDocumentsError(EvaluationError):
    """A gold set needs at least one document."""

    def __init__(self) -> None:
        super().__init__(_("Choose at least one document for the gold set."))


class DocumentNotReadyError(EvaluationError):
    """A chosen document is not one of the organisation's ready documents."""

    def __init__(self) -> None:
        super().__init__(
            _("A chosen document is not ready: it was deleted or is being read. Choose again.")
        )


class NotInGoldSetError(EvaluationError):
    """A label or mark names a requirement, document or passage that is not the gold set's."""

    def __init__(self) -> None:
        super().__init__(
            _("That requirement, document or passage is not part of this gold set. Open it again.")
        )


class GoldSetFrozenError(EvaluationError):
    """A frozen gold set takes no change."""

    def __init__(self) -> None:
        super().__init__(_("This gold set is frozen, so its labels no longer change."))


class GoldSetNotFrozenError(EvaluationError):
    """A gold set is exported once frozen: the file shows every labeller's labels, which no
    labeller may see while labelling."""

    def __init__(self) -> None:
        super().__init__(
            _("This gold set is still open for labelling. Freeze it before exporting it.")
        )


class GoldSetOpenError(EvaluationError):
    """Only a frozen gold set is evaluated: the labels of an open one still change."""

    def __init__(self) -> None:
        super().__init__(
            _("This gold set is still open for labelling. Freeze it before evaluating against it.")
        )


class NoDocumentLeftError(EvaluationError):
    """Every document of the gold set was deleted, so there is nothing to rank or export."""

    def __init__(self) -> None:
        super().__init__(_("Every document of this gold set was deleted, so nothing is left."))


class DocumentReadAgainError(EvaluationError):
    """The labels are on passages that the current embedding space does not hold: another
    version of the parser or chunker cut them."""

    def __init__(self, title: str) -> None:
        super().__init__(
            _(
                "The labels on “%(title)s” belong to an earlier reading of it, made by another "
                "version of Kanon, whose passages are no longer the ones ranked. Import an export "
                "of this gold set as a new one, or label the document again in a new gold set."
            )
            % {"title": title}
        )


class DocumentsChangedError(EvaluationError):
    """A document of the gold set was deleted while the evaluation ran, so its figures would mix
    two states of the set."""

    def __init__(self) -> None:
        super().__init__(
            _("A document of this gold set was deleted during the evaluation. Start another one.")
        )


class EvaluationRunNotFoundError(EvaluationError):
    """A job names an evaluation run that is not the named organisation's. Plain English: it
    reports a misdirected job to an operator."""

    def __init__(self, run_id: int, organisation_id: int) -> None:
        super().__init__(
            f"Evaluation run {run_id} does not exist in organisation {organisation_id}."
        )


class FloorNotShownError(EvaluationError):
    """A floor score is set only to a value whose effect this evaluation reports."""

    def __init__(self) -> None:
        super().__init__(
            _("Choose one of the floor scores in this evaluation's table, or no floor.")
        )


class SpaceNotCurrentError(EvaluationError):
    """A floor score on an embedding space that is not the current one would affect no later
    ranking."""

    def __init__(self) -> None:
        super().__init__(
            _(
                "This evaluation did not use the current embedding space, so a floor score set "
                "from it would affect no later ranking. Evaluate the gold set again, and set the "
                "floor score from that evaluation."
            )
        )


class GoldSetIncompleteError(EvaluationError):
    """Nobody has marked every requirement and document of the gold set as read. `missing`
    names the pairs left for the labeller who has read most."""

    def __init__(self, missing: Sequence[str]) -> None:
        super().__init__(
            _(
                "A gold set is frozen only once one person has marked every document as read for "
                "every requirement. Not yet read by the labeller who has read most: %(missing)s."
            )
            % {"missing": "; ".join(missing) or _("the gold set has no document left")}
        )


class GoldSetFileError(EvaluationError):
    """An imported file was refused as a whole; nothing of it was stored. `problems` says why, one
    entry each."""

    def __init__(self, problems: Sequence[str]) -> None:
        shown = list(problems[:PROBLEMS_SHOWN])
        if len(problems) > PROBLEMS_SHOWN:
            shown.append(_("and %(count)d more.") % {"count": len(problems) - PROBLEMS_SHOWN})
        super().__init__("\n".join(shown))
        self.problems = shown


class GoldSetFileTooLargeError(GoldSetFileError):
    """The file is larger than an import takes."""

    def __init__(self, limit_bytes: int) -> None:
        super().__init__(
            [
                _("The file is larger than the limit of %(limit)s.")
                % {"limit": filesizeformat(limit_bytes)}
            ]
        )
