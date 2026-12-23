"""Errors that stop Kanon from starting because its configuration is unsafe or incomplete."""

from django.core.exceptions import ImproperlyConfigured


class MissingEnvironmentVariableError(ImproperlyConfigured):
    """A required environment variable is unset or empty."""

    def __init__(self, name: str) -> None:
        super().__init__(f"Environment variable {name} is required and is not set.")
        self.name = name


class InvalidEnvironmentVariableError(ImproperlyConfigured):
    """An environment variable is set to a value its reader cannot accept."""

    def __init__(self, name: str, expected: str) -> None:
        super().__init__(f"Environment variable {name} must be {expected}.")
        self.name = name


class DebugInProductionError(ImproperlyConfigured):
    """DEBUG is on in a production deployment (docs/ARCHITECTURE.md section 10)."""

    def __init__(self) -> None:
        super().__init__("DEBUG cannot be true when KANON_ENV is production.")
