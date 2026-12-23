"""The shape every exporter has."""

from typing import Protocol

from kanon.reports.schema import GapReportSnapshot


class Exporter(Protocol):
    @property
    def media_type(self) -> str:
        """The `Content-Type` the file is served with."""
        ...

    @property
    def extension(self) -> str:
        """The end of the file's name, without the full stop."""
        ...

    def render(self, snapshot: GapReportSnapshot) -> bytes:
        """The file. The same snapshot gives the same bytes: an exporter reads no database, no
        clock and nothing else that is not in the snapshot."""
        ...
