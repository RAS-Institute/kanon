"""`validate_base_url`: whether Kanon may connect to a provider's base URL.

Called when a provider is saved and again before each call to it (docs/ARCHITECTURE.md section 6),
because what a hostname resolves to can change between the two. The check resolves the hostname and
judges the addresses, not the name: a public-looking name can resolve to the cloud metadata service
or to the operator's private network. It returns the addresses it judged so that the HTTP client can
connect to exactly those and not resolve the name a second time, which would let an answer that
changed in between (DNS rebinding) slip past the check.
"""

import ipaddress
import socket
from typing import Final
from urllib.parse import SplitResult, urlsplit

from django.utils.translation import gettext as _

from kanon.ai.errors import BaseUrlRefusedError
from kanon.ai.residency import Region

type IpAddress = ipaddress.IPv4Address | ipaddress.IPv6Address

_DEFAULT_PORTS: Final = {"https": 443, "http": 80}

# Instance metadata services hand out cloud credentials to whoever asks from inside the cloud
# network. The 169.254.0.0/16 ones are refused as link-local already and are listed to keep the
# list whole; the others are not link-local, and without this list would pass for a `local`
# provider, which may use addresses that are not publicly routable.
_CLOUD_METADATA_ADDRESSES: Final = frozenset(
    {
        ipaddress.ip_address("169.254.169.254"),  # AWS, Azure, Google Cloud, OpenStack, Oracle
        ipaddress.ip_address("169.254.170.2"),  # AWS ECS task metadata
        ipaddress.ip_address("fd00:ec2::254"),  # AWS over IPv6
        ipaddress.ip_address("100.100.100.200"),  # Alibaba Cloud
        ipaddress.ip_address("192.0.0.192"),  # Oracle Cloud, legacy
    }
)


# IPv6 forms that carry an IPv4 address in their last 32 bits, which is the address actually
# reached; Python judges the IPv6 form itself as globally routable. `::ffff:0:0/96` (mapped) is
# unwrapped by `ipv4_mapped`. `::` and `::1` lie inside `::/96` but are the IPv6 unspecified and
# loopback addresses, judged as such.
_NAT64_WELL_KNOWN: Final = ipaddress.ip_network("64:ff9b::/96")
_IPV4_COMPATIBLE: Final = ipaddress.ip_network("::/96")
_IPV6_UNSPECIFIED_AND_LOOPBACK: Final = frozenset(
    {ipaddress.ip_address("::"), ipaddress.ip_address("::1")}
)
# RFC 8215 lets a network place the IPv4 address anywhere from bit 48 to bit 96 of this prefix,
# so the address it reaches cannot be read from the IPv6 one: refused outright.
_NAT64_LOCAL_USE: Final = ipaddress.ip_network("64:ff9b:1::/48")


def validate_base_url(url: str, region: Region | str) -> frozenset[IpAddress]:
    """Return the addresses the URL's host resolves to, or raise `BaseUrlRefusedError`.

    Refused always: a scheme other than `https` (or `http` for a `local` provider), a user
    name, password, query string or fragment in the URL, and any address that is link-local,
    multicast, unspecified or a cloud metadata service. Refused unless the provider is
    `local`: any address that is not publicly routable (private, loopback, shared or reserved).
    """
    declared = Region(region)
    addresses = _resolve(_parse(url, declared))
    for address in addresses:
        _judge(address, declared)
    return addresses


def _parse(url: str, region: Region) -> SplitResult:
    parts = urlsplit(url.strip())
    allowed_schemes = {"https", "http"} if region == Region.LOCAL else {"https"}
    if parts.scheme not in allowed_schemes:
        raise BaseUrlRefusedError(
            _("only https is allowed, and http only for a provider declared local.")
        )
    if parts.username is not None or parts.password is not None:
        raise BaseUrlRefusedError(
            _("it holds a user name or password; enter the API key in its own field.")
        )
    # Paths are appended to the base URL, so a query or fragment there has no use; it is
    # where some APIs take a key, which would then be stored, listed and audited in clear.
    if "?" in url or "#" in url:
        raise BaseUrlRefusedError(
            _(
                "it holds a query string or a fragment, which a base URL does not need; enter "
                "an API key in its own field."
            )
        )
    if not parts.hostname:
        raise BaseUrlRefusedError(_("it has no host."))
    return parts


def _resolve(parts: SplitResult) -> frozenset[IpAddress]:
    hostname = parts.hostname or ""
    try:
        port = parts.port or _DEFAULT_PORTS[parts.scheme]
    except ValueError as error:
        raise BaseUrlRefusedError(_("its port is not a number from 0 to 65535.")) from error
    try:
        answers = socket.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)
    except (socket.gaierror, UnicodeError) as error:
        raise BaseUrlRefusedError(
            _("its host %(host)s does not resolve.") % {"host": hostname}
        ) from error
    # sockaddr[0] is the address as text; an IPv6 one may carry a zone ("fe80::1%eth0").
    return frozenset(
        ipaddress.ip_address(str(sockaddr[0]).partition("%")[0])
        for _family, _type, _proto, _name, sockaddr in answers
    )


def _judge(resolved: IpAddress, region: Region) -> None:
    address = _reached(resolved)
    if (
        address in _CLOUD_METADATA_ADDRESSES
        or address.is_link_local
        or address.is_multicast
        or address.is_unspecified
    ):
        raise BaseUrlRefusedError(
            _("it resolves to %(address)s, a link-local, multicast or cloud metadata address.")
            % {"address": address}
        )
    if region != Region.LOCAL and not address.is_global:
        raise BaseUrlRefusedError(
            _(
                "it resolves to %(address)s, which is not publicly routable; only a provider "
                "declared local may use a private or loopback address."
            )
            % {"address": address}
        )


def _reached(address: IpAddress) -> IpAddress:
    """The address a connection to `address` reaches: the IPv4 address an IPv6 form carries,
    or the address itself."""
    if not isinstance(address, ipaddress.IPv6Address):
        return address
    if address in _NAT64_LOCAL_USE:
        raise BaseUrlRefusedError(
            _(
                "it resolves to %(address)s, a local-use NAT64 address, whose IPv4 address "
                "cannot be judged."
            )
            % {"address": address}
        )
    if address.ipv4_mapped is not None:
        return address.ipv4_mapped
    if address in _NAT64_WELL_KNOWN or (
        address in _IPV4_COMPATIBLE and address not in _IPV6_UNSPECIFIED_AND_LOOPBACK
    ):
        return ipaddress.IPv4Address(int(address) & 0xFFFF_FFFF)
    return address
