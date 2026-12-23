"""Errors raised when an audit event cannot be recorded."""


class AuditError(Exception):
    """Base class: an audit event was refused."""


class BannedAuditKeyError(AuditError):
    """The event's data holds a key that must never be stored, such as passage text or an API
    key (the same list the log filter drops, `kanon.audit.banned_keys.BANNED_KEYS`)."""

    def __init__(self, key: str) -> None:
        super().__init__(f"Audit event data must not carry the key {key!r}.")
        self.key = key


class UndeclaredOriginError(AuditError):
    """An event was recorded by code that no entry point declared an origin for
    (`kanon.audit.origins`)."""

    def __init__(self, action: str) -> None:
        super().__init__(
            f"Audit event {action!r} has no origin: run it inside "
            "kanon.audit.origins.declared_origin(...), as every request, command and task does."
        )
