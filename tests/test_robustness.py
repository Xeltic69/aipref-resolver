"""Robustness: hostile input must stay fast, and the CLI must fail with clear messages and exit codes.

The time limits are generous (CI machines are slow); before 0.4.0 each of these inputs took
from 20 seconds to hours.
"""

from __future__ import annotations

import json
import random
import re
import time
from html.parser import HTMLParser
from pathlib import Path

import pytest

from aipref_resolver import RobotsTxt, Signals, parse_document, parse_robots, parse_tdmrep, resolve
from aipref_resolver import cli as cli_module
from aipref_resolver.cli import main
from aipref_resolver.fetch import Fetcher
from aipref_resolver.pathmatch import glob_match
from aipref_resolver.tdmrep import tdm_from_html

DATA = Path(__file__).resolve().parent.parent / "testdata"
SLOW = 3.0  # seconds; every case below takes well under 0.5 s on a laptop


def _timed(fn: object, *args: object) -> object:
    start = time.perf_counter()
    result = fn(*args)  # type: ignore[operator]
    elapsed = time.perf_counter() - start
    assert elapsed < SLOW, f"took {elapsed:.1f} s"
    return result


# -- robots.txt / tdmrep.json path patterns ----------------------------------------------------


def _reference_match(pattern: str, target: str) -> bool:
    """The regex translation used before 0.4.0 (exponential, but obviously correct)."""
    anchored = pattern.endswith("$")
    body = pattern[:-1] if anchored else pattern
    regex = ".*".join(re.escape(piece) for piece in body.split("*"))
    return re.compile(regex + ("\\Z" if anchored else ""), re.DOTALL).match(target) is not None


def test_glob_match_agrees_with_regex_reference() -> None:
    rng = random.Random(9309)
    alphabet = "ab/*$"
    for _ in range(20000):
        pattern = "".join(rng.choice(alphabet) for _ in range(rng.randint(0, 8)))
        target = "".join(rng.choice("ab/$") for _ in range(rng.randint(0, 10)))
        assert glob_match(pattern, target) == _reference_match(pattern, target), (pattern, target)


@pytest.mark.parametrize(
    ("pattern", "target", "expected"),
    [
        ("/", "/anything", True),
        ("/a*", "/a", True),
        ("/*.php$", "/index.php", True),
        ("/*.php$", "/index.php?x", False),
        ("/fish*", "/Fish", False),
        ("/a$", "/a", True),
        ("/a$", "/ab", False),
        ("/a*b$", "/ab", True),
        ("/a*ab$", "/ab", False),  # the last piece may not overlap the first
        ("/$x", "/$x", True),  # "$" is only special at the end
        ("**", "", True),
        ("$", "", True),
        ("*$", "/x", True),
    ],
)
def test_glob_match_cases(pattern: str, target: str, expected: bool) -> None:
    assert glob_match(pattern, target) is expected


def test_hostile_robots_wildcards_are_fast() -> None:
    robots = parse_robots("User-agent: *\nDisallow: /" + "*a" * 40 + "*b\n")
    result = _timed(robots.crawl, "https://example.com/" + "a" * 100_000, "bot")
    assert result.allowed  # type: ignore[attr-defined]


def test_many_wildcard_rules_are_fast() -> None:
    body = "User-agent: *\n" + "".join(f"Disallow: /*x{i}*y*z\n" for i in range(20000))
    robots = parse_robots(body)
    _timed(lambda: [robots.crawl(f"https://example.com/{i}" + "x" * 500, "bot") for i in range(20)])


def test_hostile_tdmrep_location_is_fast() -> None:
    tdm = parse_tdmrep(json.dumps([{"location": "/" + "*a" * 30 + "*b", "tdm-reservation": 1}] * 100))
    assert _timed(tdm.lookup, "https://example.com/" + "a" * 20000) is None


# -- PDF XMP packets ---------------------------------------------------------------------------


@pytest.mark.parametrize("tag", [b"<x:xmpmeta ", b"<rdf:RDF ", b"<xmpmeta>"])
def test_unclosed_xmp_start_tags_are_fast(tag: bytes) -> None:
    data = b"%PDF-1.7\n" + tag * 400_000
    doc = _timed(parse_document, data)
    assert doc.value is None  # type: ignore[attr-defined]


def test_many_xmp_packets_are_capped() -> None:
    packet = (
        b'<x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">'
        b'<rdf:Description xmlns:tdm="http://www.w3.org/ns/tdmrep/" tdm:reservation="1"/>'
        b"</rdf:RDF></x:xmpmeta>"
    )
    data = b"%PDF-1.7\n" + packet * 5000
    doc = _timed(parse_document, data)
    assert doc.value is not None and doc.value.reservation == 1  # type: ignore[attr-defined]
    assert any("5000 XMP packets found; only the last 256" in w for w in doc.warnings)  # type: ignore[attr-defined]


def test_xmp_packet_spans_match_lazy_regex() -> None:
    """The linear scanner finds the same packets as the old ``<x:xmpmeta\\b.*?</x:xmpmeta\\s*>``."""
    from aipref_resolver.tdmdoc import _XMP_TAGS, _elements

    old = re.compile(rb"<(?:[A-Za-z_][\w.-]*:)?xmpmeta\b.*?</(?:[A-Za-z_][\w.-]*:)?xmpmeta\s*>", re.S)
    rng = random.Random(14)
    pieces = [b"<x:xmpmeta>", b"</x:xmpmeta>", b"<xmpmeta ", b"</xmpmeta >", b"<x:xmpmetax", b"abc", b"<"]
    for _ in range(3000):
        data = b"".join(rng.choice(pieces) for _ in range(rng.randint(0, 12)))
        assert _elements(data, _XMP_TAGS) == [(m.start(), m.group()) for m in old.finditer(data)], data


# -- HTML <meta> -------------------------------------------------------------------------------

_HTML_CASES = json.loads((DATA / "html_meta.json").read_text(encoding="utf-8"))["cases"]


@pytest.mark.parametrize("case", _HTML_CASES, ids=[c["name"] for c in _HTML_CASES])
def test_html_meta_vectors(case: dict[str, object]) -> None:
    value = tdm_from_html(str(case["html"]))
    assert (value.reservation if value else None) == case["reservation"]
    assert (value.policy if value else None) == case["policy"]


@pytest.mark.parametrize(
    "html",
    [
        "<!--" + "<a " * 100_000,  # 47 s on Python 3.10.11 with html.parser
        "<" * 1_000_000,
        '<meta content="' + "x" * 1_000_000,
        "<a b=" * 200_000,
        "<script>" + "</scrip" * 150_000,
        "<!" * 500_000,
        '<meta name="x">' * 70_000,
    ],
    ids=[
        "open-comment",
        "repeated-angle-brackets",
        "long-quoted-attribute",
        "repeated-open-tag",
        "partial-script-closers",
        "repeated-declaration-openers",
        "many-meta-elements",
    ],
)
def test_hostile_html_is_fast(html: str) -> None:
    _timed(tdm_from_html, html)


class _Reference(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.metas: list[dict[str, str]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "meta":
            self.metas.append({k: v or "" for k, v in attrs})


def test_meta_scanner_agrees_with_html_parser_on_ordinary_markup() -> None:
    """On well-formed markup (no duplicates, nothing cut off) both find the same <meta> tags."""
    from aipref_resolver.tdmrep import _meta_elements

    rng = random.Random(63)
    names = ["tdm-reservation", "tdm-policy", "description", "TDM-Reservation"]
    values = ["1", "0", " 1 ", "https://example.com/p?a=1&amp;b=2", "a>b", "x y", "&#49;"]

    def attr(name: str, value: str) -> str:
        quote = rng.choice(['"', "'"]) if (" " in value or ">" in value) else rng.choice(['"', "'", ""])
        return f"{name}{rng.choice(['=', ' = '])}{quote}{value}{quote}"

    def element() -> str:
        kind = rng.randrange(6)
        if kind == 0:
            return f"<META {attr('name', rng.choice(names))} {attr('content', rng.choice(values))}>"
        if kind == 1:
            return f"<meta {attr('content', rng.choice(values))} {attr('name', rng.choice(names))}/>"
        if kind == 2:
            return "<!-- <meta name=tdm-reservation content=1> -->"
        if kind == 3:
            return '<script>var x = \'<meta name="tdm-reservation" content="1">\';</script>'
        if kind == 4:
            return "<p class=a>text &amp; more</p>"
        return "<!DOCTYPE html>"

    for _ in range(500):
        html = "".join(element() for _ in range(rng.randint(0, 8)))
        ref = _Reference()
        ref.feed(html)
        ref.close()
        assert list(_meta_elements(html)) == ref.metas, html


# -- CLI ---------------------------------------------------------------------------------------


def test_cli_directory_is_a_clear_usage_error(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        main(["check", "https://example.com/", "--offline", "--robots-file", str(tmp_path)])
    assert exc.value.code == 2
    assert "is a directory" in capsys.readouterr().err


@pytest.fixture
def offline_fetcher(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(Fetcher, "robots", lambda self, url: RobotsTxt.unavailable(404))
    monkeypatch.setattr(Fetcher, "tdmrep", lambda self, url: None)


def test_cli_batch_internal_error_is_reported_and_run_continues(
    offline_fetcher: None,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    real = cli_module.resolve

    def flaky(url: str, *args: object, **kwargs: object) -> object:
        if "boom" in url:
            raise KeyError("simulated bug")
        return real(url, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(cli_module, "resolve", flaky)
    urls = tmp_path / "urls.txt"
    urls.write_text("https://example.com/boom\nhttps://example.com/ok\n", encoding="utf-8")
    assert main(["batch", str(urls), "--no-resource", "--fail-on", "unspecified"]) == 4
    cap = capsys.readouterr()
    rows = cap.out.splitlines()
    assert rows[0].startswith("ERROR\thttps://example.com/boom\tline 1: internal error KeyError")
    assert rows[1].startswith("UNSPECIFIED\thttps://example.com/ok")
    assert "invalid 0, error 1" in cap.err


def test_cli_batch_interrupt_prints_summary(
    offline_fetcher: None,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    calls = []

    def interrupt_second(url: str, *args: object, **kwargs: object) -> object:
        calls.append(url)
        if len(calls) == 2:
            raise KeyboardInterrupt
        return resolve(url, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(cli_module, "resolve", interrupt_second)
    urls = tmp_path / "urls.txt"
    urls.write_text("".join(f"https://example.com/{i}\n" for i in range(5)), encoding="utf-8")
    assert main(["batch", str(urls), "--no-resource"]) == 130
    cap = capsys.readouterr()
    assert len(cap.out.splitlines()) == 1
    assert "unspecified 1" in cap.err and "interrupted at URL 2 of 5" in cap.err


class _ClosedPipe:
    """A stdout whose reader went away."""

    def write(self, text: str) -> int:
        raise BrokenPipeError(32, "Broken pipe")

    def flush(self) -> None:
        raise BrokenPipeError(32, "Broken pipe")


def test_cli_broken_pipe_exits_quietly(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    robots = tmp_path / "robots.txt"
    robots.write_text("User-agent: *\nDisallow: /\n", encoding="utf-8")
    monkeypatch.setattr("sys.stdout", _ClosedPipe())
    assert main(["check", "https://example.com/", "--offline", "--robots-file", str(robots)]) == 141


def test_resolve_never_raises_on_hostile_signal_mix() -> None:
    """End to end: a hostile robots.txt, tdmrep.json and HTML together still resolve quickly."""
    sig = Signals(
        robots=parse_robots("User-agent: *\nAllow: /" + "*a" * 50 + "*b\nContent-Usage: train-ai=n\n"),
        tdmrep=parse_tdmrep(json.dumps([{"location": "/" + "*a" * 50, "tdm-reservation": 1}])),
        html="<!--" + "<meta " * 50_000,
    )
    decision = _timed(resolve, "https://example.com/" + "a" * 50_000, "bot", "train-ai", sig)
    assert decision.decision.value == "disallowed"  # type: ignore[attr-defined]
