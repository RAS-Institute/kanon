"""The snapshot itself, as `schemas/gap-report-1.json` describes it."""

from typing import Final

from kanon.reports.schema import GapReportSnapshot


class JsonExporter:
    media_type: Final = "application/json"
    extension: Final = "json"

    def render(self, snapshot: GapReportSnapshot) -> bytes:
        return (snapshot.model_dump_json(indent=2) + "\n").encode()
