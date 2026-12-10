"""Optional network layer (stdlib ``urllib`` only).

The pure core in :mod:`aipref_resolver.resolve` never touches the network;
this module gathers :class:`~aipref_resolver.resolve.Signals` for a URL.
robots.txt and tdmrep.json are cached per origin (scheme, host, port).
"""

from __future__ import annotations

import http.client
import ipaddress
import socket
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from email.message import Message
from urllib.parse import quote, urljoin, urlsplit, urlunsplit

from . import __version__
from .resolve import Signals, tdm_policy_urls
from .robots import MAX_ROBOTS_BYTES, RobotsTxt, parse_robots
from .tdmdoc import parse_document
from .tdmpolicy import TdmPolicy, parse_tdm_policy
from .tdmrep import TdmRepFile, parse_tdmrep

__all__ = [
    "Fetcher",
    "FetchResult",
    "DEFAULT_HTTP_USER_AGENT",
    "DEFAULT_MAX_DOCUMENT_BYTES",
    "origin_of",
    "url_problem",
    "wants_document",
]

#: Generic HTTP User-Agent. It is *not* the robots.txt product token.
DEFAULT_HTTP_USER_AGENT = f"aipref-resolver/{__version__} (+https://github.com/Xeltic69/aipref-resolver)"

_MAX_RESOURCE_BYTES = 1024 * 1024
_MAX_TDMREP_BYTES = 512 * 1024
_MAX_POLICY_BYTES = 512 * 1024
#: Default read limit for EPUB and PDF resources (their metadata can sit anywhere in the file).
DEFAULT_MAX_DOCUMENT_BYTES = 16 * 1024 * 1024


class _RedirectHandler(urllib.request.HTTPRedirectHandler):
    def __init__(self, max_redirects: int) -> None:
        # RFC 9309 Section 2.3.1.2: follow at least five consecutive redirects.
        self.max_redirections = max_redirects
        self.max_repeats = max_redirects

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        count = getattr(req, "_aipref_redirects", 0)
        if count >= self.max_redirections:
            raise urllib.error.HTTPError(req.full_url, code, "redirect limit exceeded", headers, fp)
        redirected = super().redirect_request(req, fp, code, msg, headers, newurl)
        if redirected is not None:
            redirected._aipref_redirects = count + 1
        return redirected


def _is_document(ctype: str, url: str) -> bool:
    """EPUB or PDF by Content-Type, or by file extension when the type is generic."""
    ct = ctype.split(";")[0].strip().lower()
    if ct in ("application/pdf", "application/x-pdf", "application/epub+zip"):
        return True
    path = urlsplit(url).path.lower()
    return ct in _GENERIC_TYPES and path.endswith((".pdf", ".epub"))


_GENERIC_TYPES = ("", "application/octet-stream", "binary/octet-stream")


def wants_document(ctype: str, url: str, body: bytes) -> bool:
    """Should ``body`` be parsed as an EPUB/PDF (TDMRep Sections 6.4-6.6)?

    True for an EPUB/PDF Content-Type or a generic type with a ``.pdf``/``.epub`` path.
    Content sniffing only applies when the declared type is generic or absent, and then
    only to a body that starts with ``%PDF-`` (ISO 32000-1, 7.5.2). A page declared as
    HTML (or any other specific type) is never re-read as a PDF, even if ``%PDF-``
    appears in its first bytes.
    """
    if not body:
        return False
    if _is_document(ctype, url):
        return True
    return ctype.split(";")[0].strip().lower() in _GENERIC_TYPES and body.startswith(b"%PDF-")


def origin_of(url: str) -> str:
    """Return ``scheme://host[:port]`` for ``url`` (lower-cased scheme and host)."""
    p = urlsplit(url)
    if p.scheme not in ("http", "https") or not p.hostname:
        raise ValueError(f"not an absolute http(s) URL: {url!r}")
    host = p.hostname
    if ":" in host:
        host = f"[{host}]"
    port = f":{p.port}" if p.port else ""
    return urlunsplit((p.scheme.lower(), host.lower() + port, "", "", ""))


def is_private_host(url: str) -> bool:
    """True if the host of ``url`` is, or resolves to, a non-public address.

    Covers loopback, private (RFC 1918, ULA), link-local, carrier-grade NAT, multicast,
    reserved and unspecified ranges. Unresolvable hosts count as public (the fetch
    fails anyway). The check runs before the request, so DNS rebinding is not covered.
    """
    host = (urlsplit(url).hostname or "").split("%")[0]
    if not host:
        return False
    try:
        addrs = [ipaddress.ip_address(host)]
    except ValueError:
        try:
            infos = socket.getaddrinfo(host, None)
        except (OSError, UnicodeError):
            return False
        addrs = []
        for info in infos:
            try:
                addrs.append(ipaddress.ip_address(str(info[4][0]).split("%")[0]))
            except ValueError:
                continue
    for ip in addrs:
        if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
            ip = ip.ipv4_mapped
        if not ip.is_global or ip.is_multicast:
            return True
    return False


def url_problem(url: str) -> str | None:
    """Return why ``url`` cannot be fetched (space, control character, no http(s) host) or ``None``."""
    for ch in url:
        if ch <= " " or ch == "" or "" <= ch <= "" or ch.isspace():
            return f"URL contains a space or control character ({ch!r})"
    try:
        p = urlsplit(url)
        host = p.hostname
        p.port  # noqa: B018 - raises ValueError for an invalid port
    except ValueError as exc:
        return f"invalid URL: {exc}"
    if p.scheme not in ("http", "https") or not host:
        return "not an absolute http(s) URL"
    return None


def _ascii_url(url: str) -> str:
    """Make an IRI sendable: IDNA host, percent-encoded non-ASCII elsewhere (RFC 3987 3.1)."""
    if url.isascii():
        return url
    p = urlsplit(url)
    host = p.hostname or ""
    host = host.encode("idna").decode("ascii") if host else host  # UnicodeError is a ValueError
    if ":" in host:
        host = f"[{host}]"
    netloc = host + (f":{p.port}" if p.port else "")
    if p.username is not None:
        user = quote(p.username, safe="%!$&'()*+,;=")
        pw = f":{quote(p.password, safe='%!$&()*+,;=')}" if p.password is not None else ""
        netloc = f"{user}{pw}@{netloc}"
    safe = "%!$&'()*+,;=:@/?~"
    return urlunsplit(
        (p.scheme, netloc, quote(p.path, safe=safe), quote(p.query, safe=safe), quote(p.fragment, safe=safe))
    )


@dataclass
class FetchResult:
    """Raw HTTP result. ``status`` is 0 on network errors."""

    url: str
    status: int
    headers: list[tuple[str, str]]
    body: bytes
    error: str | None = None
    #: The body was cut at the read limit.
    truncated: bool = False


class Fetcher:
    """Fetch robots.txt, tdmrep.json and the resource itself, politely.

    Parameters
    ----------
    http_user_agent:
        Value of the HTTP ``User-Agent`` header (generic by default).
    timeout:
        Socket timeout in seconds for each request.
    cache_ttl:
        Seconds to cache robots.txt / tdmrep.json per origin (RFC 9309 allows
        up to 24 hours).
    delay:
        Minimum number of seconds between the start of two network requests
        (robots.txt, tdmrep.json and resources alike). 0 disables it.
    max_document_bytes:
        Read limit for EPUB and PDF resources, whose embedded TDMRep metadata
        (Sections 6.4 to 6.6) is read. Other resources are read up to 1 MiB.
    """

    def __init__(
        self,
        http_user_agent: str = DEFAULT_HTTP_USER_AGENT,
        timeout: float = 10.0,
        cache_ttl: float = 24 * 3600,
        delay: float = 0.0,
        max_document_bytes: int = DEFAULT_MAX_DOCUMENT_BYTES,
        allow_private_policy_hosts: bool = False,
        max_redirects: int = 5,
    ) -> None:
        if type(max_redirects) is not int or max_redirects < 0:
            raise ValueError("max_redirects must be a non-negative integer")
        self.max_redirects = max_redirects
        self.http_user_agent = http_user_agent
        self.timeout = timeout
        self.cache_ttl = cache_ttl
        self.delay = delay
        self._last_request: float | None = None
        self._robots: dict[str, tuple[float, RobotsTxt]] = {}
        self.max_document_bytes = max_document_bytes
        #: Policy URLs come from remote content; by default they may not point to a private,
        #: loopback or link-local address on another host than the checked URL (SSRF guard).
        self.allow_private_policy_hosts = allow_private_policy_hosts
        self._tdmrep: dict[str, tuple[float, TdmRepFile | None]] = {}
        self._policies: dict[str, tuple[float, TdmPolicy]] = {}

    # -- low level -----------------------------------------------------------
    def get(self, url: str, max_bytes: int | Callable[[str, str], int], method: str = "GET") -> FetchResult:
        """Perform one request; never raises for HTTP or network errors.

        ``max_bytes`` may be a callable ``(content_type, final_url) -> limit``.
        """
        problem = url_problem(url)
        if problem:
            return FetchResult(url, 0, [], b"", f"ValueError: {problem}")
        if self.delay > 0 and self._last_request is not None:
            wait = self.delay - (time.monotonic() - self._last_request)
            if wait > 0:
                time.sleep(wait)
        self._last_request = time.monotonic()
        try:
            req = urllib.request.Request(
                _ascii_url(url), method=method, headers={"User-Agent": self.http_user_agent}
            )
            opener = urllib.request.build_opener(_RedirectHandler(self.max_redirects))
            with opener.open(req, timeout=self.timeout) as resp:
                limit = (
                    max_bytes(resp.headers.get("Content-Type", ""), resp.geturl())
                    if callable(max_bytes)
                    else max_bytes
                )
                body = resp.read(limit + 1) if method != "HEAD" else b""
                truncated = len(body) > limit
                return FetchResult(
                    resp.geturl(), resp.status, list(resp.headers.items()), body[:limit], truncated=truncated
                )
        except urllib.error.HTTPError as exc:
            hdrs = list(exc.headers.items()) if isinstance(exc.headers, Message) else []
            return FetchResult(url, exc.code, hdrs, b"", f"HTTP {exc.code}")
        except (urllib.error.URLError, OSError, ValueError, http.client.HTTPException) as exc:
            reason = getattr(exc, "reason", exc)
            return FetchResult(url, 0, [], b"", f"{type(exc).__name__}: {reason}")

    # -- site-wide files -----------------------------------------------------
    def robots(self, url: str) -> RobotsTxt:
        """Return the (cached) robots.txt for the origin of ``url``.

        2xx: parsed. 4xx except 429: unavailable (allow all). 429, 5xx and
        network errors: unreachable (disallow all), per RFC 9309 2.3.1.
        """
        origin = origin_of(url)
        hit = self._robots.get(origin)
        if hit and time.monotonic() - hit[0] < self.cache_ttl:
            return hit[1]
        res = self.get(origin + "/robots.txt", MAX_ROBOTS_BYTES)
        if 200 <= res.status < 300:
            robots = parse_robots(res.body)
            robots.http_status = res.status
            if res.truncated:
                robots.warnings.append(f"file larger than {MAX_ROBOTS_BYTES} bytes; truncated (RFC 9309 2.5)")
        elif 400 <= res.status < 500 and res.status != 429:
            robots = RobotsTxt.unavailable(res.status)
            if res.status not in (404, 410):
                robots.warnings.append(
                    f"robots.txt answered HTTP {res.status}: RFC 9309 treats this as 'unavailable' "
                    "(no restrictions), but it may be bot protection"
                )
        else:
            robots = RobotsTxt.unreachable(res.status or None)
            if res.error:
                robots.warnings.append(f"robots.txt fetch failed: {res.error}")
        self._robots[origin] = (time.monotonic(), robots)
        return robots

    def tdmrep(self, url: str) -> TdmRepFile | None:
        """Return the (cached) ``/.well-known/tdmrep.json`` or ``None`` if absent."""
        origin = origin_of(url)
        hit = self._tdmrep.get(origin)
        if hit and time.monotonic() - hit[0] < self.cache_ttl:
            return hit[1]
        res = self.get(origin + "/.well-known/tdmrep.json", _MAX_TDMREP_BYTES)
        tdm: TdmRepFile | None = None
        if 200 <= res.status < 300 and res.body.strip():
            tdm = parse_tdmrep(res.body)
        self._tdmrep[origin] = (time.monotonic(), tdm)
        return tdm

    def policy(self, policy_url: str) -> TdmPolicy:
        """Return the (cached) TDM Policy at ``policy_url`` (TDMRep Section 7)."""
        hit = self._policies.get(policy_url)
        if hit and time.monotonic() - hit[0] < self.cache_ttl:
            return hit[1]
        res = self.get(policy_url, _MAX_POLICY_BYTES)
        if 200 <= res.status < 300:
            pol = parse_tdm_policy(res.body)
            if res.truncated:
                pol.warnings.append("policy document truncated at 512 KiB")
        else:
            pol = TdmPolicy(error=f"not fetched: {res.error or f'HTTP {res.status}'}")
        self._policies[policy_url] = (time.monotonic(), pol)
        return pol

    def fill_policies(self, url: str, sig: Signals) -> None:
        """Fetch the TDM Policy of the effective TDMRep layer into ``sig.policies``.

        A relative policy reference is resolved against ``url``. The reference comes
        from remote content, so unless ``allow_private_policy_hosts`` is set, a policy on
        another host than ``url`` that is or resolves to a private, loopback or link-local
        address is not fetched (SSRF guard). Policy fetches do not consult robots.txt.
        """
        for ref in tdm_policy_urls(url, sig):
            if ref in sig.policies:
                continue
            absolute = urljoin(url, ref)
            if url_problem(absolute):
                sig.policies[ref] = TdmPolicy(error=f"not an absolute http(s) URL: {ref!r}")
            elif (
                not self.allow_private_policy_hosts
                and (urlsplit(absolute).hostname or "") != (urlsplit(url).hostname or "")
                and is_private_host(absolute)
            ):
                sig.policies[ref] = TdmPolicy(
                    error="not fetched: the policy host is a private, loopback or link-local address "
                    "(Fetcher(allow_private_policy_hosts=True) allows it)"
                )
            else:
                sig.policies[ref] = self.policy(absolute)

    def resource(self, url: str) -> tuple[list[tuple[str, str]], str | None, int]:
        """GET the resource; return (headers, html text or None, status). Status 0 = not fetched."""
        headers, html, status, _, _ = self._resource(url)
        return headers, html, status

    def fill_resource(self, url: str, sig: Signals) -> None:
        """Fetch the resource into ``sig``; a failed fetch is recorded as a warning, not hidden."""
        sig.headers, sig.html, status, error, res = self._resource(url)
        if status == 0:
            sig.warnings.append(f"resource was not fetched, so its headers and HTML are unknown: {error}")
            return
        ctype = next((v for k, v in res.headers if k.lower() == "content-type"), "")
        if wants_document(ctype, res.url, res.body):
            sig.document = parse_document(res.body, truncated=res.truncated)

    def _limit(self, ctype: str, url: str) -> int:
        return self.max_document_bytes if _is_document(ctype, url) else _MAX_RESOURCE_BYTES

    def _resource(self, url: str) -> tuple[list[tuple[str, str]], str | None, int, str | None, FetchResult]:
        res = self.get(url, self._limit)
        html: str | None = None
        ctype = next((v for k, v in res.headers if k.lower() == "content-type"), "")
        if res.body and "html" in ctype.lower():
            charset = "utf-8"
            if "charset=" in ctype.lower():
                charset = ctype.lower().split("charset=", 1)[1].split(";")[0].strip() or "utf-8"
            try:
                html = res.body.decode(charset, errors="replace")
            except LookupError:
                html = res.body.decode("utf-8", errors="replace")
        return res.headers, html, res.status, res.error, res

    def signals(
        self, url: str, fetch_resource: bool = True, product_token: str = "*", fetch_policy: bool = False
    ) -> Signals:
        """Collect all signals for ``url``.

        The resource itself is fetched only if ``fetch_resource`` is true *and*
        robots.txt allows ``product_token`` to crawl it. With ``fetch_policy``
        the TDM Policy of the effective TDMRep layer is fetched too.
        """
        robots = self.robots(url)
        tdm = self.tdmrep(url)
        sig = Signals(robots=robots, tdmrep=tdm)
        if fetch_resource and robots.crawl(url, product_token).allowed:
            self.fill_resource(url, sig)
        if fetch_policy:
            self.fill_policies(url, sig)
        return sig
