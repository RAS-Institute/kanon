"""The parameters of an assessment run, stored on the run as JSON so that a report can say how
its proposals were produced (docs/ARCHITECTURE.md constraint 7)."""

import dataclasses
from dataclasses import dataclass
from typing import Self


@dataclass(frozen=True)
class RunParameters:
    """How many passages each step of a run keeps.

    `k_per_query`: nearest passages retrieved for each query of a requirement.
    `rerank_pool`: best merged candidates the rerank model scores, when one is active.
    `proposals_per_requirement`: proposals stored per requirement.
    `display_top`: proposals the review screen shows before "show more".
    """

    k_per_query: int = 20
    rerank_pool: int = 30
    proposals_per_requirement: int = 10
    display_top: int = 5

    def as_json(self) -> dict[str, int]:
        return dataclasses.asdict(self)

    @classmethod
    def from_json(cls, stored: dict[str, int]) -> Self:
        return cls(**stored)
