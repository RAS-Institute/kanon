"""Provider API keys: encrypted at rest, readable only through `kanon.ai.secrets`."""

import ast
from pathlib import Path

import pytest
from cryptography.fernet import Fernet
from pytest_django.fixtures import Settings

from kanon.ai.errors import ApiKeyEncryptionUnavailableError, ApiKeyUnreadableError
from kanon.ai.secrets import reveal_api_key, set_api_key
from tests.factories import make_provider

API_KEY = "sk-test-only-not-a-real-key"
SOURCE_ROOT = Path(__file__).resolve().parents[2] / "src"


@pytest.mark.django_db
def test_an_api_key_round_trips_through_the_database(settings: Settings) -> None:
    settings.KANON_FERNET_KEY = Fernet.generate_key().decode()
    provider = make_provider()

    set_api_key(provider, API_KEY)
    provider.save()
    provider.refresh_from_db()

    assert API_KEY not in provider.api_key_encrypted
    assert reveal_api_key(provider) == API_KEY


@pytest.mark.django_db
def test_the_api_key_is_not_in_the_providers_repr(settings: Settings) -> None:
    settings.KANON_FERNET_KEY = Fernet.generate_key().decode()
    provider = make_provider()
    set_api_key(provider, API_KEY)

    assert API_KEY not in repr(provider)
    assert API_KEY not in str(provider)


@pytest.mark.django_db
def test_a_provider_without_a_key_reveals_none_even_without_a_fernet_key(
    settings: Settings,
) -> None:
    settings.KANON_FERNET_KEY = None
    provider = make_provider()
    set_api_key(provider, None)

    assert reveal_api_key(provider) is None


@pytest.mark.parametrize("fernet_key", [None, "not-a-fernet-key"])
@pytest.mark.django_db
def test_without_a_valid_fernet_key_no_api_key_is_stored(
    settings: Settings, fernet_key: str | None
) -> None:
    settings.KANON_FERNET_KEY = fernet_key

    with pytest.raises(ApiKeyEncryptionUnavailableError, match="KANON_FERNET_KEY"):
        set_api_key(make_provider(), API_KEY)


@pytest.mark.django_db
def test_a_key_stored_under_another_fernet_key_is_reported_unreadable(
    settings: Settings,
) -> None:
    settings.KANON_FERNET_KEY = Fernet.generate_key().decode()
    provider = make_provider()
    set_api_key(provider, API_KEY)
    settings.KANON_FERNET_KEY = Fernet.generate_key().decode()

    with pytest.raises(ApiKeyUnreadableError, match=provider.name):
        reveal_api_key(provider)


def test_only_the_secrets_module_reads_the_encrypted_key_or_uses_fernet() -> None:
    allowed = {SOURCE_ROOT / "kanon/ai/secrets.py", SOURCE_ROOT / "kanon/ai/models.py"}
    offenders = [
        str(path.relative_to(SOURCE_ROOT))
        for path in sorted(SOURCE_ROOT.rglob("*.py"))
        if "migrations" not in path.parts
        and path not in allowed
        and _touches_the_encrypted_key(path)
    ]

    assert offenders == []


def _touches_the_encrypted_key(path: Path) -> bool:
    """Whether the module names the encrypted key field or imports the cryptography package."""
    names: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Attribute):
            names.add(node.attr)
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            names.add(node.value)
        elif isinstance(node, ast.ImportFrom):
            names.add((node.module or "").partition(".")[0])
        elif isinstance(node, ast.Import):
            names.update(alias.name.partition(".")[0] for alias in node.names)
    return bool(names & {"api_key_encrypted", "cryptography"})
