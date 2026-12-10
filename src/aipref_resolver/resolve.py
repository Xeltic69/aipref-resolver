"""Combine all signals into one decision for (url, user agent, purpose).

Precedence, in order (see README "Precedence"):

1. **Acquisition gate.** If robots.txt (RFC 9309) does not let the product
   token fetch the URL, every purpose is ``disallowed``. Usage preferences do
   not apply to URLs that cannot be crawled (attach-05 Section 3.1).
2. **Most specific within a source.** robots.txt: the group for the product
   token beats ``*``; among Content-Usage / Content-Signal rules the longest
   matching path wins, equal-length rules are combined most-restrictively.
   TDMRep: tdmrep.json < ``tdm-reservation`` header < HTML ``<meta>`` <
   EPUB/PDF metadata (later layers supersede, TDMRep Section 6.7).
3. **Most restrictive across sources** (vocab-08 Section 5.1): any
   ``disallowed`` wins, else any ``allowed``, else ``unspecified``.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, replace

from .robots import RobotsStatus, RobotsTxt
from .tdmdoc import TdmDocument
from .tdmpolicy import TdmPolicy
from .tdmrep import TdmRepFile, TdmValue, tdm_from_headers, tdm_from_html
from .vocab import Pref, Purpose, combine, parse_usage_statement

__all__ = [
    "Signals",
    "Signal",
    "Decision",
    "resolve",
    "explain",
    "normalize_headers",
    "tdm_policy_urls",
    "DEFAULT_TDM_PURPOSES",
]

#: Purposes a TDMRep reservation applies to (documented assumption).
DEFAULT_TDM_PURPOSES = frozenset({Purpose.TRAIN_AI, Purpose.AI_USE})

HeaderInput = Mapping[str, str] | Iterable[tuple[str, str]]


def normalize_headers(headers: HeaderInput | None) -> dict[str, str]:
    """Lower-case header names and join repeated fields with ``", "`` (RFC 9110 5.3)."""
    out: dict[str, str] = {}
    if headers is None:
        return out
    items = headers.items() if isinstance(headers, Mapping) else headers
    for name, value in items:
        key = name.strip().lower()
        out[key] = f"{out[key]}, {value}" if key in out else str(value)
    return out


@dataclass
class Signals:
    """Everything known about one URL. All fields are optional."""

    robots: RobotsTxt | None = None
    tdmrep: TdmRepFile | None = None
    headers: HeaderInput | None = None
    html: str | None = None
    #: TDMRep metadata of an EPUB or PDF resource (see :func:`aipref_resolver.tdmdoc.parse_document`).
    document: TdmDocument | None = None
    #: Parsed TDM Policies by URL (TDMRep Section 7); shown next to the signal, never change the decision.
    policies: dict[str, TdmPolicy] = field(default_factory=dict)
    #: Notes from whoever gathered the signals (e.g. "resource fetch failed"); copied into the decision.
    warnings: list[str] = field(default_factory=list)


@dataclass
class Signal:
    """One signal found for the URL and its effect on the requested purpose."""

    source: str
    spec: str
    effect: Pref
    detail: str
    label: str | None = None

    def to_dict(self) -> dict[str, object]:
        return {
            "source": self.source,
            "spec": self.spec,
            "effect": self.effect.value,
            "label": self.label,
            "detail": self.detail,
        }


@dataclass
class Decision:
    """Result of :func:`resolve`."""

    url: str
    user_agent: str
    purpose: Purpose
    decision: Pref
    rule: str
    reason: str
    signals: list[Signal] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def allowed(self) -> bool:
        return self.decision is Pref.ALLOWED

    @property
    def disallowed(self) -> bool:
        return self.decision is Pref.DISALLOWED

    def to_dict(self) -> dict[str, object]:
        return {
            "url": self.url,
            "user_agent": self.user_agent,
            "purpose": self.purpose.value,
            "decision": self.decision.value,
            "rule": self.rule,
            "reason": self.reason,
            "signals": [s.to_dict() for s in self.signals],
            "warnings": list(self.warnings),
        }


_SPEC_ROBOTS = "RFC 9309"
_SPEC_CU_ROBOTS = "draft-ietf-aipref-attach-05 s3 / draft-ietf-aipref-vocab-08"
_SPEC_CU_HTTP = "draft-ietf-aipref-attach-05 s2 / draft-ietf-aipref-vocab-08"
_SPEC_CS = "Cloudflare Content Signals Policy (contentsignals.org)"
_SPEC_TDM = "W3C TDMRep CG Final Report 2024-05-10"
_SPEC_X_ROBOTS_TAG = "Google Search Central X-Robots-Tag documentation"


def _tdm_chain(url: str, signals: Signals, headers: dict[str, str]) -> tuple[TdmValue | None, list[TdmValue]]:
    """Apply TDMRep Section 6.7: each present, valid layer supersedes the previous."""
    layers: list[TdmValue] = []
    if signals.tdmrep is not None:
        v = signals.tdmrep.lookup(url)
        if v is not None:
            layers.append(v)
    hv = tdm_from_headers(headers)
    if hv is not None:
        layers.append(hv)
    if signals.html is not None:
        mv = tdm_from_html(signals.html)
        if mv is not None:
            layers.append(mv)
    if signals.document is not None and signals.document.value is not None:
        layers.append(signals.document.value)
    effective: TdmValue | None = None
    for layer in layers:
        if layer.reservation is not None:  # invalid values count as absent
            effective = layer
    return effective, layers


def resolve(
    url: str,
    user_agent: str,
    purpose: Purpose | str,
    signals: Signals,
    *,
    legacy_vocab: bool = True,
    tdm_purposes: Iterable[Purpose] = DEFAULT_TDM_PURPOSES,
) -> Decision:
    """Decide whether ``user_agent`` may use ``url`` for ``purpose``.

    ``user_agent`` is the robots.txt product token (e.g. ``"MyBot"``).
    Pure function: performs no network access.
    """
    purpose = Purpose.parse(purpose)
    tdm_set = frozenset(Purpose.parse(p) for p in tdm_purposes)
    headers = normalize_headers(signals.headers)
    found: list[Signal] = []
    warnings: list[str] = list(signals.warnings)

    # 1. robots.txt acquisition gate -------------------------------------------
    robots = signals.robots
    crawl_ok: bool | None = None
    if robots is not None:
        warnings += robots.warnings
        cr = robots.crawl(url, user_agent)
        crawl_ok = cr.allowed
        groups = ", ".join(cr.groups) if cr.groups else "-"
        found.append(
            Signal(
                "robots.txt allow/disallow",
                _SPEC_ROBOTS,
                Pref.ALLOWED if cr.allowed else Pref.DISALLOWED,
                f"{cr.reason} (group: {groups})" + (f" [line {cr.rule.line}]" if cr.rule else ""),
                "crawl",
            )
        )
    # X-Robots-Tag is shown as published, including any crawler qualifiers.
    # It is outside the attach-05 / vocab-08 permission decision.
    if (robots_tag := headers.get("x-robots-tag")) is not None:
        found.append(
            Signal("HTTP X-Robots-Tag header", _SPEC_X_ROBOTS_TAG, Pref.UNSPECIFIED, robots_tag.strip())
        )
    if crawl_ok is False:
        return Decision(
            url,
            user_agent,
            purpose,
            Pref.DISALLOWED,
            "crawl-disallowed",
            "robots.txt does not permit fetching this URL; usage preferences do not apply",
            found,
            warnings,
        )
    if purpose is Purpose.CRAWL:
        if crawl_ok is None:
            return Decision(
                url,
                user_agent,
                purpose,
                Pref.UNSPECIFIED,
                "no-signal",
                "no robots.txt information supplied",
                found,
                warnings,
            )
        return Decision(
            url,
            user_agent,
            purpose,
            Pref.ALLOWED,
            "crawl-allowed",
            "robots.txt permits fetching this URL",
            found,
            warnings,
        )

    # 2. per-source preferences -------------------------------------------------
    if robots is not None and robots.status is RobotsStatus.PARSED:
        for kind, spec, name in (
            ("content-usage", _SPEC_CU_ROBOTS, "robots.txt Content-Usage"),
            ("content-signal", _SPEC_CS, "robots.txt Content-Signal"),
        ):
            match = robots.preference_rules(url, user_agent, kind)
            for rule in match.rules:
                pref, label = rule.preference(purpose, legacy_vocab)
                path = rule.pattern.raw or "(all paths)"
                found.append(
                    Signal(
                        name,
                        spec,
                        pref,
                        f"line {rule.line}, path {path}, group {', '.join(match.groups)}: {rule.value.raw}",
                        label,
                    )
                )

    cu_header = headers.get("content-usage")
    if cu_header is not None:
        stmt = parse_usage_statement(cu_header)
        if stmt.error:
            warnings.append(f"Content-Usage header parse error: {stmt.error}")
        pref, label = stmt.preference(purpose, legacy_vocab)
        found.append(Signal("HTTP Content-Usage header", _SPEC_CU_HTTP, pref, cu_header.strip(), label))

    tdm_effective, tdm_layers = _tdm_chain(url, signals, headers)
    if signals.tdmrep is not None:
        warnings += signals.tdmrep.warnings
        if signals.tdmrep.error:
            warnings.append(f"tdmrep.json: {signals.tdmrep.error}")
    if signals.document is not None:
        warnings += [f"{signals.document.format or 'document'}: {m}" for m in signals.document.warnings]
    for layer in tdm_layers:
        applies = purpose in tdm_set and layer is tdm_effective
        if applies and layer.reservation == 1:
            eff = Pref.DISALLOWED
        elif applies and layer.reservation == 0:
            eff = Pref.ALLOWED
        else:
            eff = Pref.UNSPECIFIED
        note = layer.detail
        if layer.policy:
            note += f"; tdm-policy {layer.policy}"
            pol = signals.policies.get(layer.policy)
            if pol is not None and layer is tdm_effective:
                note += f" ({pol.summary()})"
                warnings += [f"tdm-policy {layer.policy}: {m}" for m in pol.warnings]
        if layer is not tdm_effective and layer.reservation is not None:
            note += " (superseded)"
        elif purpose not in tdm_set:
            note += f" (TDMRep not mapped to purpose {purpose.value})"
        found.append(Signal(f"TDMRep {layer.source}", _SPEC_TDM, eff, note, "tdm-reservation"))

    # 3. combine most-restrictively ----------------------------------------------
    prefs = [s.effect for s in found if s.label != "crawl"]
    result = combine(prefs)
    if result is Pref.DISALLOWED:
        srcs = sorted({s.source for s in found if s.effect is Pref.DISALLOWED and s.label != "crawl"})
        rule, reason = "most-restrictive", f"disallowed by: {', '.join(srcs)}"
    elif result is Pref.ALLOWED:
        srcs = sorted({s.source for s in found if s.effect is Pref.ALLOWED and s.label != "crawl"})
        rule, reason = "allowed-no-objection", f"allowed by: {', '.join(srcs)}; no source disallows"
    else:
        rule, reason = "no-signal", f"no signal expresses a preference for {purpose.value}"
    return Decision(url, user_agent, purpose, result, rule, reason, found, warnings)


def tdm_policy_urls(url: str, signals: Signals) -> list[str]:
    """Return the ``tdm-policy`` URL of the effective TDMRep layer (empty if none).

    Use it to decide which policy to fetch into :attr:`Signals.policies`.
    """
    effective, _ = _tdm_chain(url, signals, normalize_headers(signals.headers))
    return [effective.policy] if effective is not None and effective.policy else []


def explain(url: str, user_agent: str, signals: Signals, **kwargs: object) -> dict[str, object]:
    """Resolve every purpose and dump all raw signal sources (for humans/debugging)."""
    hdrs = normalize_headers(signals.headers)
    normalized = replace(signals, headers=hdrs) if signals.headers is not None else signals
    decisions = {
        p.value: resolve(url, user_agent, p, normalized, **kwargs).to_dict()  # type: ignore[arg-type]
        for p in Purpose
    }
    raw: dict[str, object] = {}
    if signals.robots is not None:
        raw["robots.txt"] = signals.robots.to_dict()
    if signals.tdmrep is not None:
        raw["tdmrep.json"] = signals.tdmrep.to_dict()
    rel = {
        k: v
        for k, v in hdrs.items()
        if k in ("content-usage", "tdm-reservation", "tdm-policy", "x-robots-tag")
    }
    if signals.headers is not None:
        raw["headers"] = rel
    if signals.html is not None:
        mv = tdm_from_html(signals.html)
        raw["html"] = mv.to_dict() if mv else {}
    if signals.document is not None:
        raw["document"] = signals.document.to_dict()
    if signals.policies:
        raw["tdm-policy"] = {u: p.to_dict() for u, p in signals.policies.items()}
    return {"url": url, "user_agent": user_agent, "decisions": decisions, "sources": raw}
