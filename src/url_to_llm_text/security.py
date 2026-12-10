# SPDX-License-Identifier: MIT

import asyncio
import ipaddress
import socket
from urllib.parse import urlsplit

_BLOCKED_HOSTNAMES = {
    "localhost",
    "localhost.localdomain",
    "metadata.google.internal",
    "metadata",
}


def is_private_or_reserved_ip(ip_str: str) -> bool:
    """Return True if the IP address is private, loopback, link-local, multicast, or reserved."""
    try:
        ip = ipaddress.ip_address(ip_str)
    except ValueError:
        return True
    return (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
    )


def validate_url_ssrf(url: str, allow_private: bool = False) -> str:
    """
    Validate that a URL is HTTP(S) and (unless allow_private=True) does not resolve
    to private, loopback, link-local (169.254.169.254), or reserved IP addresses.

    Raises ValueError if blocked or invalid. Returns the stripped URL.
    """
    if not url or not isinstance(url, str):
        raise ValueError("URL must be a non-empty string")

    cleaned = url.strip()
    parsed = urlsplit(cleaned)
    scheme = (parsed.scheme or "").lower()
    if scheme not in ("http", "https"):
        raise ValueError(f"Unsupported URL scheme '{scheme}'; only http and https are allowed")

    hostname = (parsed.hostname or "").strip().lower()
    if not hostname:
        raise ValueError("URL must contain a valid hostname")

    if allow_private:
        return cleaned

    if hostname in _BLOCKED_HOSTNAMES or hostname.endswith(".local") or hostname.endswith(".internal"):
        raise ValueError(f"Blocked internal hostname: {hostname}")

    # Direct IP literal check
    try:
        ipaddress.ip_address(hostname)
        if is_private_or_reserved_ip(hostname):
            raise ValueError(f"Blocked private/reserved IP address: {hostname}")
        return cleaned
    except ValueError as e:
        if "Blocked" in str(e):
            raise

    # DNS resolution check
    try:
        addr_info = socket.getaddrinfo(hostname, parsed.port or (443 if scheme == "https" else 80))
    except socket.gaierror as e:
        raise ValueError(f"DNS resolution failed for '{hostname}': {e}") from e

    if not addr_info:
        raise ValueError(f"No DNS records found for '{hostname}'")

    for entry in addr_info:
        sockaddr = entry[4]
        if not sockaddr:
            continue
        ip_str = sockaddr[0].split("%")[0]  # strip IPv6 zone index if present
        if is_private_or_reserved_ip(ip_str):
            raise ValueError(f"Blocked SSRF target '{hostname}' resolved to private/reserved IP {ip_str}")

    return cleaned


async def validate_url_ssrf_async(url: str, allow_private: bool = False) -> str:
    """Async wrapper for validate_url_ssrf using a worker thread for DNS resolution."""
    return await asyncio.to_thread(validate_url_ssrf, url, allow_private)
