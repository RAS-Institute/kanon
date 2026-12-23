"""Typed readers over the process environment: the only place Kanon reads a setting from.

Each reader takes the variable's name and, where one makes sense, a default. A variable that
is unset or empty and has no default raises `MissingEnvironmentVariableError` naming it, so a
deployment that forgot a secret refuses to start instead of running on a guess.
"""

import base64
import os
from collections.abc import Collection
from typing import Any
from urllib.parse import unquote, urlsplit

from kanon.config.errors import InvalidEnvironmentVariableError, MissingEnvironmentVariableError

_TRUE_WORDS = frozenset({"1", "true", "yes", "on"})
_FALSE_WORDS = frozenset({"0", "false", "no", "off"})
_POSTGRES_SCHEMES = frozenset({"postgres", "postgresql"})
# The bar Django's own deploy check (security.W009) sets for a signing key.
SECRET_KEY_MIN_LENGTH = 50
SECRET_KEY_MIN_DISTINCT_CHARACTERS = 5
FERNET_KEY_BYTES = 32


def _read(name: str) -> str | None:
    value = os.environ.get(name, "").strip()
    return value or None


def env_str(name: str, *, default: str | None = None, choices: Collection[str] = ()) -> str:
    """Return the variable as text; with `choices`, refuse any value outside them."""
    value = _read(name)
    if value is None:
        if default is None:
            raise MissingEnvironmentVariableError(name)
        value = default
    if choices and value not in choices:
        raise InvalidEnvironmentVariableError(name, "one of " + ", ".join(sorted(choices)))
    return value


def env_secret_key(name: str, *, published: Collection[str]) -> str:
    """Return the variable as a signing key strong enough for production: at least 50
    characters, at least 5 of them distinct, and none of the `published` values (such as the
    one in `.env.example`, which anyone can read in the public repository)."""
    value = env_str(name)
    if (
        len(value) < SECRET_KEY_MIN_LENGTH
        or len(set(value)) < SECRET_KEY_MIN_DISTINCT_CHARACTERS
        or value in published
    ):
        raise InvalidEnvironmentVariableError(
            name,
            f"a random value of at least {SECRET_KEY_MIN_LENGTH} characters with at least "
            f"{SECRET_KEY_MIN_DISTINCT_CHARACTERS} distinct ones, not a published example",
        )
    return value


def env_fernet_key(name: str) -> str:
    """Return the variable as a Fernet key: 32 bytes in URL-safe base64, the test
    `cryptography.fernet.Fernet` makes of its key. Checked here without importing cryptography,
    which only `kanon.ai.secrets` may use (tests/ai/test_secrets.py)."""
    value = env_str(name)
    try:
        key = base64.urlsafe_b64decode(value)
    except ValueError:  # binascii.Error for bad padding, ValueError for non-ASCII text
        key = b""
    if len(key) != FERNET_KEY_BYTES:
        raise InvalidEnvironmentVariableError(
            name, "a Fernet key: 32 bytes in URL-safe base64, as Fernet.generate_key() gives"
        )
    return value


def env_optional_str(name: str) -> str | None:
    """Return the variable as text, or None when it is not configured."""
    return _read(name)


def env_bool(name: str, *, default: bool) -> bool:
    """Return the variable as a boolean; accepts 1/0, true/false, yes/no, on/off."""
    value = _read(name)
    if value is None:
        return default
    word = value.lower()
    if word in _TRUE_WORDS:
        return True
    if word in _FALSE_WORDS:
        return False
    raise InvalidEnvironmentVariableError(name, "a boolean (1/0, true/false, yes/no, on/off)")


def env_int(name: str, *, default: int) -> int:
    """Return the variable as a positive integer."""
    value = _read(name)
    if value is None:
        return default
    if not value.isdecimal() or int(value) < 1:
        raise InvalidEnvironmentVariableError(name, "a positive whole number")
    return int(value)


def env_list(name: str) -> list[str]:
    """Return the variable as a list of its comma-separated, non-empty items."""
    return [item.strip() for item in env_str(name).split(",") if item.strip()]


def env_database(name: str) -> dict[str, Any]:
    """Return a Django database entry from a `postgresql://user:password@host:port/name` URL."""
    parts = urlsplit(env_str(name))
    database = unquote(parts.path.removeprefix("/"))
    if parts.scheme not in _POSTGRES_SCHEMES or not parts.hostname or not database:
        raise InvalidEnvironmentVariableError(
            name, "a URL of the form postgresql://user:password@host:port/name"
        )
    return {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": database,
        "USER": unquote(parts.username or ""),
        "PASSWORD": unquote(parts.password or ""),
        "HOST": parts.hostname,
        "PORT": str(parts.port or ""),
    }
