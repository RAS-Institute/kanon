"""The settings module, executed afresh under a controlled environment for each test."""

import runpy
from importlib.util import find_spec
from pathlib import Path
from typing import Any

import pytest
from cryptography.fernet import Fernet

from kanon.config.env import env_secret_key
from kanon.config.errors import (
    DebugInProductionError,
    InvalidEnvironmentVariableError,
    MissingEnvironmentVariableError,
)

PRODUCTION_ENVIRONMENT = {
    "KANON_ENV": "production",
    "KANON_DEBUG": "0",
    # Long enough and varied enough for production; used only by these tests.
    "KANON_SECRET_KEY": "test-only-secret-key-" + "0123456789" * 3,
    "KANON_ALLOWED_HOSTS": "kanon.example, ",
    "KANON_DATABASE_URL": "postgresql://kanon:p%40ss@db.example:6543/kanon",
    "KANON_MEDIA_ROOT": "/srv/kanon/media",
    "KANON_STATIC_ROOT": "/srv/kanon/static",
    "KANON_FERNET_KEY": Fernet.generate_key().decode("ascii"),
}
BLANK = "  "


def load_settings(monkeypatch: pytest.MonkeyPatch, **overrides: str | None) -> dict[str, Any]:
    """Run the settings module in a fresh namespace; an override of None unsets the variable."""
    for name, value in (PRODUCTION_ENVIRONMENT | overrides).items():
        if value is None:
            monkeypatch.delenv(name, raising=False)
        else:
            monkeypatch.setenv(name, value)
    spec = find_spec("kanon.config.settings")
    assert spec is not None
    assert spec.origin is not None
    return runpy.run_path(spec.origin)


def test_production_settings_refuse_debug(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(DebugInProductionError, match="DEBUG"):
        load_settings(monkeypatch, KANON_DEBUG="1")


def test_production_serves_the_collected_static_files(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = load_settings(monkeypatch)

    security = settings["MIDDLEWARE"].index("django.middleware.security.SecurityMiddleware")
    assert settings["STATIC_ROOT"] == "/srv/kanon/static"
    assert settings["MIDDLEWARE"][security + 1] == "whitenoise.middleware.WhiteNoiseMiddleware"


def test_production_refuses_to_start_without_its_static_files(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with pytest.raises(MissingEnvironmentVariableError, match="KANON_STATIC_ROOT"):
        load_settings(monkeypatch, KANON_STATIC_ROOT=None)


def test_missing_secret_key_raises_an_error_naming_it(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(MissingEnvironmentVariableError, match="KANON_SECRET_KEY") as excinfo:
        load_settings(monkeypatch, KANON_SECRET_KEY=None)

    assert excinfo.value.name == "KANON_SECRET_KEY"


def test_empty_secret_key_counts_as_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(MissingEnvironmentVariableError, match="KANON_SECRET_KEY"):
        load_settings(monkeypatch, KANON_SECRET_KEY=BLANK)


def published_development_secret_key() -> str:
    """The KANON_SECRET_KEY value published in .env.example."""
    example = Path(__file__).resolve().parents[2] / ".env.example"
    for line in example.read_text().splitlines():
        if line.startswith("KANON_SECRET_KEY="):
            return line.removeprefix("KANON_SECRET_KEY=")
    pytest.fail(".env.example sets no KANON_SECRET_KEY")


def values_of_the_production_example() -> dict[str, str]:
    """The settings in deploy/.env.example, as the operator finds them."""
    example = Path(__file__).resolve().parents[2] / "deploy" / ".env.example"
    lines = [line for line in example.read_text().splitlines() if not line.startswith("#")]
    return dict(line.split("=", 1) for line in lines if line)


@pytest.mark.parametrize("name", ["KANON_SECRET_KEY", "KANON_FERNET_KEY", "KANON_ALLOWED_HOSTS"])
def test_production_refuses_what_the_production_example_leaves_to_the_operator(
    monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    with pytest.raises(MissingEnvironmentVariableError, match=name):
        load_settings(monkeypatch, **{name: values_of_the_production_example()[name]})


def test_the_production_example_holds_no_database_password() -> None:
    assert values_of_the_production_example()["KANON_DB_PASSWORD"] == ""


def test_production_refuses_a_secret_key_under_50_characters(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with pytest.raises(InvalidEnvironmentVariableError, match="KANON_SECRET_KEY") as excinfo:
        load_settings(monkeypatch, KANON_SECRET_KEY="abcdefghij" * 4 + "abcdefghi")

    assert excinfo.value.name == "KANON_SECRET_KEY"


def test_production_refuses_a_secret_key_of_fewer_than_5_distinct_characters(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with pytest.raises(InvalidEnvironmentVariableError, match="KANON_SECRET_KEY"):
        load_settings(monkeypatch, KANON_SECRET_KEY="abcd" * 20)


def test_production_refuses_the_secret_key_published_in_env_example(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with pytest.raises(InvalidEnvironmentVariableError, match="KANON_SECRET_KEY"):
        load_settings(monkeypatch, KANON_SECRET_KEY=published_development_secret_key())


def test_a_published_secret_key_is_refused_however_long_it_is(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    published = "a-published-example-that-is-long-enough-to-pass-the-length-bar"
    monkeypatch.setenv("KANON_SECRET_KEY", published)

    with pytest.raises(InvalidEnvironmentVariableError, match="KANON_SECRET_KEY"):
        env_secret_key("KANON_SECRET_KEY", published=(published,))


def test_settings_refuse_exactly_the_secret_key_in_env_example(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = load_settings(monkeypatch, KANON_ENV="development")

    assert settings["PUBLISHED_SECRET_KEYS"] == (published_development_secret_key(),)


def test_development_accepts_the_secret_key_published_in_env_example(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    published = published_development_secret_key()
    settings = load_settings(monkeypatch, KANON_ENV="development", KANON_SECRET_KEY=published)

    assert settings["SECRET_KEY"] == published


@pytest.mark.parametrize(
    "key",
    ["not-a-fernet-key", "x", "A" * 44, "é" * 44],
    ids=["12 bytes", "bad padding", "33 bytes", "not ASCII"],
)
def test_production_refuses_a_fernet_key_that_is_not_one(
    monkeypatch: pytest.MonkeyPatch, key: str
) -> None:
    with pytest.raises(InvalidEnvironmentVariableError, match="KANON_FERNET_KEY") as excinfo:
        load_settings(monkeypatch, KANON_FERNET_KEY=key)

    assert excinfo.value.name == "KANON_FERNET_KEY"


def test_production_accepts_a_strong_secret_key_and_a_fernet_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = load_settings(monkeypatch)

    assert settings["SECRET_KEY"] == PRODUCTION_ENVIRONMENT["KANON_SECRET_KEY"]
    assert settings["KANON_FERNET_KEY"] == PRODUCTION_ENVIRONMENT["KANON_FERNET_KEY"]


def test_production_requires_the_fernet_key(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(MissingEnvironmentVariableError, match="KANON_FERNET_KEY"):
        load_settings(monkeypatch, KANON_FERNET_KEY=None)


def test_development_leaves_the_fernet_key_unconfigured(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = load_settings(monkeypatch, KANON_ENV="development", KANON_FERNET_KEY=None)

    assert settings["KANON_FERNET_KEY"] is None


def test_unknown_environment_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(InvalidEnvironmentVariableError, match="KANON_ENV"):
        load_settings(monkeypatch, KANON_ENV="staging")


def test_production_sets_secure_cookies_hsts_and_the_proxy_header(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = load_settings(monkeypatch)

    assert settings["DEBUG"] is False
    assert settings["SESSION_COOKIE_SECURE"] is True
    assert settings["CSRF_COOKIE_SECURE"] is True
    assert settings["SECURE_HSTS_SECONDS"] > 0
    assert settings["SECURE_PROXY_SSL_HEADER"] == ("HTTP_X_FORWARDED_PROTO", "https")


def test_residency_defaults_to_eu_only(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = load_settings(monkeypatch, KANON_AI_RESIDENCY=None)

    assert settings["KANON_AI_RESIDENCY"] == "eu_only"


def test_unknown_residency_policy_is_refused_at_startup(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(InvalidEnvironmentVariableError, match="KANON_AI_RESIDENCY"):
        load_settings(monkeypatch, KANON_AI_RESIDENCY="eu-only")


def test_allowed_hosts_are_split_on_commas(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = load_settings(monkeypatch, KANON_ALLOWED_HOSTS="a.example, b.example,")

    assert settings["ALLOWED_HOSTS"] == ["a.example", "b.example"]


def test_database_url_becomes_a_postgresql_entry(monkeypatch: pytest.MonkeyPatch) -> None:
    database = load_settings(monkeypatch)["DATABASES"]["default"]

    assert database == {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": "kanon",
        "USER": "kanon",
        "PASSWORD": "p@ss",
        "HOST": "db.example",
        "PORT": "6543",
    }


@pytest.mark.parametrize(
    "url", ["mysql://kanon@db.example/kanon", "postgresql://db.example/", "not a url"]
)
def test_database_url_that_is_not_postgresql_is_refused(
    monkeypatch: pytest.MonkeyPatch, url: str
) -> None:
    with pytest.raises(InvalidEnvironmentVariableError, match="KANON_DATABASE_URL"):
        load_settings(monkeypatch, KANON_DATABASE_URL=url)


@pytest.mark.parametrize(("raw", "expected"), [("yes", True), ("Off", False)])
def test_debug_accepts_boolean_words(
    monkeypatch: pytest.MonkeyPatch, raw: str, *, expected: bool
) -> None:
    settings = load_settings(monkeypatch, KANON_ENV="development", KANON_DEBUG=raw)

    assert settings["DEBUG"] is expected


def test_debug_that_is_not_a_boolean_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(InvalidEnvironmentVariableError, match="KANON_DEBUG"):
        load_settings(monkeypatch, KANON_DEBUG="maybe")


def test_missing_allowed_hosts_raises_an_error_naming_it(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(MissingEnvironmentVariableError, match="KANON_ALLOWED_HOSTS"):
        load_settings(monkeypatch, KANON_ALLOWED_HOSTS=None)


def test_debug_is_off_unless_set(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = load_settings(monkeypatch, KANON_ENV="development", KANON_DEBUG=None)

    assert settings["DEBUG"] is False


def test_upload_limits_default_to_25_mb_and_200_documents(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = load_settings(
        monkeypatch, KANON_UPLOAD_MAX_BYTES=None, KANON_MAX_DOCUMENTS_PER_ORGANISATION=None
    )

    assert settings["KANON_UPLOAD_MAX_BYTES"] == 25 * 1024 * 1024
    assert settings["KANON_MAX_DOCUMENTS_PER_ORGANISATION"] == 200


def test_upload_limit_is_read_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = load_settings(monkeypatch, KANON_UPLOAD_MAX_BYTES="1048576")

    assert settings["KANON_UPLOAD_MAX_BYTES"] == 1_048_576


def test_the_parsing_memory_limit_defaults_to_2_gib(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = load_settings(monkeypatch, KANON_PARSE_MEMORY_LIMIT_BYTES=None)

    assert settings["KANON_PARSE_MEMORY_LIMIT_BYTES"] == 2 * 1024**3


def test_the_parsing_memory_limit_is_read_from_the_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = load_settings(monkeypatch, KANON_PARSE_MEMORY_LIMIT_BYTES="536870912")

    assert settings["KANON_PARSE_MEMORY_LIMIT_BYTES"] == 512 * 1024**2


@pytest.mark.parametrize("raw", ["0", "-5", "25MB", "1.5"])
def test_upload_limit_that_is_not_a_positive_whole_number_is_refused(
    monkeypatch: pytest.MonkeyPatch, raw: str
) -> None:
    with pytest.raises(InvalidEnvironmentVariableError, match="KANON_UPLOAD_MAX_BYTES"):
        load_settings(monkeypatch, KANON_UPLOAD_MAX_BYTES=raw)
