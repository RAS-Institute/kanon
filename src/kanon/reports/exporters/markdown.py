"""The report as a Markdown document (CommonMark, with the tables of GitHub's dialect).

Every value the template prints passes through `markdown` or `markdown_quote`, because passage
text, titles and notes are untrusted, or, for the address of a source in the catalogue, through
`markdown_link`; a test reads the template and refuses one that does not.
"""

import re
from typing import Final

from django.template.loader import render_to_string

from kanon.matching.models import COVERAGE_STATUS_WORDING
from kanon.reports.schema import GapReportSnapshot

# The template's tags leave blank lines where they stand. A value cannot hold one: `markdown`
# writes one line, and `markdown_quote` marks every line.
_BLANK_LINES: Final = re.compile(r"\n{3,}")


class MarkdownExporter:
    media_type: Final = "text/markdown; charset=utf-8"
    extension: Final = "md"

    def render(self, snapshot: GapReportSnapshot) -> bytes:
        text = render_to_string(
            "reports/gap_report.md.txt",
            {"report": snapshot, "statuses": COVERAGE_STATUS_WORDING.values()},
        )
        return (_BLANK_LINES.sub("\n\n", text).strip() + "\n").encode()
