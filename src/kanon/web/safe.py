"""The only module allowed to switch autoescaping off, for example with `mark_safe`.

Autoescaping is how Kanon keeps text from uploaded documents and model output inert in a page
(docs/ARCHITECTURE.md section 8). Marking a string safe switches that off, so it happens here and
nowhere else. Outside this module these are refused:

- by ruff's banned-API rule (TID251, configured in pyproject.toml): `django.utils.safestring`
  (`mark_safe`, `SafeString`, `SafeData`), the same names and `html_safe` re-exported by
  `django.utils.html`, and the `safe` and `safeseq` filters of `django.template.defaultfilters`;
- by the gate (`scripts/check_autoescape.py`), in Python: any use of `__html__`, which Django
  trusts as already escaped, and `autoescape` given any value but `True`, as to a template
  `Context` or `Engine`;
- by the gate, in templates: `|safe`, `|safeseq`, `{% filter safe %}` and
  `{% autoescape off %}`.

A reviewer reads each function added here. The three below write untrusted text into a Markdown
document (the gap report's export): what they return is escaped for Markdown and for HTML text,
so a second, HTML-only escape would show a reader `&amp;lt;`. It is not escaped for an HTML
attribute, where quotation marks matter: use them in Markdown templates only.
"""

import re
from typing import Final

from django.utils.safestring import SafeString, mark_safe

# What each character that Markdown or HTML gives a meaning anywhere in a line is written as.
# The pipe is an entity, not a backslash escape, because renderers disagree on how a table cell
# reads a backslash before a pipe. `$` starts a formula on some renderers.
_ANYWHERE: Final = str.maketrans(
    {
        "&": "&amp;",
        "<": "&lt;",
        ">": "&gt;",
        "|": "&#124;",
        **{character: f"\\{character}" for character in "\\`*_[]#~$"},
    }
)
# What has a meaning only where a block may start: a list marker, a rule, the underline of a
# heading, a table's delimiter row, the number of a numbered list.
_AT_START: Final = re.compile(r"^(?:(?=[-+=:])|([0-9]+)(?=[.)](?:\s|$)))")
# What GitHub's dialect makes a link of without any markup. An escaped colon or full stop ends
# the first two. An email address is recognised after escapes are resolved, so an empty HTML
# comment, which shows nothing, breaks it; not at the start of a line, where a comment would
# start a block of its own.
_WEB_ADDRESS: Final = re.compile(r"(?=://)|(?<=www)(?=\.)", re.IGNORECASE)
_EMAIL_SIGN: Final = re.compile(r"(?<=\S)@")
# Inside the angle brackets of a link's destination.
_IN_DESTINATION: Final = str.maketrans({"&": "&amp;", "<": "\\<", ">": "\\>", "\\": "\\\\"})


def _escaped_line(line: str) -> str:
    """One line of text, without the white space around it, which Markdown would drop or read
    as the start of a code block."""
    text = _WEB_ADDRESS.sub(r"\\", line.strip().translate(_ANYWHERE))
    return _AT_START.sub(r"\1\\", _EMAIL_SIGN.sub("<!-- -->@", text))


def markdown_inline(value: object) -> SafeString:
    """The value as text on one line of a Markdown document: in a sentence, a heading, a list
    item or a table cell. Line breaks become spaces, so it cannot start a block of its own."""
    return mark_safe(_escaped_line(" ".join(str(value).split())))  # noqa: S308 -- escaped above


def markdown_link(url: str) -> SafeString:
    """The address, which holds no white space, as a link to exactly itself, for the sources of
    quotations. The one link the document has: only an address from the catalogue goes here."""
    return mark_safe(f"[{_escaped_line(url)}](<{url.translate(_IN_DESTINATION)}>)")  # noqa: S308 -- escaped above


def markdown_quote(text: str) -> SafeString:
    """The text as a Markdown block quotation that keeps its line breaks (two spaces at the end
    of a line). Every line carries the quotation mark, so none can end the quotation."""
    lines = (_escaped_line(line) for line in text.splitlines())
    return mark_safe("\n".join(f"> {line}  " if line else ">" for line in lines))  # noqa: S308 -- escaped above
