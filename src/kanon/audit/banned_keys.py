"""The keys that neither an audit event nor a log line may carry (docs/ARCHITECTURE.md sections 6
and 8).

The list lives in `audit`, the leaf app, so that both `audit.services` and the log filter in
`kanon.config.log` can import it. It used to live in `kanon.config.log`, which made `audit`
depend on the composition root; the app-boundary import contract refuses that.
"""

from typing import Final

BANNED_KEYS: Final = frozenset({"text", "passage", "api_key", "filename"})
