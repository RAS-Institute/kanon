"""The heading path that DOCX and Markdown parsers keep while they walk a document."""


class HeadingTrail:
    """The headings above the current point, outermost first.

    A heading of level N replaces the heading at level N and everything below it. A skipped
    level (a level-3 heading straight under a level-1 one) leaves no empty entry in the path.
    """

    def __init__(self) -> None:
        self._levels: list[tuple[int, str]] = []

    @property
    def path(self) -> tuple[str, ...]:
        return tuple(text for _, text in self._levels)

    def enter(self, level: int, text: str) -> tuple[str, ...]:
        """Record a heading and return its own path, which ends with its text."""
        self._levels = [entry for entry in self._levels if entry[0] < level]
        self._levels.append((level, text))
        return self.path
