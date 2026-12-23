"""Errors raised by model provider configuration, the residency policy and the URL check."""

from typing import ClassVar

from django.utils.translation import gettext as _


class AiError(Exception):
    """Base class: a model provider or model profile operation was refused."""


class ResidencyViolationError(AiError):
    """The residency policy forbids this provider: under `eu_only`, its declared region is
    neither `local` nor `eu` (docs/ARCHITECTURE.md constraint 4)."""

    def __init__(self, provider_name: str, region: str, policy: str) -> None:
        super().__init__(
            _(
                "The residency policy %(policy)s refuses provider %(provider)s, whose declared "
                "region is %(region)s."
            )
            % {"policy": policy, "provider": provider_name, "region": region}
        )
        self.provider_name = provider_name


class BaseUrlRefusedError(AiError):
    """A provider's base URL is not one Kanon will connect to; the message says why."""

    def __init__(self, reason: str) -> None:
        super().__init__(_("The base URL is refused: %(reason)s") % {"reason": reason})


class ApiKeyEncryptionUnavailableError(AiError):
    """KANON_FERNET_KEY is not set, or is not a valid Fernet key, so an API key can be neither
    stored nor read."""

    def __init__(self) -> None:
        super().__init__(
            _(
                "Provider API keys cannot be stored or read: KANON_FERNET_KEY is not set to a "
                "valid Fernet key."
            )
        )


class ApiKeyUnreadableError(AiError):
    """The stored API key does not decrypt with the configured KANON_FERNET_KEY, which happens
    when the key was changed after the API key was stored."""

    def __init__(self, provider_name: str) -> None:
        super().__init__(
            _(
                "The API key of provider %(provider)s cannot be decrypted with the configured "
                "KANON_FERNET_KEY. Enter the API key again."
            )
            % {"provider": provider_name}
        )


class StaffRequiredError(AiError):
    """Only staff configure model providers and profiles."""

    def __init__(self) -> None:
        super().__init__(_("Only staff can configure model providers and model profiles."))


class ProviderNameInUseError(AiError):
    """Another provider already has the name."""

    def __init__(self, name: str) -> None:
        super().__init__(_("A provider named %(name)s already exists.") % {"name": name})


class RegionDeclarationRequiredError(AiError):
    """A provider's base URL changes only together with a declaration of the new endpoint's
    region: the stored one was made for the old endpoint."""

    def __init__(self, provider_name: str) -> None:
        super().__init__(
            _(
                "The base URL of provider %(provider)s changes, so its region must be declared "
                "again: choose the region of the new endpoint and tick the declaration."
            )
            % {"provider": provider_name}
        )


class DeclaredEndpointChangedError(AiError):
    """The provider's base URL changed after the actor was shown the one they declare."""

    def __init__(self, provider_name: str) -> None:
        super().__init__(
            _(
                "The base URL of provider %(provider)s changed since this page was opened. Open "
                "the page again and declare the region of the present endpoint."
            )
            % {"provider": provider_name}
        )


class ProviderDisabledError(AiError):
    """A profile whose provider is disabled cannot be activated."""

    def __init__(self, provider_name: str) -> None:
        super().__init__(
            _("Provider %(provider)s is disabled; enable it before activating its profiles.")
            % {"provider": provider_name}
        )


class ProfileNotActiveError(AiError):
    """A gateway call names the profile its caller expects, and that profile, with the settings
    the caller holds, is no longer the active one of its role. The call is refused so that what
    the caller stores is never the work of another model."""

    def __init__(self, role: str, model_name: str) -> None:
        super().__init__(
            _(
                "The %(role)s profile %(model)s that this work was started with is no longer the "
                "active one, or its settings changed; the work stops so that it does not mix "
                "models."
            )
            % {"role": role, "model": model_name}
        )


class ProfileEndpointChangedError(AiError):
    """A profile whose provider's base URL or wire format changed after it was created cannot
    be activated again: the endpoint it named is gone."""

    def __init__(self, model_name: str, provider_name: str) -> None:
        super().__init__(
            _(
                "Profile %(model)s cannot be activated: the base URL or wire format of provider "
                "%(provider)s changed after it was created. Add a new profile for the new "
                "endpoint."
            )
            % {"model": model_name, "provider": provider_name}
        )


class AdapterKindUnsupportedError(AiError):
    """The provider's adapter kind has no adapter for the role: the registry fails closed."""

    def __init__(self, adapter_kind: str, role: str) -> None:
        super().__init__(
            _("Adapter kind %(kind)s cannot serve the %(role)s role.")
            % {"kind": adapter_kind, "role": role}
        )


class ProviderCallError(AiError):
    """An adapter's call to a provider gave no usable answer. Raised by the adapters, which do
    not know the provider's name; the gateway retries it or turns it into
    `ProviderUnavailableError`. `reason` never holds the text sent or received."""

    retryable: ClassVar[bool] = False

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class ProviderTransientError(ProviderCallError):
    """A failure that may pass: a timeout, a lost connection, HTTP 429 or a 5xx status."""

    retryable: ClassVar[bool] = True


class ProviderResponseError(ProviderCallError):
    """An answer that retrying will not mend: a refused request (another 4xx status or a
    redirect, which is not followed), a body that is not the expected JSON, or the wrong number
    or length of results."""


class ProviderUnavailableError(AiError):
    """The gateway gave up on a call to the provider; the work that needed it is marked failed
    with this message (docs/ARCHITECTURE.md section 8)."""

    def __init__(self, provider_name: str, reason: str) -> None:
        super().__init__(
            _("Provider %(provider)s gave no usable answer: %(reason)s")
            % {"provider": provider_name, "reason": reason}
        )
        self.provider_name = provider_name
        self.reason = reason


class ConnectionTestRequiredError(AiError):
    """An embed profile is activated only while its latest connection test passed, which
    measured its dimensions: every vector Kanon stores for it must have that length."""

    def __init__(self, model_name: str) -> None:
        super().__init__(
            _(
                "Run a connection test of %(model)s first: an embed profile is activated only "
                "while its latest test, against its provider's present endpoint, passed."
            )
            % {"model": model_name}
        )


class NoActiveEmbedModelError(AiError):
    """The connection to the active embedding model was to be tested, and there is none."""

    def __init__(self) -> None:
        super().__init__(_("No embedding model is active."))


class ActiveModelTestFailedError(AiError):
    """The active model did not answer its connection test as it should."""

    def __init__(self, model_name: str, reason: str) -> None:
        super().__init__(
            _("The connection test of %(model)s did not succeed: %(reason)s")
            % {"model": model_name, "reason": reason}
        )
