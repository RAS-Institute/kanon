"""Reads a Markdown document as GitHub's dialect does, bare addresses included: CommonMark with
tables, strikethrough and extended autolinks (GitHub Flavored Markdown specification, 6.9).

markdown-it-py finds bare addresses only with a further package, so the rule is written here. It
errs towards finding a link: it does not check that a domain is valid, nor where a link ends.
"""

import re
from typing import Final

from markdown_it import MarkdownIt
from markdown_it.rules_core import StateCore
from markdown_it.token import Token

# An address with a scheme or `www.` is recognised in the source as it is written, so an escaped
# character inside it (a `text_special` token) keeps it from being one.
_WEB_ADDRESS: Final = re.compile(r"(?:https?|ftp)://[^\s<]+|www\.[^\s<]+", re.IGNORECASE)
# An email address is recognised in the text as read, after every escape is resolved.
_EMAIL_ADDRESS: Final = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")


def tokens_of(document: str) -> list[Token]:
    """The document's tokens, inline ones included. A bare address that becomes a link is given
    as a pair of link tokens ahead of the text that holds it."""
    parser = MarkdownIt("commonmark").enable(["table", "strikethrough"])
    parser.core.ruler.after("inline", "bare_addresses", _bare_addresses)
    return [token for block in parser.parse(document) for token in (block, *(block.children or []))]


def links_of(document: str) -> list[str]:
    """The address of each link in the document, in order."""
    return [str(each.attrs["href"]) for each in tokens_of(document) if each.type == "link_open"]


def _bare_addresses(state: StateCore) -> None:
    for block in state.tokens:
        if block.children:
            block.children = _with_links(block.children)


def _with_links(children: list[Token]) -> list[Token]:
    """The inline tokens, each run of text outside a link preceded by the links found in it."""
    result: list[Token] = []
    run: list[Token] = []
    in_link = False
    for token in children:
        if token.type in {"text", "text_special"} and not in_link:
            run.append(token)
            continue
        result += [*_links_in(run), *run, token]
        run = []
        in_link = token.type == "link_open" or (in_link and token.type != "link_close")
    return [*result, *_links_in(run), *run]


def _links_in(run: list[Token]) -> list[Token]:
    written = [each.content for each in run if each.type == "text"]
    found = [address for text in written for address in _WEB_ADDRESS.findall(text)]
    found += _EMAIL_ADDRESS.findall("".join(each.content for each in run))
    return [
        token
        for address in found
        for token in (
            Token("link_open", "a", 1, attrs={"href": address}),
            Token("link_close", "a", -1),
        )
    ]
