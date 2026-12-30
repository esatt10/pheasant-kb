from __future__ import annotations

import ipaddress
import socket
from urllib.parse import urlparse


class UrlPolicyError(ValueError): ...


def _addresses(host: str) -> list[ipaddress.IPv4Address | ipaddress.IPv6Address]:
    try:
        return [ipaddress.ip_address(host)]
    except ValueError:
        pass
    try:
        infos = socket.getaddrinfo(host, None)
    except (socket.gaierror, UnicodeError, OSError):
        return []
    found: list[ipaddress.IPv4Address | ipaddress.IPv6Address] = []
    for info in infos:
        try:
            found.append(ipaddress.ip_address(info[4][0].split("%", 1)[0]))
        except ValueError:
            continue
    return found


def _is_public(address: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        address = address.ipv4_mapped
    return address.is_global and not address.is_multicast


def metadata_address(host: str) -> bool:
    return any(
        (getattr(address, "ipv4_mapped", None) or address).is_link_local
        for address in _addresses(host)
    )


def private_host(host: str) -> bool:
    return any(not _is_public(address) for address in _addresses(host))


def require_public_urls(urls: list[str]) -> list[str]:
    for url in urls:
        host = urlparse(url).hostname
        if not host:
            raise UrlPolicyError(f"URL has no host: {url!r}")
        private = [str(a) for a in _addresses(host) if not _is_public(a)]
        if private:
            raise UrlPolicyError(
                f"refusing to register {url!r}: {host} is a non-public address "
                f"({', '.join(sorted(set(private)))}). An agent may only add public web "
                "pages. To let agents index intranet pages, set "
                "security.allow_agent_private_urls: true; or add the source from the "
                "config file or the UI."
            )
    return urls
