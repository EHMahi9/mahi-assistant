from __future__ import annotations

import ipaddress
import socket
from collections.abc import Collection
from urllib.parse import urljoin, urlparse

import httpx

DEFAULT_MAX_REDIRECTS = 3
MAX_HTML_BYTES = 2 * 1024 * 1024
DEFAULT_CONNECT_TIMEOUT = 5.0
DEFAULT_READ_TIMEOUT = 15.0

_DISALLOWED_HOSTNAMES: frozenset[str] = frozenset(
    {
        "localhost",
        "ip6-localhost",
        "ip6-loopback",
        "metadata.google.internal",
    }
)
_DISALLOWED_HOST_SUFFIXES: tuple[str, ...] = (
    ".localhost",
    ".local",
    ".internal",
    ".arpa",
)
_REDIRECT_STATUS_CODES: frozenset[int] = frozenset({301, 302, 303, 307, 308})


def _is_disallowed_ip(ip_obj: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """Return True if an IP address is private, loopback, link-local, or otherwise non-public."""
    if isinstance(ip_obj, ipaddress.IPv6Address) and ip_obj.ipv4_mapped is not None:
        if _is_disallowed_ip(ip_obj.ipv4_mapped):
            return True
    return (
        ip_obj.is_private
        or ip_obj.is_loopback
        or ip_obj.is_link_local
        or ip_obj.is_multicast
        or ip_obj.is_reserved
        or ip_obj.is_unspecified
        or not ip_obj.is_global
    )


def host_matches_allowlist(
    hostname: str,
    allowed_hosts: Collection[str],
    *,
    allow_subdomains: bool = True,
) -> bool:
    """Return True if hostname matches any allowed host or (optionally) its subdomains."""
    normalized = hostname.strip().lower().rstrip(".")
    for raw_allowed in allowed_hosts:
        allowed = raw_allowed.strip().lower().rstrip(".")
        if not allowed:
            continue
        candidates = {allowed}
        if allowed.startswith("www.") and len(allowed) > 4:
            candidates.add(allowed[4:])
        for candidate in candidates:
            if normalized == candidate:
                return True
            if allow_subdomains and normalized.endswith(f".{candidate}"):
                return True
    return False


def validate_resolved_host_ips(hostname: str, port: int) -> None:
    """Resolve hostname via DNS and reject if any resolved address is non-public."""
    try:
        addr_infos = socket.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise ValueError(f"Failed to resolve host '{hostname}': {exc}") from exc

    if not addr_infos:
        raise ValueError(f"Host '{hostname}' did not resolve to any IP addresses.")

    for info in addr_infos:
        raw_ip = str(info[4][0]).split("%", 1)[0]
        ip_obj = ipaddress.ip_address(raw_ip)
        if _is_disallowed_ip(ip_obj):
            raise ValueError(
                f"Resolved IP '{raw_ip}' for host '{hostname}' is not a public address."
            )


def validate_external_url(
    url: str,
    *,
    allowed_hosts: Collection[str] | None = None,
    allow_subdomains: bool = True,
    resolve_dns: bool = False,
) -> str:
    """Validate that an external URL uses http/https, has a public host, and fits constraints."""
    cleaned = url.strip()
    if not cleaned:
        raise ValueError("URL cannot be empty.")
    if len(cleaned) > 2048:
        raise ValueError("URL exceeds maximum allowed length of 2048 characters.")
    if any(ch.isspace() or ord(ch) < 32 for ch in cleaned):
        raise ValueError("URL contains invalid whitespace or control characters.")

    parsed = urlparse(cleaned)
    scheme = parsed.scheme.lower()
    if scheme not in {"http", "https"}:
        raise ValueError(
            f"Unsupported URL scheme '{parsed.scheme or 'none'}'. "
            "Only http:// and https:// URLs are allowed."
        )

    if parsed.username is not None or parsed.password is not None:
        raise ValueError("URLs with embedded credentials are not allowed.")

    if not parsed.netloc or not parsed.hostname:
        raise ValueError(f"Invalid URL host in '{cleaned}'.")

    hostname = parsed.hostname.strip().lower().rstrip(".")
    if not hostname:
        raise ValueError(f"Invalid URL host in '{cleaned}'.")

    if hostname in _DISALLOWED_HOSTNAMES or hostname.endswith(_DISALLOWED_HOST_SUFFIXES):
        raise ValueError(f"Disallowed internal or local hostname '{hostname}'.")

    try:
        literal_ip = ipaddress.ip_address(hostname.split("%", 1)[0])
    except ValueError:
        literal_ip = None

    if literal_ip is not None and _is_disallowed_ip(literal_ip):
        raise ValueError(f"Disallowed non-public IP address '{hostname}'.")

    if allowed_hosts is not None and not host_matches_allowlist(
        hostname, allowed_hosts, allow_subdomains=allow_subdomains
    ):
        raise ValueError(f"Host '{hostname}' is not in the allowed host list.")

    if resolve_dns and literal_ip is None:
        port = parsed.port or (443 if scheme == "https" else 80)
        validate_resolved_host_ips(hostname, port)

    return cleaned


async def safe_fetch_bytes(
    url: str,
    *,
    max_bytes: int,
    max_redirects: int = DEFAULT_MAX_REDIRECTS,
    timeout_seconds: float = 20.0,
    allowed_initial_hosts: Collection[str] | None = None,
    resolve_dns: bool = True,
    params: dict[str, str] | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
) -> tuple[bytes, str, str]:
    """Fetch bytes safely with per-hop URL/IP validation, redirect caps, and streaming size caps."""
    if max_bytes <= 0:
        raise ValueError("max_bytes must be positive.")
    if max_redirects < 0:
        raise ValueError("max_redirects cannot be negative.")

    current_url = validate_external_url(
        url,
        allowed_hosts=allowed_initial_hosts,
        resolve_dns=resolve_dns,
    )

    timeout = httpx.Timeout(
        timeout_seconds,
        connect=min(DEFAULT_CONNECT_TIMEOUT, timeout_seconds),
        read=min(DEFAULT_READ_TIMEOUT, timeout_seconds),
    )

    async with httpx.AsyncClient(
        timeout=timeout,
        follow_redirects=False,
        transport=transport,
    ) as client:
        for hop in range(max_redirects + 1):
            hop_url = validate_external_url(
                current_url,
                allowed_hosts=allowed_initial_hosts if hop == 0 else None,
                resolve_dns=resolve_dns,
            )
            hop_params = params if hop == 0 else None

            async with client.stream("GET", hop_url, params=hop_params) as response:
                if response.status_code in _REDIRECT_STATUS_CODES:
                    location = response.headers.get("location")
                    if not location or not location.strip():
                        raise ValueError("Redirect response missing Location header.")
                    if hop >= max_redirects:
                        raise ValueError(
                            f"Exceeded maximum allowed redirects ({max_redirects})."
                        )
                    current_url = urljoin(hop_url, location.strip())
                    continue

                response.raise_for_status()

                content_length_raw = response.headers.get("content-length")
                if content_length_raw is not None:
                    try:
                        declared_size = int(content_length_raw.strip())
                    except ValueError as exc:
                        raise ValueError("Invalid Content-Length header.") from exc
                    if declared_size > max_bytes:
                        raise ValueError(
                            f"Response Content-Length ({declared_size} bytes) exceeds "
                            f"maximum allowed {max_bytes} bytes."
                        )

                buffer = bytearray()
                async for chunk in response.aiter_bytes(chunk_size=65536):
                    buffer.extend(chunk)
                    if len(buffer) > max_bytes:
                        raise ValueError(
                            f"Response body exceeded maximum allowed {max_bytes} bytes."
                        )

                content_type = response.headers.get("content-type", "")
                return bytes(buffer), content_type, hop_url

    raise ValueError(f"Exceeded maximum allowed redirects ({max_redirects}).")
