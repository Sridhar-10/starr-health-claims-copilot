"""SSRF-safe remote document download.

Defences
--------
* only ``http``/``https``; no credentials in the URL;
* the host is resolved and *every* address must be public (loopback,
  private, link-local incl. cloud metadata 169.254.169.254, CGNAT, multicast,
  reserved and unspecified ranges are refused, IPv4-mapped IPv6 unwrapped);
* the connection is pinned to the validated IP (Host header + SNI carry the
  hostname) so a DNS answer cannot change between check and connect;
* redirects are followed manually (max 3) and each hop is re-validated;
* hard response-size cap while streaming, request timeout, bounded retries
  with backoff for transient errors only.

Content type is *not* trusted here: the caller sniffs the bytes
(``document_storage.sniff_document``).
"""

import asyncio
import ipaddress
import re
import socket
from dataclasses import dataclass
from urllib.parse import urljoin, urlsplit, unquote

import httpx

from app.core.config import settings

MAX_REDIRECTS = 3
MAX_ATTEMPTS = 3
RETRY_BACKOFF_SECONDS = (0.5, 1.0)

_CGNAT = ipaddress.ip_network("100.64.0.0/10")
_THIS_NETWORK = ipaddress.ip_network("0.0.0.0/8")


class DownloadError(Exception):
    """The remote file could not be fetched safely."""


@dataclass(frozen=True)
class DownloadedFile:
    filename: str
    content: bytes


def redact_url(url: str) -> str:
    """URL without credentials/query (queries often hold signed tokens)."""
    parts = urlsplit(url)
    host = parts.hostname or "?"
    return f"{parts.scheme}://{host}{parts.path}"


def is_blocked_address(address: str) -> bool:
    ip = ipaddress.ip_address(address)

    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped

    return (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
        or (isinstance(ip, ipaddress.IPv4Address)
            and (ip in _CGNAT or ip in _THIS_NETWORK))
    )


async def _resolve(host: str, port: int) -> list[str]:
    loop = asyncio.get_running_loop()
    try:
        infos = await loop.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise DownloadError(f"Cannot resolve host {host!r}") from exc
    return sorted({info[4][0] for info in infos})


def _validate_url(url: str) -> tuple[str, str, int, str]:
    parts = urlsplit(url)

    if parts.scheme not in ("http", "https"):
        raise DownloadError("Only http and https URLs are allowed")
    if not parts.hostname:
        raise DownloadError("URL has no host")
    if parts.username or parts.password:
        raise DownloadError("Credentials in URLs are not allowed")

    port = parts.port or (443 if parts.scheme == "https" else 80)
    target = parts.path or "/"
    if parts.query:
        target += "?" + parts.query

    return parts.scheme, parts.hostname, port, target


async def _pinned_target(scheme: str, host: str, port: int, target: str):
    """Return ``(url, headers, extensions)`` pinned to a validated address."""
    try:
        literal = ipaddress.ip_address(host)
        addresses = [str(literal)]
    except ValueError:
        addresses = await _resolve(host, port)

    if not addresses:
        raise DownloadError(f"Host {host!r} did not resolve")

    if not settings.allow_private_downloads:
        for address in addresses:
            if is_blocked_address(address):
                raise DownloadError(
                    "The URL points to a private or reserved network address"
                )
        pinned = addresses[0]
        netloc = f"[{pinned}]" if ":" in pinned else pinned
        default_port = 443 if scheme == "https" else 80
        if port != default_port:
            netloc += f":{port}"
        host_header = host if port == default_port else f"{host}:{port}"
        return (
            f"{scheme}://{netloc}{target}",
            {"Host": host_header},
            {"sni_hostname": host} if scheme == "https" else {},
        )

    # Local testing only: no pinning, no address filtering.
    netloc = host if port in (80, 443) else f"{host}:{port}"
    return f"{scheme}://{netloc}{target}", {}, {}


def _filename_from(response: httpx.Response, url: str, index: int) -> str:
    disposition = response.headers.get("content-disposition", "")
    match = re.search(r'filename\*?=(?:UTF-8\'\')?"?([^";]+)"?', disposition, re.I)
    raw = unquote(match.group(1)) if match else unquote(urlsplit(url).path.rsplit("/", 1)[-1])
    name = re.sub(r"[^A-Za-z0-9._-]", "_", raw.strip())[:120].strip("._")
    return name or f"document-{index}"


async def download_file(
    url: str,
    *,
    index: int = 1,
    client: httpx.AsyncClient | None = None,
) -> DownloadedFile:
    """Fetch ``url`` safely or raise :class:`DownloadError`."""
    owns_client = client is None
    client = client or httpx.AsyncClient(
        timeout=settings.download_timeout_seconds, follow_redirects=False
    )
    limit = settings.max_download_bytes
    last_error: Exception | None = None

    try:
        for attempt in range(MAX_ATTEMPTS):
            try:
                return await _fetch_once(client, url, index, limit)
            except DownloadError as exc:
                if not getattr(exc, "retryable", False):
                    raise
                last_error = exc
            except (httpx.TransportError, httpx.TimeoutException) as exc:
                last_error = exc

            if attempt < MAX_ATTEMPTS - 1:
                await asyncio.sleep(RETRY_BACKOFF_SECONDS[min(attempt, len(RETRY_BACKOFF_SECONDS) - 1)])

        raise DownloadError(
            f"Download failed after {MAX_ATTEMPTS} attempts ({redact_url(url)})"
        ) from last_error
    finally:
        if owns_client:
            await client.aclose()


async def _fetch_once(client, url: str, index: int, limit: int) -> DownloadedFile:
    current = url

    for _hop in range(MAX_REDIRECTS + 1):
        scheme, host, port, target = _validate_url(current)
        pinned_url, headers, extensions = await _pinned_target(scheme, host, port, target)

        async with client.stream(
            "GET", pinned_url, headers=headers, extensions=extensions
        ) as response:
            if response.status_code in (301, 302, 303, 307, 308):
                location = response.headers.get("location")
                if not location:
                    raise DownloadError("Redirect without a Location header")
                current = urljoin(current, location)
                continue

            if response.status_code in (429, 500, 502, 503, 504):
                error = DownloadError(f"Remote server error {response.status_code}")
                error.retryable = True
                raise error

            if response.status_code != 200:
                raise DownloadError(
                    f"Remote server answered {response.status_code} ({redact_url(url)})"
                )

            declared = response.headers.get("content-length")
            if declared and declared.isdigit() and int(declared) > limit:
                raise DownloadError("Remote file exceeds the size limit")

            content = bytearray()
            async for chunk in response.aiter_bytes():
                content.extend(chunk)
                if len(content) > limit:
                    raise DownloadError("Remote file exceeds the size limit")

            if not content:
                raise DownloadError("Remote file is empty")

            return DownloadedFile(
                filename=_filename_from(response, current, index),
                content=bytes(content),
            )

    raise DownloadError("Too many redirects")
