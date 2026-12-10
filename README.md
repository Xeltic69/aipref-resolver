# aipref-resolver

[![CI](https://github.com/Xeltic69/aipref-resolver/actions/workflows/ci.yml/badge.svg)](https://github.com/Xeltic69/aipref-resolver/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/Xeltic69/aipref-resolver?sort=semver)](https://github.com/Xeltic69/aipref-resolver/releases/latest)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
![Language](https://img.shields.io/github/languages/top/Xeltic69/aipref-resolver)
[![Last commit](https://img.shields.io/github/last-commit/Xeltic69/aipref-resolver)](https://github.com/Xeltic69/aipref-resolver/commits/main)

Status: **alpha**. The specs it implements are still drafts and change often.

**aipref-resolver** answers one question: *may crawler `UA` use this URL for purpose `P`*
(AI training, AI input such as RAG, search, or plain crawling)? It reads every machine-readable
opt-out signal a site can publish (robots.txt Allow/Disallow under RFC 9309, the IETF AI-preferences
`Content-Usage` rule and HTTP header, Cloudflare's `Content-Signal` line, and W3C TDMRep
(`tdmrep.json`, `tdm-reservation` header, HTML `<meta>`, EPUB and PDF metadata, and the TDM Policy
behind a reservation)), then combines them with a documented
precedence rule. You get one decision (`allowed` / `disallowed` / `unspecified`), plus the list of
signals behind it and the rule that settled it. The core is pure Python with no dependencies and
does no network access. A stdlib fetcher, a CLI and a Scrapy middleware are included.

## Why this exists / what exists already

Crawler operators have to honour machine-readable rights reservations. For example, the EU
CDSM Directive Art. 4 and the GPAI Code of Practice expect text-and-data-mining opt-outs to be
respected. These opt-outs now come in several competing formats, though, and each tool covers
only one of them:

- [google/robotstxt](https://github.com/google/robotstxt) (C++), [scrapy/protego](https://github.com/scrapy/protego)
  and Python's [`urllib.robotparser`](https://docs.python.org/3/library/urllib.robotparser.html) parse
  robots.txt Allow/Disallow, but not `Content-Usage` or `Content-Signal`.
- [ai-robots-txt/ai.robots.txt](https://github.com/ai-robots-txt/ai.robots.txt) is a list of AI crawler
  user agents for blocking, not a resolver.
- The [IETF aipref drafts](https://github.com/ietf-wg-aipref/drafts) define the vocabulary but ship no library.
- TDMRep is specified by a W3C community group report. I found no library that combines it with
  robots.txt-based preferences.

No library I could find combines all of these into one answer with an explanation. This one does.
It is a building block, not legal advice: whether and how preferences must be followed is out of scope,
as the vocab draft itself says in Section 3.2.

## Install

```bash
pip install "git+https://github.com/Xeltic69/aipref-resolver"
# with the Scrapy middleware:
pip install "aipref-resolver[scrapy] @ git+https://github.com/Xeltic69/aipref-resolver"
```

Requires Python >= 3.10. No runtime dependencies.

## Quickstart (CLI)

```console
$ aipref-resolver check https://example.com/news/1 --purpose train-ai --ua MyBot     --offline --robots-file examples/robots.txt --tdmrep-file examples/tdmrep.json
train-ai: DISALLOWED  [most-restrictive] disallowed by: robots.txt Content-Signal, robots.txt Content-Usage
  - robots.txt allow/disallow: allowed (crawl)
      longest match: allow: / (group: *) [line 3]
  - robots.txt Content-Usage: disallowed (train-ai)
      line 6, path (all paths), group *: train-ai=n, search=y
  - robots.txt Content-Signal: disallowed (ai-train)
      line 9, path (all paths), group *: search=yes, ai-input=no, ai-train=no
  - TDMRep tdmrep.json: allowed (tdm-reservation)
      rule #2 location '/'
$ echo $?
1
```

Without `--offline` and the file options, robots.txt, tdmrep.json and the page itself are fetched.

- `check URL --purpose P --ua TOKEN [--json]` decides one purpose.
- `explain URL --ua TOKEN [--json]` shows the decision for every purpose and every signal found
  (robots.txt groups and rules, tdmrep.json rules, headers, HTML meta, parse warnings).
- Offline: `--offline --robots-file robots.txt --tdmrep-file tdmrep.json --header "Content-Usage: train-ai=n" --html-file page.html`.
  You can also pass `--robots-status unavailable|unreachable`.
- `--no-resource` skips fetching the page itself. Only robots.txt and tdmrep.json are fetched.
- `batch FILE [--purpose P] [--ua TOKEN] [--json] [--fail-on disallowed|unspecified]` checks many URLs
  (one per line, `-` reads stdin). robots.txt and tdmrep.json are fetched once per origin, so auditing a
  crawl frontier costs one request per site plus (unless `--no-resource`) one per URL; use `--delay SECONDS`
  to keep at least that long between any two requests (robots.txt and tdmrep.json fetches included). Output is `DECISION<TAB>url<TAB>rule` per line, or JSON Lines with `--json`; the
  summary goes to stderr.
- `--no-legacy` ignores labels from earlier aipref vocab drafts (see below).
- EPUB and PDF resources are read for embedded TDMRep metadata (`tdm:reservation`, `tdm:policy`;
  TDMRep Sections 6.4 to 6.6), which supersedes every other TDMRep layer. Offline: `--document-file book.epub`.
  The fetcher reads up to 16 MiB of an EPUB/PDF (`Fetcher(max_document_bytes=...)`); a truncated EPUB is
  still read from its local file headers. Only `mimetype`, `META-INF/container.xml` and the Package Document
  are decompressed (at most 4 MiB each, 12 MiB in total), so crafted archives cannot exhaust memory.
- `--fetch-policy` (also for `batch`) fetches the TDM Policy that the applying TDMRep signal points to
  and prints a summary next to the signal: the permissions offered, their duties (`obtainConsent`,
  `compensate`), purpose constraints and the rightsholder's contact points, plus validation warnings
  against TDMRep Section 7. Offline: `--policy-file policy.json`. A policy is a licence *offer*: it never
  turns a reservation into `allowed`. The policy URL comes from remote content: it is fetched without a
  robots.txt check, and a policy on another host that is or resolves to a private, loopback or link-local
  address is not fetched (SSRF guard; `Fetcher(allow_private_policy_hosts=True)` turns it off). The check
  happens before the request, so DNS rebinding is not covered: when running server-side, add your own
  egress filtering.

Exit codes:

| Code | `check` | `explain` |
|------|---------|-----------|
| 0 | allowed | success |
| 1 | disallowed | - |
| 2 | usage error: bad option or purpose, non-http(s) URL, unreadable `--robots-file`/`--tdmrep-file`/`--html-file`/`--document-file`/`--policy-file`/batch file, malformed `--header` | same (`batch`: also any invalid URL line) |
| 3 | unspecified | - |
| 130 | interrupted (Ctrl+C) | same |
| 141 | stdout closed early (for example piped into `head`); no traceback | same |

`batch` exits 0 when done, unless `--fail-on` is set and a URL has that decision (1 for disallowed, 3 for unspecified).
An unexpected internal error on one URL (a bug: please report it) is printed as an `ERROR` row (or `{"url", "error"}` with `--json`),
the run continues, and `batch` exits 4 unless an invalid line already makes it exit 2. On Ctrl+C `batch` still prints its summary
("interrupted at URL n of m") and exits 130.
An invalid URL line (not absolute http(s), or containing a space or control character) makes `batch` exit 2, and 2 wins over
`--fail-on`: a list with one disallowed and one invalid URL exits 2. A CI gate that needs the disallowed result should fix or filter
the invalid lines first (they are printed as `INVALID` rows or, with `--json`, as `{"url", "error"}` objects; the other lines are still processed).
Control characters (for example a TAB) inside a URL line are shown escaped (`	`) so every text row keeps exactly three TAB-separated fields.
Output never fails on a legacy console encoding: characters it cannot encode are written as backslash escapes.
Non-ASCII URLs are sent as IRIs converted per RFC 3987 (IDNA host, percent-encoded path/query). If the page itself cannot be fetched,
the decision carries a warning ("resource was not fetched ..."); without the page's headers it is usually `unspecified`.
`--timeout` must be a finite number greater than 0 and `--delay` a finite number of at least 0; other values are usage errors (exit 2).

Purposes: `train-ai` (aliases `train-genai`, `ai-train`), `ai-use` (alias `ai-input`), `search`, `crawl`.
`--ua` is the robots.txt **product token** of your crawler (e.g. `MyBot`), not a full User-Agent header.
The HTTP requests themselves use a generic User-Agent (`aipref-resolver/<version> (+repo URL)`).

## Library usage

```python
from aipref_resolver import Signals, parse_document, parse_robots, parse_tdmrep, resolve

signals = Signals(
    robots=parse_robots(robots_txt_bytes),  # or RobotsTxt.unavailable() / .unreachable()
    tdmrep=parse_tdmrep(tdmrep_json_bytes),  # /.well-known/tdmrep.json, optional
    headers=[("Content-Usage", "train-ai=n")],  # response headers of the URL, optional
    html=page_html,  # for TDMRep <meta>, optional
    document=parse_document(pdf_or_epub_bytes),  # TDMRep EPUB/PDF metadata, optional
)
d = resolve("https://example.com/a", "MyBot", "train-ai", signals)
d.decision  # Pref.DISALLOWED
d.rule  # "most-restrictive"
d.signals  # [Signal(source=..., spec=..., effect=..., detail=..., label=...)]
d.to_dict()  # JSON-ready
```

Network helper (stdlib `urllib`, timeouts, robots.txt and tdmrep.json cached per origin for 24 h):

```python
from aipref_resolver.fetch import Fetcher

signals = Fetcher(timeout=10).signals(url, product_token="MyBot", fetch_policy=True)
signals.policies  # {"https://.../policy.json": TdmPolicy(...)}, see parse_tdm_policy()
```

Scrapy (see `examples/scrapy_settings.py`):

```python
DOWNLOADER_MIDDLEWARES = {"aipref_resolver.contrib.scrapy.AiprefMiddleware": 590}
AIPREF_PURPOSE = "train-ai"
AIPREF_PRODUCT_TOKEN = "MyBot"
AIPREF_ACTION = "drop"  # or "annotate"
```

Before the download, the middleware checks robots.txt only. After the download it also checks
tdmrep.json, the response headers, the HTML and the metadata of EPUB/PDF responses. The decision is stored in `request.meta["aipref"]`.
Note that the site files are fetched with the blocking stdlib fetcher, once per origin.

More in [`examples/`](examples/).

## Precedence

1. **Acquisition gate (RFC 9309).** If robots.txt does not let your product token fetch the URL,
   every purpose is `disallowed` (`rule = crawl-disallowed`). attach-05 Section 3.1 says that
   usage preferences apply only to URLs that can be crawled. An unreachable robots.txt (5xx, 429,
   network error) counts as a full disallow (RFC 9309 2.3.1.4). An unavailable one (other 4xx)
   allows crawling but expresses no preferences.
2. **Most specific within a source.**
   - robots.txt: the group for your product token is used; if there is none, the `*` group.
     Groups with the same token are merged. Among `Content-Usage` (or `Content-Signal`) rules, the
     longest matching path wins. Rules with no path match everything with length 0. If several rules
     share the longest path, they are combined most-restrictively (attach-05 Section 3.1).
   - Statement of preference: the vocab-08 processing algorithm applies. If a key appears twice, the
     last one wins. Values other than the tokens `y`/`n` are unknown, and a Dictionary that fails to
     parse makes everything unknown.
   - TDMRep: `tdmrep.json` (first matching rule in file order) is superseded by the
     `tdm-reservation` header, which is superseded by HTML `<meta>` (TDMRep 6.7). An absent or
     invalid value never resets an earlier one.
3. **Most restrictive across sources** (vocab-08 Section 5.1). If any source disallows the purpose,
   it is `disallowed` (`most-restrictive`). Otherwise, if any source allows it, it is `allowed`
   (`allowed-no-objection`). Otherwise it is `unspecified` (`no-signal`). For the `crawl` purpose,
   only step 1 applies (`crawl-allowed`).

What you do with `unspecified` is your policy. The vocab draft deliberately takes no position (Section 5).

## Supported specifications

| Signal | Spec (version implemented) |
|--------|----------------------------|
| robots.txt Allow/Disallow | [RFC 9309](https://www.rfc-editor.org/rfc/rfc9309) |
| Vocabulary + statement format | [draft-ietf-aipref-vocab-08](https://datatracker.ietf.org/doc/draft-ietf-aipref-vocab/08/) (2026-09-14): `train-ai`, `ai-use`, `search` |
| `Content-Usage` in robots.txt and HTTP | [draft-ietf-aipref-attach-05](https://datatracker.ietf.org/doc/draft-ietf-aipref-attach/05/) (2026-08-19) |
| Structured field Dictionary | [RFC 9651](https://www.rfc-editor.org/rfc/rfc9651) (own parser) |
| `Content-Signal` in robots.txt | [Cloudflare Content Signals Policy](https://contentsignals.org/): `search`, `ai-input`, `ai-train` = `yes`/`no` |
| TDMRep (`tdmrep.json`, headers, HTML meta, EPUB 2/3 and PDF metadata, TDM Policy) | [W3C TDMRep CG Final Report, 2024-05-10](https://www.w3.org/community/reports/tdmrep/CG-FINAL-tdmrep-20240510/) |

The implemented revisions are exported as `aipref_resolver.VOCAB_REVISION`, `ATTACH_REVISION` and `TDMREP_VERSION`.

### Documented assumptions

- **Purpose mapping.** `train-ai` is matched against aipref `train-ai` and Content-Signal `ai-train`.
  `ai-use` is matched against aipref `ai-use` and Content-Signal `ai-input`. `search` is matched
  against both specs' `search`. vocab-08 defines `train-ai` as training *generative* models, so
  `train-genai` is an alias.
- **TDMRep scope.** A TDM reservation (`tdm-reservation: 1`) is applied to `train-ai` and `ai-use`,
  not to `search`. This can be configured with `resolve(..., tdm_purposes=...)`. TDMRep path
  matching uses the URL path plus query, like robots.txt.
- **Legacy vocabulary labels (on by default, `--no-legacy` to disable).** The label set changed
  between drafts. vocab-02/03 had `train-genai`, and vocab-02 to 04 had an umbrella category (`all`
  or `bots`). `train-genai` is read as `train-ai` and combined most-restrictively with it. The
  umbrella label applies to a purpose only if no specific label is present. Other old labels (vocab-01
  `tdm`/`ai`/`genai`/`inference`, vocab-04 `ai-output`) are ignored.
- **Content-Signal syntax.** This is treated like `Content-Usage`: it is scoped to its group, has an
  optional leading path, and uses longest-match. Keys and values are case-insensitive, and only
  `yes`/`no` count. If a key repeats on one line, the most restrictive value wins.
- **Rules outside groups.** `Content-Usage` and `Content-Signal` lines before the first `User-agent`
  are ignored with a warning, as RFC 9309 says for Allow/Disallow.
- **`*` group preferences do not leak.** A crawler with its own group does not inherit the
  `Content-Usage` rules of the `*` group, following RFC 9309 group semantics.
- **robots.txt fetch status.** 4xx except 429 means unavailable. Any 4xx other than 404/410 also
  gets a "may be bot protection" warning. 429, 5xx and network errors mean unreachable.
- **TDMRep in EPUB and PDF.** The spec binds the `tdm` prefix to `http://www.w3.org/ns/tdmrep#` for
  EPUB 3 but to `http://www.w3.org/ns/tdmrep/` for PDF; both IRIs are accepted in both formats. In EPUB 3
  the prefix is resolved through `package/@prefix` (another name bound to the TDMRep IRI works, `tdm` bound
  to a different IRI does not count); an undeclared `tdm:` prefix is accepted with a warning. A `<meta>`
  with `refines` is ignored. XMP properties are read in element and attribute form. In a PDF only the
  document-level XMP counts: the stream referenced by the Catalog's `/Metadata` entry (ISO 32000-1, Table 28;
  TDMRep 6.6 says the document metadata covers every page). With incremental updates the last Catalog and the
  last definition of the referenced object win. Packets of pages, images or forms are ignored, with a warning
  when they disagree. If no Catalog is visible (for example inside a compressed object stream), every packet
  is considered and the last one wins, except that a later packet never lifts an earlier `tdm:reservation` 1.
  A packet of an object that a later incremental update redefines (same object number, ISO 32000-1 7.5.6)
  is stale and ignored; a later packet without any reservation is reported as a warning.
  The fetcher and the Scrapy middleware treat a response as EPUB/PDF by its Content-Type (or a generic type
  plus a `.pdf`/`.epub` path); content is sniffed only for a generic or missing type and only when the body
  starts with `%PDF-`, so an HTML page that mentions a PDF header is never read as a PDF.
  XML that declares entities is rejected in any encoding (UTF-8, UTF-16, ...).
- **TDM Policy.** Only the policy of the TDMRep layer that applies is fetched. Relative `tdm-policy`
  references are resolved against the page URL. ODRL keys (`uid`, `profile`, `assigner`, `permission`,
  `action`, `target`, `duty`, `constraint` and the constraint operands) are accepted as plain names, `odrl:`
  compact IRIs or full IRIs. A JSON-LD array of one value (`"action": ["compensate"]`) is unwrapped; of
  several values the first is used, with a warning. Section 7.1.5.2 says the `obtainConsent` duty is added "to the Policy" while its
  examples put it in the permission; a policy-level `duty` is applied to every permission.
- **Tolerant parsing.** The parser accepts a UTF-8 BOM, CR/LF/CRLF line endings, spaces around
  keys, the common `disallow` misspellings, user-agent values with `/version` suffixes, a
  `tdmrep.json` holding a single object instead of an array, and `"1"` as a string. A robots.txt
  larger than 500 KiB is truncated (RFC 9309 2.5). A robots.txt that looks like HTML gets a warning.
- **HTML `<meta>`.** TDMRep `<meta>` elements are found with a small subset of the
  [WHATWG HTML tokenizer](https://html.spec.whatwg.org/multipage/parsing.html#tokenization), not
  `html.parser`: comments (also `--!>`, `<!-->`), doctypes, end tags and the content of `script`, `style`,
  `title`, `textarea`, `xmp`, `iframe`, `noembed` and `noframes` are skipped; a tag cut off by the end of
  input is dropped; of duplicate attributes the first wins; character references in values are decoded.
  Cases: [`testdata/html_meta.json`](testdata/html_meta.json).
- **Hostile input.** Matching and scanning run in about linear time: robots.txt and `tdmrep.json`
  patterns use a greedy wildcard matcher instead of a backtracking regex, PDF XMP packets and HTML tags
  are scanned without rescanning. Without a visible Catalog at most the last 256 XMP packets of a PDF are
  considered (with a warning).

## Limitations

- These are drafts. Labels and syntax will change, so pin a version and watch the CHANGELOG.
- TDM Policies are parsed, validated and summarised, but not *evaluated* against your use: whether
  you can satisfy a duty such as `obtainConsent`, or fall under a constraint such as the STM extension
  `stm:eu-dsm-article3`, is for you to decide. Constraints outside the TDMRep profile are shown verbatim.
- PDF metadata: uncompressed XMP packets and `FlateDecode` metadata streams are read. Other filters,
  encrypted metadata and object streams that hide the metadata dictionary are reported or missed.
  EPUB: only the Package Document metadata is read (the spec defines no per-resource values).
- No `X-Robots-Tag`, `<meta name="robots">`, `noai` meta tags, `ai.txt`, or licensing
  directives (e.g. `License:` lines seen in the wild) are evaluated. Unknown keys are reported as warnings.
- The Scrapy middleware fetches site files with blocking I/O (once per origin).
- Redirects are followed up to five hops per request by default, including for `robots.txt`,
  in line with [RFC 9309 Section 2.3.1.2](https://www.rfc-editor.org/rfc/rfc9309.html#section-2.3.1.2).
  Set `Fetcher(max_redirects=10)` for longer chains, or `max_redirects=0` to disable redirects.
  Every hop counts, including revisited URLs. Exhausting the limit returns the last redirect's
  HTTP status as a fetch error; `robots.txt` retains the conservative `unreachable` (disallow)
  behavior. The same limit applies to resource and policy fetches.
- This does not tell you what the law requires.

## Tested against

The unit tests, seeded fuzz tests (random and mutated input must never crash a parser; 400 rounds by default, set `AIPREF_FUZZ_ROUNDS` / `AIPREF_FUZZ_SEED` for a longer run), hostile-input tests (each pathological input must finish within seconds; see `tests/test_robustness.py`) and 143 shared vector checks in [`testdata/`](testdata/) pass on Linux and Windows
(Python 3.10 and 3.13). Many vectors come straight from spec examples (attach-05 Figure 2, vocab-08
Sections 6 and 6.5, RFC 9309 Figures 2 to 4, and TDMRep Examples 1 and 2).

**Real-world survey, 2026-12-10.** I fetched the robots.txt and `/.well-known/tdmrep.json` of 42
well-known sites: 24 news sites, 8 publishers and 10 platforms/reference sites. That was one request
for each file per site, sent sequentially with a generic UA (`scripts/realworld_check.py`, raw data
in [`realworld/results.json`](realworld/results.json)).

| Signal | Sites |
|--------|-------|
| robots.txt parsed (2xx) | 39 / 42 |
| robots.txt 4xx (treated as "unavailable"): sciencedirect 403, stackoverflow 418, gettyimages 403 | 3 |
| `Content-Usage` (IETF aipref) in robots.txt | **0** |
| `Content-Signal` (Cloudflare) in robots.txt: corriere.it, theatlantic.com, cloudflare.com | 3 |
| valid `tdmrep.json`: lefigaro.fr, nature.com, link.springer.com, onlinelibrary.wiley.com, tandfonline.com, cambridge.org | 6 |
| `tdmrep.json` answered 200 but was not JSON (lemonde.fr) | 1 |
| robots.txt served as an HTML/JS page (nature.com, link.springer.com) | 2 |
| robots.txt with an unknown `License:` key (theguardian.com, medium.com) | 2 |

Parse failures: there were no Content-Usage or Content-Signal parse errors. The failures were the
1 invalid tdmrep.json and the 2 HTML pages served as robots.txt. RFC 9309 parses both into "no
rules", so the tool now warns about them.

Decisions for `train-ai` at `/` (robots.txt + tdmrep.json only, no page fetched):

| Product token | disallowed | unspecified |
|---------------|-----------:|------------:|
| `*` (generic bot) | 12 | 30 |
| GPTBot | 22 | 20 |
| Google-Extended | 23 | 19 |
| PerplexityBot | 28 | 14 |
| CCBot | 32 | 10 |
| ClaudeBot | 33 | 9 |

No site explicitly *allowed* AI training. In practice, opt-outs are still mostly expressed by
blocking AI crawler tokens with `Disallow`. Content-Signal and TDMRep are each used by a few
sites, and the IETF `Content-Usage` rule had not appeared on any of the surveyed sites yet.

**EPUB, PDF and TDM Policy check, 2026-12-10** (v0.3.0, generic UA, one request per file):

| Input | Result |
|-------|--------|
| TDM Policy of Springer Nature (referenced by nature.com and link.springer.com `tdmrep.json`) | parsed: 2 permissions `tdm:mine`, each with duty `obtainConsent` and constraint `purpose eq` / `neq stm:eu-dsm-article3`; 3 warnings (`@context` lacks `tdmrep.jsonld`, 2 constraints outside the profile) |
| TDM Policy of cambridge.org (referenced by its HTML `<meta>`) | parsed: same structure as Springer Nature, same 3 warnings |
| cambridge.org policy URL named in its `tdmrep.json` | HTTP 403 bot challenge for a non-browser client, reported as "invalid policy" |
| PDF from nature.com (1.2 MB, 6 XMP packets) | 0 `tdm:` properties |
| PDF from arxiv.org (3.7 MB) and an EPUB 3 from gutenberg.org (440 KB) | no TDMRep metadata, no parse warnings |
| PDFs on nature.com / link.springer.com fetched by the tool itself | an HTML bot-protection page (3 KB) instead of the PDF, so the `tdmrep.json` decision stands |

Both publisher policies use `odrl:leftOperand` / `odrl:rightOperand` compact keys; the parser accepts
them and `testdata/tdm_policy.json` covers that shape. No real-world EPUB or PDF with
embedded TDMRep metadata was found in this small sample; the EPUB/PDF code is tested against files built
from TDMRep Examples 6 to 8 (`testdata/documents/`).

## Development

```bash
python -m venv .venv && .venv/bin/pip install -e ".[dev,scrapy]"   # Windows: .venv\Scripts\pip
ruff check . && ruff format --check . && pytest
```

See [CONTRIBUTING.md](CONTRIBUTING.md). Licence: [MIT](LICENSE).
