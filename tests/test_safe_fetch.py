"""Guards for the one door every outside URL goes through.

These tests exist because the scraper used to fetch any URL it was handed
with `follow_redirects=True` and `verify=False`, and the fetched text came
back to the caller through an AI prompt — so an internal address was both
reachable and readable.
"""
import asyncio
import ipaddress
import socket
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import httpx
import pytest

from api.core.safe_fetch import (
    MAX_REDIRECTS,
    Fetched,
    UnsafeUrl,
    is_reachable,
    resolve_vetted,
    safe_get,
    vet_url,
)


# ── the address rule ────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "addr",
    [
        "8.8.8.8",
        "1.1.1.1",
        "104.20.23.154",
        "2606:4700:10::ac42:93f3",
        "::ffff:8.8.8.8",  # IPv4-mapped public address is still public
        # Inside 2000::/3, which the v6 rule now requires. Without a row like
        # this one the requirement could pass by refusing every v6 address.
        "2606:4700::1111",
        "2a00:1450:4001:80f::200e",
    ],
)
def test_public_addresses_are_reachable(addr):
    assert is_reachable(ipaddress.ip_address(addr)) is True


@pytest.mark.parametrize(
    "addr",
    [
        "169.254.169.254",  # cloud metadata, the classic target
        "127.0.0.1",
        "10.0.0.1",
        "172.16.0.1",
        "192.168.1.1",
        "0.0.0.0",
        "255.255.255.255",
        "::1",
        "fd00::1",
        "fe80::1",
        "::ffff:127.0.0.1",  # loopback wearing an IPv6 coat
        "2002:7f00:0001::",  # 6to4 wrapping 127.0.0.1
        "198.18.0.1",  # benchmarking
        "192.0.2.1",  # documentation
        "240.0.0.1",  # reserved
    ],
)
def test_non_public_addresses_are_refused(addr):
    assert is_reachable(ipaddress.ip_address(addr)) is False


@pytest.mark.parametrize("addr", ["100.64.0.1", "100.127.255.254"])
def test_cgnat_is_refused_even_though_is_private_says_no(addr):
    """Why the rule is allow-only, not a deny-list.

    `ipaddress` reports 100.64.0.0/10 as neither private nor global, so a
    deny-list built on `is_private` lets it through. Allowing only
    `is_global` closes it, and every other range nobody thought to list.
    """
    ip = ipaddress.ip_address(addr)
    assert ip.is_private is False
    assert is_reachable(ip) is False


@pytest.mark.parametrize("addr", ["224.0.0.1", "239.255.255.255", "ff02::1"])
def test_multicast_is_refused_even_though_is_global_says_yes(addr):
    """First of the exceptions `is_global` gets wrong.

    The `if ip.version == 4` guard this test used to carry meant the
    headline assertion was never made for `ff02::1` — the one row where it
    is least obvious. It holds for v6 too: v6 multicast reports
    `is_global=True` as well.
    """
    ip = ipaddress.ip_address(addr)
    assert ip.is_global is True  # the surprise this test exists for
    assert is_reachable(ip) is False


@pytest.mark.parametrize(
    "addr,wraps",
    [("64:ff9b::7f00:1", "127.0.0.1"), ("64:ff9b::a9fe:a9fe", "169.254.169.254")],
)
def test_nat64_is_refused_even_though_is_global_says_yes(addr, wraps):
    """Second exception: NAT64 hides an IPv4 address inside a global IPv6 one.

    On a network with NAT64 these reach the wrapped address, and
    `is_global` returns True for the whole /96.
    """
    ip = ipaddress.ip_address(addr)
    assert ip.is_global is True  # the surprise this test exists for
    assert ipaddress.ip_address(wraps).is_global is False
    assert is_reachable(ip) is False


@pytest.mark.parametrize(
    "addr",
    [
        "::7f00:1",  # ::/96 IPv4-compatible — this is 127.0.0.1
        "::169.254.169.254",  # the same thing spelled out: cloud metadata
        "::10.0.0.1",
        "::ffff:0:7f00:1",  # ::ffff:0:0:0/96 IPv4-translated loopback
        "5f00::1",  # 5f00::/16 SRv6, absent from CPython's private table
        "5f00:db8:1234::1",
    ],
)
def test_ipv6_ranges_is_global_gets_wrong_are_refused(addr):
    """The third surprise, and the one that made the module's claim false.

    The module used to argue that allowing only `is_global` "closes every
    range I forgot". It does not: `is_global` is True for all of these and
    no IPv4 wrapper is unwrapped from them, so `::7f00:1` — loopback — was
    allowed on a plain AAAA record, no DNS trickery needed. What refuses
    them is the added requirement that a v6 address sit inside 2000::/3,
    the only range IANA allocates global unicast from.
    """
    ip = ipaddress.ip_address(addr)
    assert ip.is_global is True  # the surprise this test exists for
    assert ip not in ipaddress.ip_network("2000::/3")
    assert is_reachable(ip) is False


# ── the URL rule ────────────────────────────────────────────────────────────


def test_vet_url_accepts_http_and_https():
    assert vet_url("https://afkar.example/about") == ("https", "afkar.example", 443)
    assert vet_url("http://afkar.example:8080/") == ("http", "afkar.example", 8080)


@pytest.mark.parametrize(
    "raw,code",
    [
        ("file:///etc/passwd", "bad_scheme"),
        ("gopher://afkar.example/", "bad_scheme"),
        ("ftp://afkar.example/", "bad_scheme"),
        ("afkar.example", "bad_scheme"),  # no scheme at all
        ("https://user:pw@afkar.example/", "credentials_in_url"),
        ("https:///just-a-path", "no_host"),
    ],
)
def test_vet_url_refuses_everything_else(raw, code):
    with pytest.raises(UnsafeUrl) as err:
        vet_url(raw)
    assert err.value.code == code


# ── resolution ──────────────────────────────────────────────────────────────


def _fake_dns(monkeypatch, *addresses):
    """Stand in for DNS. Shape matches `getaddrinfo`'s 5-tuple."""

    def getaddrinfo(host, port, *args, **kwargs):
        out = []
        for addr in addresses:
            ip = ipaddress.ip_address(addr)
            family = socket.AF_INET6 if ip.version == 6 else socket.AF_INET
            sockaddr = (addr, port, 0, 0) if ip.version == 6 else (addr, port)
            out.append((family, socket.SOCK_STREAM, 6, "", sockaddr))
        return out

    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)


async def test_a_public_host_resolves(monkeypatch):
    _fake_dns(monkeypatch, "93.184.216.34")
    assert await resolve_vetted("afkar.example", 443) == "93.184.216.34"


async def test_a_host_pointing_at_metadata_is_refused(monkeypatch):
    _fake_dns(monkeypatch, "169.254.169.254")
    with pytest.raises(UnsafeUrl) as err:
        await resolve_vetted("totally-normal.example", 443)
    assert err.value.code == "host_not_public"


async def test_one_bad_record_sinks_the_whole_host(monkeypatch):
    """A host advertising both a public and a private address is refused.

    Mixed records are a known evasion, and a real business page has no
    reason to advertise 127.0.0.1.
    """
    _fake_dns(monkeypatch, "93.184.216.34", "127.0.0.1")
    with pytest.raises(UnsafeUrl) as err:
        await resolve_vetted("afkar.example", 443)
    assert err.value.code == "host_not_public"


async def test_dns_failure_is_its_own_code(monkeypatch):
    def boom(*args, **kwargs):
        raise socket.gaierror("nope")

    monkeypatch.setattr(socket, "getaddrinfo", boom)
    with pytest.raises(UnsafeUrl) as err:
        await resolve_vetted("afkar.example", 443)
    assert err.value.code == "dns_failed"


async def test_resolution_runs_on_this_modules_own_executor(monkeypatch):
    """DNS must not share the thread pool the LLM calls use.

    `asyncio.to_thread` puts the lookup on the event loop's *default*
    executor — the same 20 workers `ai_client`, `llm_client`, `media` and
    `video_montage` run their blocking work on, so stalling lookups from
    stranger-supplied URLs starve the AI path. This asserts the wiring, not
    wall-clock starvation: the resolving thread belongs to this module's
    own pool, and the default executor is never brought into existence.
    """
    import api.core.safe_fetch as safe_fetch_module

    resolving_threads: list[threading.Thread] = []

    def getaddrinfo(host, port, *args, **kwargs):
        resolving_threads.append(threading.current_thread())
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))]

    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)
    loop = asyncio.get_running_loop()
    assert getattr(loop, "_default_executor", None) is None

    assert await resolve_vetted("afkar.example", 443) == "93.184.216.34"

    executor = safe_fetch_module.dns_executor()
    assert isinstance(executor, ThreadPoolExecutor)  # bounded, and ours
    assert resolving_threads[0].name.startswith("safe-fetch-dns")
    # `to_thread` would have created this on first use.
    assert getattr(loop, "_default_executor", None) is None


async def test_the_resolver_pool_is_built_once(monkeypatch):
    import api.core.safe_fetch as safe_fetch_module

    assert safe_fetch_module.dns_executor() is safe_fetch_module.dns_executor()


async def test_the_refusal_does_not_hand_the_caller_the_address(monkeypatch):
    """`detail` is for the log; the caller gets a closed code.

    A response carrying the resolved address, or the underlying error text,
    is an oracle for whatever is listening inside the network.

    The second assertion reads `str(err.value)`, not `err.value.code`:
    `code` was already asserted equal to a fixed constant on the line
    above, so searching *it* for the address could not fail. The exception
    message is the value that actually travels — `super().__init__(code)`
    is what keeps `detail` out of it, and this is the test that notices if
    that changes.
    """
    _fake_dns(monkeypatch, "169.254.169.254")
    with pytest.raises(UnsafeUrl) as err:
        await resolve_vetted("totally-normal.example", 443)
    assert err.value.code == "host_not_public"
    assert "169.254.169.254" not in str(err.value)
    assert "169.254.169.254" in err.value.detail  # it belongs in the log


# ── fetching ────────────────────────────────────────────────────────────────


def _recording_transport(responses):
    """Serves `responses` in order and records each request it saw."""
    seen: list[httpx.Request] = []
    queue = list(responses)

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return queue.pop(0)

    return httpx.MockTransport(handle), seen


async def test_it_connects_to_the_vetted_address_not_the_hostname(monkeypatch):
    """The pin: we check an address, then talk to *that* address.

    Resolving again at connect time is the DNS-rebinding window — the
    check sees a public address and the connection gets a private one.
    """
    _fake_dns(monkeypatch, "93.184.216.34")
    transport, seen = _recording_transport([httpx.Response(200, text="<html>hi</html>")])

    out = await safe_get("https://afkar.example/about?x=1", transport=transport)

    assert out == Fetched(200, "<html>hi</html>", "https://afkar.example/about?x=1")
    assert str(seen[0].url) == "https://93.184.216.34/about?x=1"
    assert seen[0].headers["host"] == "afkar.example"
    assert seen[0].extensions["sni_hostname"] == "afkar.example"


async def test_a_non_default_port_survives_the_pin(monkeypatch):
    _fake_dns(monkeypatch, "93.184.216.34")
    transport, seen = _recording_transport([httpx.Response(200, text="ok")])

    await safe_get("http://afkar.example:8080/p", transport=transport)

    assert str(seen[0].url) == "http://93.184.216.34:8080/p"
    assert seen[0].headers["host"] == "afkar.example:8080"


async def test_an_ipv6_host_is_bracketed_in_the_pinned_url(monkeypatch):
    _fake_dns(monkeypatch, "2606:4700:10::ac42:93f3")
    transport, seen = _recording_transport([httpx.Response(200, text="ok")])

    await safe_get("https://afkar.example/", transport=transport)

    assert str(seen[0].url) == "https://[2606:4700:10::ac42:93f3]/"


@pytest.mark.parametrize("host_key", ["Host", "host", "HOST", "hOsT"])
async def test_caller_headers_are_kept_but_host_is_ours(monkeypatch, host_key):
    """However the caller spells `Host`, exactly one goes on the wire.

    Merging plain dicts overrode only the exact key `"Host"`, so a caller
    passing `{"host": ...}` shipped *two* `Host` headers — measured on the
    wire — and which one a server honours is the server's choice. The same
    hole let `{"accept-encoding": "gzip"}` through, which would really ask
    for gzip and get the answer thrown away as `bad_encoding`. So both
    headers are asserted here as lists, not by lookup: a lookup returns the
    first match and says nothing about a second.
    """
    _fake_dns(monkeypatch, "93.184.216.34")
    transport, seen = _recording_transport([httpx.Response(200, text="ok")])

    await safe_get(
        "https://afkar.example/",
        headers={"User-Agent": "a-browser", host_key: "spoofed.example"},
        transport=transport,
    )

    assert seen[0].headers["user-agent"] == "a-browser"
    assert seen[0].headers.get_list("host") == ["afkar.example"]


@pytest.mark.parametrize(
    "encoding_key", ["Accept-Encoding", "accept-encoding", "ACCEPT-ENCODING"]
)
async def test_the_caller_cannot_ask_for_compression_in_any_casing(
    monkeypatch, encoding_key
):
    _fake_dns(monkeypatch, "93.184.216.34")
    transport, seen = _recording_transport([httpx.Response(200, text="ok")])

    await safe_get(
        "https://afkar.example/",
        headers={encoding_key: "gzip, deflate, br"},
        transport=transport,
    )

    assert seen[0].headers.get_list("accept-encoding") == ["identity"]


# ── redirects: the reason a caller-side check is cosmetic ───────────────────


async def test_a_redirect_to_an_internal_address_is_refused(monkeypatch):
    """The whole point. A clean public URL 302s to the metadata service.

    This is why hardening cannot live in the caller: the caller only ever
    sees the first URL.
    """
    _fake_dns(monkeypatch, "93.184.216.34", "169.254.169.254")

    def getaddrinfo(host, port, *args, **kwargs):
        addr = "93.184.216.34" if host == "afkar.example" else "169.254.169.254"
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (addr, port))]

    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)
    transport, seen = _recording_transport(
        [httpx.Response(302, headers={"location": "http://metadata.internal/creds"})]
    )

    with pytest.raises(UnsafeUrl) as err:
        await safe_get("https://afkar.example/", transport=transport)

    assert err.value.code == "host_not_public"
    assert len(seen) == 1  # it never fetched the second hop


async def test_a_redirect_to_a_public_address_is_followed(monkeypatch):
    _fake_dns(monkeypatch, "93.184.216.34")
    transport, seen = _recording_transport(
        [
            httpx.Response(301, headers={"location": "https://afkar.example/new"}),
            httpx.Response(200, text="moved here"),
        ]
    )

    out = await safe_get("https://afkar.example/old", transport=transport)

    assert out.text == "moved here"
    assert out.url == "https://afkar.example/new"
    assert len(seen) == 2


async def test_a_relative_location_resolves_against_the_current_url(monkeypatch):
    _fake_dns(monkeypatch, "93.184.216.34")
    transport, seen = _recording_transport(
        [
            httpx.Response(302, headers={"location": "/landing"}),
            httpx.Response(200, text="ok"),
        ]
    )

    out = await safe_get("https://afkar.example/deep/page", transport=transport)

    assert out.url == "https://afkar.example/landing"


async def test_a_redirect_loop_stops_at_the_cap(monkeypatch):
    _fake_dns(monkeypatch, "93.184.216.34")
    transport, seen = _recording_transport(
        [httpx.Response(302, headers={"location": "https://afkar.example/again"})]
        * (MAX_REDIRECTS + 1)
    )

    with pytest.raises(UnsafeUrl) as err:
        await safe_get("https://afkar.example/", transport=transport)

    assert err.value.code == "too_many_redirects"
    assert len(seen) == MAX_REDIRECTS + 1


async def test_a_redirect_with_no_location_is_refused(monkeypatch):
    _fake_dns(monkeypatch, "93.184.216.34")
    transport, _ = _recording_transport([httpx.Response(302)])

    with pytest.raises(UnsafeUrl) as err:
        await safe_get("https://afkar.example/", transport=transport)

    assert err.value.code == "redirect_without_location"


async def test_a_redirect_with_two_locations_is_refused(monkeypatch):
    """Repeated `Location` headers are refused, not joined and parsed.

    httpx joins repeated headers with `", "`, so urljoining the joined
    value asked for `/ok,%20http://127.0.0.1:1/x` — one nonsense path.
    Not a bypass, since the host still comes from the first component and
    is re-vetted, but a response like this is not a well-formed redirect
    and guessing which half was meant is not our job.
    """
    _fake_dns(monkeypatch, "93.184.216.34")
    response = httpx.Response(
        302,
        headers=[
            ("location", "/ok"),
            ("location", "http://127.0.0.1:1/x"),
        ],
    )
    transport, seen = _recording_transport([response])

    with pytest.raises(UnsafeUrl) as err:
        await safe_get("https://afkar.example/", transport=transport)

    assert err.value.code == "duplicate_location"
    assert len(seen) == 1  # it never followed either one


# ── the rest of the belt ───────────────────────────────────────────────────


async def test_an_oversized_body_is_truncated_at_the_cap_not_discarded(monkeypatch):
    """The cap keeps the first `max_bytes` instead of throwing the page away.

    Discarding was a real behaviour regression: `www.cloudflare.com` is
    1.36 MB identity-encoded, 68% of the 2 MB cap, so one marketing page
    with an inlined SVG crossed it and yielded nothing. The consumer feeds
    the text to an LLM, for which the first 2 MB is perfectly usable.
    """
    _fake_dns(monkeypatch, "93.184.216.34")
    transport, _ = _recording_transport([httpx.Response(200, content=b"x" * 5000)])

    out = await safe_get("https://afkar.example/", max_bytes=1000, transport=transport)

    assert out.status_code == 200
    assert len(out.text) == 1000  # the hard stop is still hard
    assert out.truncated is True


async def test_a_body_at_the_cap_still_comes_back(monkeypatch):
    _fake_dns(monkeypatch, "93.184.216.34")
    transport, _ = _recording_transport([httpx.Response(200, content=b"x" * 1000)])

    out = await safe_get("https://afkar.example/", max_bytes=1000, transport=transport)

    assert len(out.text) == 1000
    # Exactly at the cap with nothing behind it is a whole page, not a
    # truncated one — the flag tells the caller the page is incomplete, so
    # it has to be wrong here or it means nothing.
    assert out.truncated is False


async def test_a_transport_error_becomes_a_code_not_a_message(monkeypatch):
    _fake_dns(monkeypatch, "93.184.216.34")

    def handle(request):
        raise httpx.ConnectError("Connection refused to 10.0.0.5:8080")

    with pytest.raises(UnsafeUrl) as err:
        await safe_get("https://afkar.example/", transport=httpx.MockTransport(handle))

    assert err.value.code == "fetch_failed"
    # The caller gets the code. The address stays in the log — so the thing
    # worth searching is the message, not `code`, which the line above has
    # already pinned to a constant that cannot contain an address.
    assert "10.0.0.5" not in str(err.value)
    assert "10.0.0.5" in err.value.detail


async def test_a_non_200_is_returned_not_raised(monkeypatch):
    """A 404 is the site's answer, not a failure of ours — callers check it."""
    _fake_dns(monkeypatch, "93.184.216.34")
    transport, _ = _recording_transport([httpx.Response(404, text="nope")])

    out = await safe_get("https://afkar.example/", transport=transport)

    assert out.status_code == 404


async def test_json_bodies_still_parse(monkeypatch):
    _fake_dns(monkeypatch, "93.184.216.34")
    transport, _ = _recording_transport([httpx.Response(200, json={"a": 1})])

    out = await safe_get("https://afkar.example/api", transport=transport)

    assert out.json() == {"a": 1}


async def test_tls_verification_is_on(monkeypatch):
    """It was `verify=False`. If anyone turns it back off, this goes red."""
    _fake_dns(monkeypatch, "93.184.216.34")
    built: list[dict] = []
    real_init = httpx.AsyncClient.__init__

    def spy(self, *args, **kwargs):
        built.append(kwargs)
        return real_init(self, *args, **kwargs)

    monkeypatch.setattr(httpx.AsyncClient, "__init__", spy)
    transport, _ = _recording_transport([httpx.Response(200, text="ok")])

    await safe_get("https://afkar.example/", transport=transport)

    assert built[0]["verify"] is True
    assert built[0]["follow_redirects"] is False


# ── compression: the cap has to mean something on both axes ────────────────


async def test_it_declines_compression_overriding_the_caller(monkeypatch):
    """No compression means no decompression bomb, and an honest cap.

    Browser headers normally ask for gzip. We force `identity` on top, so
    the bytes we counted are the bytes that arrived.
    """
    _fake_dns(monkeypatch, "93.184.216.34")
    transport, seen = _recording_transport([httpx.Response(200, text="ok")])

    await safe_get(
        "https://afkar.example/",
        headers={"Accept-Encoding": "gzip, deflate, br"},
        transport=transport,
    )

    assert seen[0].headers["accept-encoding"] == "identity"


async def test_a_compressed_response_is_refused_outright(monkeypatch):
    """We asked for `identity`. A compressed answer is refused, not decoded.

    This pins the **refusal** and nothing more. It cannot pin the ordering
    the refusal exists for: `httpx.Response(..., content=payload)` calls
    `read()` in `__init__`, so with `content-encoding: gzip` set the
    fixture decompresses the payload before `safe_get` is ever called —
    measured, `len(response.content)` is 1048576 from a 1051-byte payload,
    and `_content` is already populated, which `aiter_bytes()` then
    short-circuits to. The bomb has gone off in the test process either
    way. For the ordering, see the real-socket test below.
    """
    import gzip

    _fake_dns(monkeypatch, "93.184.216.34")
    payload = gzip.compress(b"\0" * (1024 * 1024))
    assert len(payload) < 5000  # a small body claiming to be a large one
    transport, _ = _recording_transport(
        [httpx.Response(200, headers={"content-encoding": "gzip"}, content=payload)]
    )

    with pytest.raises(UnsafeUrl) as err:
        await safe_get("https://afkar.example/", max_bytes=10_000, transport=transport)

    assert err.value.code == "bad_encoding"


def _gzip_bomb(size: int) -> bytes:
    """`size` zero bytes, gzipped, without ever holding `size` in memory."""
    import zlib

    compressor = zlib.compressobj(9, zlib.DEFLATED, 16 + zlib.MAX_WBITS)
    megabyte = b"\0" * (1024 * 1024)
    out = [compressor.compress(megabyte) for _ in range(size // len(megabyte))]
    out.append(compressor.flush())
    return b"".join(out)


def _encoded_server(payload: bytes, encoding: str):
    """A real socket serving `payload` under `Content-Encoding`. (port, stop)."""
    import threading as _threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Encoding", encoding)
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            try:
                self.wfile.write(payload)
            except (BrokenPipeError, ConnectionResetError):
                pass

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    _threading.Thread(target=server.serve_forever, daemon=True).start()

    def stop():
        server.shutdown()
        server.server_close()

    return server.server_address[1], stop


async def test_a_gzip_bomb_is_refused_before_a_byte_is_decompressed(monkeypatch):
    """The ordering, over a wire, with the decompressor still able to run.

    This is the test the claim needs. The mock-transport tests above prove
    the refusal but cannot prove it happens *first*, because the fixture
    decompresses for them. Here httpx holds a live gzip decoder and a
    60 MB bomb is on the socket; the header check runs before the body is
    streamed, so the decoder never gets a chunk.

    `tracemalloc` is the evidence: 60 MB cannot be decompressed inside a
    few MB of peak. Without the header check, one 64 KB raw read of
    gzipped zeros expands to tens of megabytes in a single
    `decompressobj.decompress` call — before the size cap gets a look at
    it, and times however many URLs are being gathered concurrently.
    """
    import tracemalloc

    import api.core.safe_fetch as safe_fetch_module

    bomb = _gzip_bomb(60 * 1024 * 1024)
    assert len(bomb) < 100_000  # 60 MB claiming to be 60 KB
    port, stop = _encoded_server(bomb, "gzip")
    tracemalloc.start()
    try:
        monkeypatch.setattr(safe_fetch_module, "is_reachable", lambda ip: True)
        tracemalloc.reset_peak()
        refusal = None
        try:
            await safe_get(f"http://127.0.0.1:{port}/", max_bytes=10_000)
        except UnsafeUrl as exc:
            refusal = exc
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
        stop()

    # The memory assertion comes first on purpose: it is the claim. Catching
    # the refusal by hand rather than with `pytest.raises` is what lets the
    # peak be measured even when nothing was refused.
    assert peak < 8 * 1024 * 1024, f"peaked at {peak / 1e6:.1f} MB — it decompressed"
    assert refusal is not None and refusal.code == "bad_encoding"


def _encoded_cases():
    """Real payloads: `httpx.Response` decodes eagerly when the header is set,
    so an invalid body fails in the fixture rather than in the code."""
    import gzip
    import zlib

    body = b"<html>hello</html>"
    return [
        ("gzip", gzip.compress(body)),
        ("deflate", zlib.compress(body)),
        ("gzip, gzip", gzip.compress(gzip.compress(body))),
        # No codec exists for this one, which is the point: the refusal reads
        # the header and never asks what the coding is.
        ("x-made-up", body),
    ]


@pytest.mark.parametrize("encoding,payload", _encoded_cases())
async def test_any_encoding_is_refused_including_stacked_and_unknown(
    monkeypatch, encoding, payload
):
    """Which codings are refused — not when the refusal happens.

    Same fixture caveat as above: these bodies are decoded inside
    `httpx.Response.__init__`. What they do pin is that the check reads the
    header and never asks what the coding means, so a stacked or invented
    coding is refused like any other.
    """
    _fake_dns(monkeypatch, "93.184.216.34")
    transport, _ = _recording_transport(
        [httpx.Response(200, headers={"content-encoding": encoding}, content=payload)]
    )

    with pytest.raises(UnsafeUrl) as err:
        await safe_get("https://afkar.example/", transport=transport)

    assert err.value.code == "bad_encoding"


async def test_an_explicit_identity_header_is_fine(monkeypatch):
    """`identity` is what we asked for, so saying it out loud is not an error."""
    _fake_dns(monkeypatch, "93.184.216.34")
    transport, _ = _recording_transport(
        [httpx.Response(200, headers={"content-encoding": "identity"}, text="ok")]
    )

    out = await safe_get("https://afkar.example/", transport=transport)

    assert out.text == "ok"


def _sized_server(payload: bytes):
    """A real socket serving `payload` with no encoding. Returns (port, stop)."""
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()

    def stop():
        server.shutdown()
        server.server_close()

    return server.server_address[1], stop


async def test_an_oversized_body_is_cut_at_the_cap_over_a_real_socket(monkeypatch):
    """The cap on the bytes that actually arrive.

    Over a real connection, not a mock transport — the streaming read and
    the counting are the thing under test, and a mock transport hands the
    body over without a wire to count.

    The address rule refuses loopback, correctly, which is what makes a
    local test server unreachable. That one guard is lifted here to test
    this one; it has twenty tests of its own above.
    """
    import api.core.safe_fetch as safe_fetch_module

    port, stop = _sized_server(b"x" * 50_000)
    try:
        monkeypatch.setattr(safe_fetch_module, "is_reachable", lambda ip: True)
        out = await safe_get(f"http://127.0.0.1:{port}/", max_bytes=10_000)
        assert out.truncated is True
        assert len(out.text) == 10_000
    finally:
        stop()


async def test_the_same_body_under_the_cap_comes_back_over_a_real_socket(monkeypatch):
    """The companion: proves the cap above is the reason, not the socket.

    Also the one end-to-end pass over a real connection — resolve, pin,
    Host header, stream, decode — rather than through a mock transport.
    """
    import api.core.safe_fetch as safe_fetch_module

    port, stop = _sized_server(b"x" * 50_000)
    try:
        monkeypatch.setattr(safe_fetch_module, "is_reachable", lambda ip: True)
        out = await safe_get(f"http://127.0.0.1:{port}/", max_bytes=1_000_000)
        assert out.status_code == 200
        assert len(out.text) == 50_000
        assert out.truncated is False
    finally:
        stop()


# ── the total time budget ──────────────────────────────────────────────────


def _dribbling_server(byte_count: int, gap: float):
    """A real socket that answers 200 and then dribbles one byte per `gap`.

    Every single read lands well inside any per-operation timeout; it is
    only the sum that is abusive. Returns (port, stop).
    """
    import threading as _threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(byte_count))
            self.end_headers()
            for _ in range(byte_count):
                try:
                    self.wfile.write(b"x")
                    self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError, ValueError):
                    return
                time.sleep(gap)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    _threading.Thread(target=server.serve_forever, daemon=True).start()

    def stop():
        server.shutdown()
        server.server_close()

    return server.server_address[1], stop


async def test_a_dribbling_server_cannot_hold_us_past_the_budget(monkeypatch):
    """`timeout` is the budget for the whole fetch, not for each read.

    Handing the timeout to `httpx.AsyncClient` applies it per operation, so
    a server sending one byte per 0.6 s held a `safe_get(timeout=2.0)` for
    59.8 s and then returned 200 — every read inside the limit, the sum
    unbounded. At the real 15 s default that is a socket, a request handler
    and a buffer held indefinitely, and the size cap cannot help because
    the attacker simply stays under it.

    The server below would take about 7.5 s to finish. The call must give
    up at its 1 s budget instead.
    """
    import api.core.safe_fetch as safe_fetch_module

    port, stop = _dribbling_server(byte_count=25, gap=0.3)
    try:
        monkeypatch.setattr(safe_fetch_module, "is_reachable", lambda ip: True)
        started = time.monotonic()
        with pytest.raises(UnsafeUrl) as err:
            await safe_get(f"http://127.0.0.1:{port}/", timeout=1.0)
        elapsed = time.monotonic() - started

        assert err.value.code == "timeout"
        assert elapsed < 3.0, f"budget was 1.0s, call took {elapsed:.1f}s"
    finally:
        stop()


async def test_the_budget_refusal_logs_the_host_not_the_url(monkeypatch, caplog):
    """A URL a stranger supplied can carry a token in its query string.

    Every refusal in this module logs the host for that reason, and
    `detail` is log-only, so it follows the same rule.
    """
    import logging

    import api.core.safe_fetch as safe_fetch_module

    port, stop = _dribbling_server(byte_count=25, gap=0.3)
    try:
        monkeypatch.setattr(safe_fetch_module, "is_reachable", lambda ip: True)
        with caplog.at_level(logging.WARNING, logger=safe_fetch_module.log.name):
            with pytest.raises(UnsafeUrl) as err:
                await safe_get(
                    f"http://127.0.0.1:{port}/p?session=SECRET-TOKEN", timeout=1.0
                )

        assert err.value.code == "timeout"
        assert "SECRET-TOKEN" not in err.value.detail
        assert "127.0.0.1" in err.value.detail  # the host still gets logged
        logged = " ".join(r.getMessage() for r in caplog.records)
        assert "SECRET-TOKEN" not in logged
    finally:
        stop()


async def test_a_fetch_inside_the_budget_is_untouched(monkeypatch):
    """The companion: the budget is why the test above fails, not the socket."""
    import api.core.safe_fetch as safe_fetch_module

    port, stop = _dribbling_server(byte_count=3, gap=0.05)
    try:
        monkeypatch.setattr(safe_fetch_module, "is_reachable", lambda ip: True)
        out = await safe_get(f"http://127.0.0.1:{port}/", timeout=2.0)
        assert out.status_code == 200
        assert out.text == "xxx"
    finally:
        stop()


# ── the pin over real TLS ──────────────────────────────────────────────────


@pytest.mark.network
async def test_a_real_https_site_is_fetched_over_verified_tls():
    """The pin plus `sni_hostname` yields a *verified* TLS session.

    Nothing else covers this. The constructor kwarg is asserted by a spy
    and the end-to-end real-socket tests are plain HTTP, so the single most
    refactor-fragile part of the design — connecting to a bare IP while the
    hostname travels in `Host` and in `extensions={"sni_hostname": ...}` —
    had no test, while the module docstring claims it as checked.

    A 200 here *is* the verification result: `verify=True` and the URL
    carries an IP literal, so without the SNI extension the handshake
    fails the hostname check and this comes back as `fetch_failed`.

    One request, and deselectable: `-m "not network"`.
    """
    out = await safe_get("https://example.com/", timeout=20.0)

    assert out.status_code == 200
    assert "example" in out.text.lower()
