"""The base URL check: schemes, credentials, and the addresses a host resolves to.

IP literals resolve without a network; a test with a hostname replaces the resolver.
"""

import ipaddress
import socket

import pytest

from kanon.ai.errors import BaseUrlRefusedError
from kanon.ai.residency import Region
from kanon.ai.urlcheck import validate_base_url

PUBLIC_ADDRESS = "93.184.215.14"


def resolve_to(monkeypatch: pytest.MonkeyPatch, *addresses: str) -> list[str]:
    """Make every hostname resolve to these addresses; return the hostnames asked for."""
    asked: list[str] = []

    def fake_getaddrinfo(host: str, port: int, **_kwargs: object) -> list[tuple[object, ...]]:
        asked.append(host)
        return [
            (socket.AF_INET6 if ":" in a else socket.AF_INET, socket.SOCK_STREAM, 6, "", (a, port))
            for a in addresses
        ]

    monkeypatch.setattr(socket, "getaddrinfo", fake_getaddrinfo)
    return asked


@pytest.mark.parametrize("region", list(Region))
@pytest.mark.parametrize(
    "url",
    [
        "http://169.254.169.254/latest",
        "https://169.254.169.254/latest",
        "https://[fd00:ec2::254]/",
        "https://100.100.100.200/",
        "https://[::ffff:169.254.169.254]/",
        "https://[64:ff9b::a9fe:a9fe]/",  # 169.254.169.254 through NAT64
        "https://[::a9fe:a9fe]/",  # 169.254.169.254, IPv4-compatible
        "https://[64:ff9b:1::a9fe:a9fe]/",  # a local-use NAT64 prefix
        "https://169.254.10.1/",
        "https://224.0.0.1/",
        "https://0.0.0.0/",
    ],
)
def test_metadata_link_local_multicast_and_unspecified_addresses_are_always_refused(
    url: str, region: Region
) -> None:
    with pytest.raises(BaseUrlRefusedError):
        validate_base_url(url, region)


def test_a_public_address_reached_through_nat64_is_allowed_for_an_eu_provider() -> None:
    nat64_of_public_address = "64:ff9b::5db8:d70e"  # 93.184.215.14

    addresses = validate_base_url(f"https://[{nat64_of_public_address}]/v1", Region.EU)

    assert {str(address) for address in addresses} == {nat64_of_public_address}


def test_a_hostname_is_judged_by_the_address_it_resolves_to(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked = resolve_to(monkeypatch, PUBLIC_ADDRESS, "169.254.169.254")

    with pytest.raises(BaseUrlRefusedError, match=r"169\.254\.169\.254"):
        validate_base_url("https://models.example.org/v1", Region.EU)

    assert asked == ["models.example.org"]


@pytest.mark.parametrize("region", [Region.EU, Region.NON_EU, Region.UNKNOWN])
@pytest.mark.parametrize(
    "url",
    ["https://10.0.0.5/v1", "https://127.0.0.1:8080/", "https://[::1]/", "https://100.64.0.1/"],
)
def test_a_private_or_loopback_address_is_refused_unless_the_provider_is_local(
    url: str, region: Region
) -> None:
    with pytest.raises(BaseUrlRefusedError, match="not publicly routable"):
        validate_base_url(url, region)


@pytest.mark.parametrize("region", [Region.EU, Region.NON_EU, Region.UNKNOWN])
def test_http_is_refused_unless_the_provider_is_local(region: Region) -> None:
    with pytest.raises(BaseUrlRefusedError, match="https"):
        validate_base_url(f"http://{PUBLIC_ADDRESS}/v1", region)


@pytest.mark.parametrize("address", ["10.0.0.5", "127.0.0.1"])
def test_a_local_provider_may_use_http_and_a_private_address(address: str) -> None:
    addresses = validate_base_url(f"http://{address}:8080/v1", Region.LOCAL)

    assert addresses == {ipaddress.ip_address(address)}


def test_a_public_https_url_returns_every_address_its_host_resolves_to(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    resolve_to(monkeypatch, PUBLIC_ADDRESS, "2a00:1450:4001:80b::200e")

    addresses = validate_base_url("https://models.example.org/v1", "eu")

    assert addresses == {
        ipaddress.ip_address(PUBLIC_ADDRESS),
        ipaddress.ip_address("2a00:1450:4001:80b::200e"),
    }


@pytest.mark.parametrize(
    "url",
    [f"https://user:secret@{PUBLIC_ADDRESS}/v1", f"https://token@{PUBLIC_ADDRESS}/v1"],
)
def test_credentials_in_the_url_are_refused(url: str) -> None:
    with pytest.raises(BaseUrlRefusedError, match="user name or password"):
        validate_base_url(url, Region.LOCAL)


@pytest.mark.parametrize(
    "url", [f"https://{PUBLIC_ADDRESS}/v1?key=x", f"https://{PUBLIC_ADDRESS}/v1#x"]
)
def test_a_query_or_fragment_in_the_url_is_refused_and_the_key_field_named(url: str) -> None:
    with pytest.raises(BaseUrlRefusedError, match="API key in its own field"):
        validate_base_url(url, Region.EU)


@pytest.mark.parametrize(
    ("url", "reason"),
    [
        ("ftp://models.example.org/", "https"),
        ("models.example.org/v1", "https"),
        ("https:///v1", "no host"),
        (f"https://{PUBLIC_ADDRESS}:99999/", "port"),
    ],
)
def test_a_malformed_url_is_refused_with_its_reason(url: str, reason: str) -> None:
    with pytest.raises(BaseUrlRefusedError, match=reason):
        validate_base_url(url, Region.EU)


def test_a_host_that_does_not_resolve_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    def no_answer(*_args: object, **_kwargs: object) -> list[tuple[object, ...]]:
        raise socket.gaierror(socket.EAI_NONAME, "Name or service not known")

    monkeypatch.setattr(socket, "getaddrinfo", no_answer)

    with pytest.raises(BaseUrlRefusedError, match="does not resolve"):
        validate_base_url("https://nowhere.example.org/", Region.EU)
