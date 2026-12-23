"""Errors raised by matching.

Those that report a misdirected job, not something a person did, are plain English for an
operator, like `kanon.documents.errors.DocumentNotFoundError`, which the jobs also raise:
`EmbeddingSpaceNotFoundError`, `CatalogueVersionNotFoundError` and `RunNotFoundError`. The
refusals of a run a person asked for are translated and shown to that person.
"""

from django.utils.translation import gettext as _

from kanon.ai.errors import AiError


class MatchingError(Exception):
    """Base class: a matching operation was refused."""


class EmbeddingSpaceNotFoundError(MatchingError):
    """A job names an embedding space that does not exist."""

    def __init__(self, space_id: int) -> None:
        super().__init__(f"Embedding space {space_id} does not exist.")


class EmbeddingSpaceClosedError(MatchingError):
    """A space made under an earlier rule for the text sent to the model takes no new vector: a
    job queued, or a run created, before the rule changed (`kanon.matching.spaces`)."""

    def __init__(self) -> None:
        super().__init__(
            _(
                "Kanon has changed how it prepares text for the embedding model since this was "
                "started, and vectors made in two ways are never mixed. Start a new run."
            )
        )


def shown_reason(error: Exception, fault: str) -> str:
    """The reason a person is shown for work stopped by `error`: a model provider's refusal or
    failure (`kanon.ai.errors` are written for them and quote no text) and a closed embedding
    space say what they are; anything else is a fault in Kanon, for which `fault` is shown and
    whose details are in the worker's log."""
    return str(error) if isinstance(error, AiError | EmbeddingSpaceClosedError) else fault


class CatalogueVersionNotFoundError(MatchingError):
    """A job names a catalogue version that does not exist."""

    def __init__(self, version_id: int) -> None:
        super().__init__(f"Catalogue version {version_id} does not exist.")


class RunNotFoundError(MatchingError):
    """A job names an assessment run that is not the named organisation's."""

    def __init__(self, run_id: int, organisation_id: int) -> None:
        super().__init__(
            f"Assessment run {run_id} does not exist in organisation {organisation_id}."
        )


class CatalogueVersionNotPublishedError(MatchingError):
    """A run reads only a published catalogue version."""

    def __init__(self, version_label: str) -> None:
        super().__init__(
            _("%(version)s is not published, so no run can use it.") % {"version": version_label}
        )


class NoPublishedLayerError(MatchingError):
    """A Member State was chosen that has no published national layer on the version."""

    def __init__(self, member_state: str, version_label: str) -> None:
        super().__init__(
            _("%(member_state)s has no published national layer on %(version)s.")
            % {"member_state": member_state, "version": version_label}
        )


class NoDocumentsError(MatchingError):
    """A run needs at least one document."""

    def __init__(self) -> None:
        super().__init__(_("Choose at least one document for the run."))


class DocumentNotEmbeddedError(MatchingError):
    """A run reads only documents that are ready and whose current passages all have a vector
    in the current embedding space."""

    def __init__(self, title: str) -> None:
        super().__init__(
            _(
                "“%(title)s” is not ready for a run yet: not every passage of it is embedded. "
                "The list of documents says how far it is, or why it failed."
            )
            % {"title": title}
        )


class NoEmbeddingModelError(MatchingError):
    """No embed profile is active, so there is no space to run in."""

    def __init__(self) -> None:
        super().__init__(_("No embedding model is active. Ask your administrator to activate one."))


class RunHasDecisionsError(MatchingError):
    """A run whose proposals people have decided on is not ranked again: its proposals are what
    the decisions are about."""

    def __init__(self, run_id: int) -> None:
        super().__init__(
            f"Assessment run {run_id} has review decisions, so it is not ranked again; "
            "create a new run instead."
        )


class RunNotReadyError(MatchingError):
    """Proposals are decided, and added, only on a run that is ready."""

    def __init__(self) -> None:
        super().__init__(_("This run is not ready, so its proposals cannot be reviewed yet."))


class EvidenceExampleMismatchError(MatchingError):
    """The evidence examples given with a decision are not all the proposal's requirement's, or
    were given with a verdict other than an acceptance."""

    def __init__(self) -> None:
        super().__init__(
            _(
                "Evidence examples can be ticked only when accepting, and only those of the "
                "proposal's requirement."
            )
        )


class NoteTooLongError(MatchingError):
    """A reviewer's note is longer than a decision keeps."""

    def __init__(self, limit: int) -> None:
        super().__init__(
            _("A note can have at most %(limit)d characters. Shorten it.") % {"limit": limit}
        )


class PassageNotInRunError(MatchingError):
    """A passage added by hand must be one the run reads."""

    def __init__(self) -> None:
        super().__init__(_("That passage is not one of this run's passages."))


class AlreadyProposedError(MatchingError):
    """A passage is proposed at most once per requirement in a run."""

    def __init__(self) -> None:
        super().__init__(_("That passage is already proposed for this requirement."))


class RequirementNotInRunError(MatchingError):
    """A requirement of another catalogue version than the run's."""

    def __init__(self) -> None:
        super().__init__(_("That requirement is not one of this run's catalogue version."))


class ChatModelNotActiveError(MatchingError):
    """An explanation is asked for, or its job runs, while no chat profile is active: with chat
    off, nothing calls a chat model."""

    def __init__(self) -> None:
        super().__init__(
            _("No chat model is active, so Kanon writes no explanation of a proposal.")
        )
