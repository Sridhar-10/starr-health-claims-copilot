"""SSRF-safe downloader (no real network: DNS and HTTP are faked)."""

import asyncio

import httpx
import pytest

from app.core.config import settings
from app.services import download_service as dl
from app.services.download_service import DownloadError, download_file, is_blocked_address, redact_url

PUBLIC_IP = "93.184.216.34"


@pytest.fixture(autouse=True)
def fast_and_isolated(monkeypatch):
    monkeypatch.setattr(dl, "RETRY_BACKOFF_SECONDS", (0, 0))
    monkeypatch.setattr(settings, "allow_private_downloads", False)
    monkeypatch.setattr(settings, "max_download_bytes", 1000)

    async def resolve(host, port):
        return {"files.example": [PUBLIC_IP],
                "internal.example": ["10.0.0.5"],
                "mixed.example": [PUBLIC_IP, "127.0.0.1"],
                "rebind.example": ["169.254.169.254"]}[host]

    monkeypatch.setattr(dl, "_resolve", resolve)


def fetch(url, handler, **kwargs):
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler), follow_redirects=False)
    return asyncio.run(download_file(url, client=client, **kwargs))


def ok(request):
    return httpx.Response(200, content=b"%PDF-1.4 data")


@pytest.mark.parametrize("address,blocked", [
    ("127.0.0.1", True), ("10.1.2.3", True), ("172.16.0.1", True), ("192.168.1.1", True),
    ("169.254.169.254", True), ("100.64.0.1", True), ("0.0.0.0", True), ("224.0.0.1", True),
    ("::1", True), ("fe80::1", True), ("fc00::1", True), ("::ffff:127.0.0.1", True),
    ("::ffff:10.0.0.1", True),
    ("93.184.216.34", False), ("8.8.8.8", False), ("2606:4700::1111", False),
])
def test_address_classification(address, blocked):
    assert is_blocked_address(address) is blocked


@pytest.mark.parametrize("url", [
    "file:///etc/passwd", "ftp://files.example/a.pdf", "gopher://files.example/",
    "http:///nohost", "https://user:pw@files.example/a.pdf", "javascript:alert(1)",
])
def test_bad_schemes_and_credentials_are_refused(url):
    with pytest.raises(DownloadError):
        fetch(url, ok)


@pytest.mark.parametrize("url", [
    "http://127.0.0.1/a.pdf", "http://169.254.169.254/latest/meta-data",
    "http://[::1]/a.pdf", "http://internal.example/a.pdf",
    "http://rebind.example/a.pdf", "http://mixed.example/a.pdf",
])
def test_private_destinations_are_refused_without_connecting(url):
    def handler(request):
        raise AssertionError("must not connect")
    with pytest.raises(DownloadError, match="private or reserved"):
        fetch(url, handler)


def test_connection_is_pinned_to_the_validated_address():
    seen = {}

    def handler(request):
        seen["host"], seen["header"] = request.url.host, request.headers["host"]
        return httpx.Response(200, content=b"%PDF-1.4 x")

    result = fetch("http://files.example/reports/claim.pdf?sig=abc", handler)
    assert seen == {"host": PUBLIC_IP, "header": "files.example"}
    assert result.filename == "claim.pdf" and result.content.startswith(b"%PDF")


def test_redirect_to_a_private_address_is_refused():
    def handler(request):
        return httpx.Response(302, headers={"location": "http://internal.example/secret"})
    with pytest.raises(DownloadError, match="private or reserved"):
        fetch("http://files.example/a.pdf", handler)


def test_a_safe_redirect_is_followed():
    def handler(request):
        if request.url.path == "/a.pdf":
            return httpx.Response(302, headers={"location": "/b.pdf"})
        return httpx.Response(200, content=b"%PDF-1.4 y")
    assert fetch("http://files.example/a.pdf", handler).filename == "b.pdf"


def test_redirect_loops_are_bounded():
    def handler(request):
        return httpx.Response(302, headers={"location": "/again"})
    with pytest.raises(DownloadError, match="redirects"):
        fetch("http://files.example/a.pdf", handler)


def test_declared_oversize_is_refused():
    def handler(request):
        return httpx.Response(200, headers={"content-length": "5000"}, content=b"x" * 10)
    with pytest.raises(DownloadError, match="size limit"):
        fetch("http://files.example/a.pdf", handler)


def test_oversize_is_refused_while_streaming_when_no_length_is_declared():
    """A chunked body has no Content-Length: only the running byte count can stop it."""
    chunks_read = []

    async def body():
        for _ in range(100):
            chunks_read.append(1)
            yield b"x" * 100          # 10,000 bytes in total against a 1,000 limit

    def handler(request):
        response = httpx.Response(200, content=body())
        assert "content-length" not in response.headers
        return response

    with pytest.raises(DownloadError, match="size limit"):
        fetch("http://files.example/a.pdf", handler)
    assert len(chunks_read) < 100       # stopped early, did not read it all


def test_empty_body_is_refused():
    with pytest.raises(DownloadError, match="empty"):
        fetch("http://files.example/a.pdf", lambda r: httpx.Response(200, content=b""))


def test_not_found_is_not_retried():
    calls = []

    def handler(request):
        calls.append(1)
        return httpx.Response(404)

    with pytest.raises(DownloadError, match="404"):
        fetch("http://files.example/a.pdf", handler)
    assert len(calls) == 1


def test_transient_errors_are_retried_a_bounded_number_of_times():
    calls = []

    def handler(request):
        calls.append(1)
        return httpx.Response(503)

    with pytest.raises(DownloadError, match="after 3 attempts"):
        fetch("http://files.example/a.pdf", handler)
    assert len(calls) == 3


def test_a_transient_error_followed_by_success_recovers():
    calls = []

    def handler(request):
        calls.append(1)
        if len(calls) < 3:
            raise httpx.ConnectError("reset")
        return httpx.Response(200, content=b"%PDF-1.4 z")

    assert fetch("http://files.example/a.pdf", handler).content == b"%PDF-1.4 z"


def test_filename_is_sanitised_and_never_a_path():
    def handler(request):
        return httpx.Response(
            200, content=b"%PDF-1.4",
            headers={"content-disposition": 'attachment; filename="../../etc/pass wd.pdf"'},
        )
    name = fetch("http://files.example/a.pdf", handler).filename
    assert "/" not in name and ".." not in name and name.endswith("pdf")


def test_errors_do_not_leak_query_strings_or_credentials():
    assert redact_url("https://user:secret@files.example/a.pdf?sig=TOKEN") == "https://files.example/a.pdf"

    with pytest.raises(DownloadError) as caught:
        fetch("http://files.example/a.pdf?sig=TOKEN123", lambda r: httpx.Response(404))
    assert "TOKEN123" not in str(caught.value)
