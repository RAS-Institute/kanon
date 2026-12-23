"""Errors and problem reports of the catalogue package."""

from dataclasses import dataclass


@dataclass(frozen=True, order=True)
class Problem:
    """One thing wrong with a bundle: the file, a JSON pointer into it, and what is wrong.

    The pointer is empty when the problem concerns the whole file.
    """

    file: str
    pointer: str
    message: str


@dataclass(frozen=True, order=True)
class QuoteProblem:
    """A quotation or a snapshot that does not hold up against its source.

    `key` is the record whose text, or the source whose snapshot, is at fault, so that the
    person correcting the bundle can find it without reading the pointer.
    """

    file: str
    key: str
    pointer: str
    message: str


class CatalogueError(Exception):
    """Base of the errors this package raises."""


class BundleInvalid(CatalogueError):  # noqa: N818 -- reads as the outcome: this bundle is invalid
    """The bundle breaks the file format. Carries every problem found, not only the first."""

    def __init__(self, problems: list[Problem]) -> None:
        self.problems = tuple(sorted(problems))
        super().__init__(f"the catalogue bundle has {len(self.problems)} problem(s)")


class ArchiveRefusedError(CatalogueError):
    """A packed bundle was refused before any of it was read as catalogue data."""
