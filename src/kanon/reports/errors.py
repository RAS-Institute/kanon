"""Errors raised by reports."""

from django.utils.translation import gettext as _


class ReportsError(Exception):
    """Base class: an operation on a report was refused."""


class UnknownFormatError(ReportsError):
    """A report was asked for in a format no exporter writes."""

    def __init__(self, name: str) -> None:
        super().__init__(f"Gap reports are not exported as {name!r}.")


class ReportRenderingError(ReportsError):
    """The PDF could not be rendered as designed, for example because a bundled font cannot be
    read. Nothing is served in its place."""


class PdfPendingError(ReportsError):
    """The report's PDF is asked for before the worker has written it."""

    def __init__(self) -> None:
        super().__init__(
            _("The PDF of this report is still being prepared. Try again in a few minutes.")
        )


class PdfFailedError(ReportsError):
    """The report's PDF is asked for after the worker failed to write it, or its file is gone or
    altered. `reason` says which, for a person."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
