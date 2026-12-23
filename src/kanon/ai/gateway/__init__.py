"""The only way Kanon calls a model (docs/ARCHITECTURE.md constraint 4 and section 6).

The package's names are its entries and the values they return, and nothing else: no call
behind them, no limit and no module they use is bound here. Each work entry
takes the identity of the profile its caller expects (`kanon.ai.identity`) and calls that
profile only while it is the active one of its role. The entries are written in
`kanon.ai.gateway.entries`; the calls behind them in `kanon.ai.gateway.calls`; the connection
test's probe, the one entry that takes a profile the caller chose, in
`kanon.ai.gateway.probe`. Import contracts in pyproject.toml keep all three modules to the
package (and the probe to the connection test), so the only route past an entry is an import
by full name, which those contracts refuse.

Text goes in and vectors, scores or text come out: the gateway knows no requirement or passage.
"""

import sys as _sys
import types as _types

from kanon.ai.gateway.entries import (
    Explanation,
    Reranking,
    active_embed_identity,
    active_identity,
    adapter_kind_serves,
    embed_passages,
    embed_queries,
    explain,
    rerank,
)

__all__ = [
    "Explanation",
    "Reranking",
    "active_embed_identity",
    "active_identity",
    "adapter_kind_serves",
    "embed_passages",
    "embed_queries",
    "explain",
    "rerank",
]


class _SealedPackage(_types.ModuleType):
    """This package, refusing to hold its own submodules as attributes.

    The import system binds each submodule it loads as an attribute of its package, so
    `gateway.entries`, `gateway.calls` and `gateway.probe` would reach the calls behind the
    entries, and the probe of any profile, by an attribute access that no import contract
    sees. Refusing the binding leaves only the import by full name, which the contracts
    govern.

    What it does not cover: a module found through `sys.modules` or `importlib` by its name
    string, which no static check sees; review refuses either outside the tests.
    """

    def __setattr__(self, name: str, value: object) -> None:
        if isinstance(value, _types.ModuleType) and value.__name__ == f"{self.__name__}.{name}":
            return
        super().__setattr__(name, value)


_sys.modules[__name__].__class__ = _SealedPackage
# Bound by the import above, before this package was sealed.
delattr(_sys.modules[__name__], "entries")
delattr(_sys.modules[__name__], "calls")
