"""How far two labellers agree on one requirement: a pure function of four counts."""

from dataclasses import dataclass


@dataclass(frozen=True)
class Agreement:
    """The passages both labellers have read for one requirement, by who marked them."""

    both: int
    only_first: int
    only_second: int
    neither: int

    @property
    def either(self) -> int:
        return self.both + self.only_first + self.only_second

    @property
    def share(self) -> float | None:
        """Of the passages at least one of them marked, the share both marked; None when neither
        marked any."""
        return self.both / self.either if self.either else None

    @property
    def kappa(self) -> float | None:
        """Cohen's kappa over every passage both have read: how far their agreement on "evidence"
        and "not evidence" exceeds what chance would give. None where it is undefined: they read
        no passage, or both gave every passage the same one answer.

        Written with whole counts, equal to (observed - expected) / (1 - expected), so that only
        the last division rounds.
        """
        first_marked, second_marked = self.both + self.only_first, self.both + self.only_second
        first_left, second_left = (
            self.only_second + self.neither,
            self.only_first + self.neither,
        )
        chance = first_marked * second_left + second_marked * first_left
        if not chance:
            return None
        return 2 * (self.both * self.neither - self.only_first * self.only_second) / chance
