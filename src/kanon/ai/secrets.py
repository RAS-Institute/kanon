"""Provider API keys, encrypted at rest with Fernet under KANON_FERNET_KEY.

`set_api_key` and `reveal_api_key` are the only functions that touch a plaintext key, and no
other module in Kanon reads `Provider.api_key_encrypted` (a test holds the codebase to that).
The plaintext goes from a form into `set_api_key`, and from `reveal_api_key` into the request
to the provider; never into a form's initial value, a template, a log line or an audit event.
"""

from cryptography.fernet import Fernet, InvalidToken
from django.conf import settings

from kanon.ai.errors import ApiKeyEncryptionUnavailableError, ApiKeyUnreadableError
from kanon.ai.models import Provider


def set_api_key(provider: Provider, api_key: str | None) -> None:
    """Store the key on the provider, encrypted; None removes it. The caller saves the
    provider."""
    if api_key is None:
        provider.api_key_encrypted = ""
        return
    provider.api_key_encrypted = _fernet().encrypt(api_key.encode()).decode("ascii")


def has_api_key(provider: Provider) -> bool:
    return bool(provider.api_key_encrypted)


def reveal_api_key(provider: Provider) -> str | None:
    """The provider's key in plaintext, or None when it has none. Call it only to send the
    key to the provider."""
    if not has_api_key(provider):
        return None
    try:
        return _fernet().decrypt(provider.api_key_encrypted).decode()
    except InvalidToken as error:
        raise ApiKeyUnreadableError(provider.name) from error


def _fernet() -> Fernet:
    key = settings.KANON_FERNET_KEY
    if key is None:
        raise ApiKeyEncryptionUnavailableError
    try:
        return Fernet(key)
    except ValueError as error:
        raise ApiKeyEncryptionUnavailableError from error
