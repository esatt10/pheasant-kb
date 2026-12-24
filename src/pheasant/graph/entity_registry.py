from __future__ import annotations

import hashlib
import re
import unicodedata
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from pheasant.graph.enrichment import _node_id, _slug_part
from pheasant.graph.provenance import REFERS_TO
from pheasant.telemetry.sync_trace import beat

CANONICAL_TYPE = "canonical_entity"
MENTION_TYPE = "entity"
PASS_NAME = "entity_registry"
REVISION = "3"

LEADING_WORDS = frozenset(
    {
        "the", "a", "an", "in", "on", "at", "for", "to", "from", "with", "by", "of",
        "each", "every", "this", "that", "these", "those", "our", "your", "their",
        "its", "my", "via", "per",
    }
)  # fmt: skip
LEGAL_SUFFIXES = frozenset(
    {
        "inc", "incorporated", "corp", "corporation", "llc", "ltd", "limited", "co",
        "plc", "gmbh", "ag", "sa", "nv", "bv", "llp", "lp", "pty", "srl", "spa",
    }
)  # fmt: skip

_TOKEN = re.compile(r"(?:[^\W_]|[&+#])+")
_EMAIL = re.compile(r"^[A-Za-z0-9._%+-]+@([A-Za-z0-9-]+\.)+[A-Za-z]{2,}$")
_DOMAIN = re.compile(
    r"^(?:[a-z][a-z0-9+.-]*://)?(?:www\.)?((?:[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.)+[a-z]{2,})(?:[:/?#].*)?$",
    re.IGNORECASE,
)


def name_key(label: str) -> str | None:
    text = unicodedata.normalize("NFKC", str(label or "")).strip()
    if not text:
        return None
    text = re.sub(r"[’']s\b", "", text)
    text = re.sub(r"\b([A-Z]{2,})s\b", r"\1", text)
    text = re.sub(r"\b(?:[A-Za-z]\.){2,}", lambda m: m.group(0).replace(".", ""), text)
    raw = _TOKEN.findall(text)
    while raw and raw[0].casefold() in LEADING_WORDS:
        raw.pop(0)
    while len(raw) > 1 and raw[-1].casefold() in LEGAL_SUFFIXES:
        raw.pop()
    if not raw:
        return None
    if len(raw) == 1 and raw[0].isupper():
        return "^" + raw[0] if len(raw[0]) >= 2 else None
    spaced = " ".join(raw)
    spaced = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", spaced)
    spaced = re.sub(r"(?<=[A-Z])(?=[A-Z][a-z])", " ", spaced)
    words = _TOKEN.findall(spaced.casefold())
    if len(words) > 1 and not raw[-1].isupper():
        words[-1] = _singular(words[-1])
    key = "".join(words)
    return key if len(key) >= 2 else None


def _singular(word: str) -> str:
    if len(word) <= 3 or not word.endswith("s") or word.endswith(("ss", "us", "is")):
        return word
    if word.endswith("ies") and len(word) > 4:
        return word[:-3] + "y"
    if word.endswith(("sses", "xes", "ches", "shes", "zes")):
        return word[:-2]
    return word[:-1]


def domain_key(value: Any) -> str | None:
    text = str(value or "").strip()
    if not text or " " in text or "@" in text:
        return None
    match = _DOMAIN.match(text)
    return match.group(1).casefold() if match else None


def email_key(value: Any) -> str | None:
    text = str(value or "").strip()
    return text.casefold() if _EMAIL.match(text) else None


def display_label(label: str) -> str:
    words = str(label or "").split()
    while len(words) > 1 and words[0].casefold() in LEADING_WORDS:
        words.pop(0)
    return " ".join(words)


def label_rank(label: str) -> tuple:
    text = str(label)
    shouted = text.isupper() and len(text) > 3
    joined = " " not in text and bool(re.search(r"[a-z][A-Z]", text))
    return (shouted, joined, len(text), text.casefold(), text)


def best_label(labels: Iterable[str]) -> str | None:
    found = {display_label(label) for label in labels if label and display_label(label)}
    return min(found, key=label_rank) if found else None


@dataclass
class Seeds:
    labels: dict[str, str] = field(default_factory=dict)
    names: dict[str, str | None] = field(default_factory=dict)
    domains: dict[str, str | None] = field(default_factory=dict)
    emails: dict[str, str | None] = field(default_factory=dict)

    @classmethod
    def from_entries(cls, entries: Iterable[Mapping[str, Any]]) -> Seeds:
        seeds = cls()
        for entry in entries:
            ident = str(entry.get("id") or "").strip()
            if not ident:
                continue
            key = f"seed:{ident}"
            names = [str(n) for n in entry.get("names") or () if n]
            seeds.labels[key] = str(entry.get("label") or (names[0] if names else ident))
            for name in names:
                seeds._claim(seeds.names, name_key(name), key)
            for domain in entry.get("domains") or ():
                seeds._claim(seeds.domains, domain_key(domain), key)
            for email in entry.get("emails") or ():
                seeds._claim(seeds.emails, email_key(email), key)
        return seeds

    @staticmethod
    def _claim(index: dict[str, str | None], alias: str | None, key: str) -> None:
        if not alias:
            return
        held = index.get(alias, key)
        index[alias] = key if held == key else None


@dataclass(frozen=True)
class Match:
    key: str
    signal: str
    seed_label: str | None = None


def resolve(
    label: str, attrs: Mapping[str, Any] | None = None, seeds: Seeds | None = None
) -> Match | None:
    attrs = attrs or {}
    seeds = seeds or Seeds()
    company = str(attrs.get("company_id") or "").strip()
    if company:
        return Match(f"company:{company.casefold()}", "company_id")
    email = email_key(attrs.get("email")) or email_key(label)
    if email:
        seed = seeds.emails.get(email)
        if seed is None and email in seeds.emails:
            return None
        if seed:
            return Match(seed, "seed:email", seeds.labels.get(seed))
        return Match(f"email:{email}", "email")
    domain = (
        domain_key(attrs.get("domain"))
        or domain_key(attrs.get("url"))
        or (domain_key(label) if "." in str(label) else None)
    )
    if domain:
        seed = seeds.domains.get(domain)
        if seed is None and domain in seeds.domains:
            return None
        if seed:
            return Match(seed, "seed:domain", seeds.labels.get(seed))
        return Match(f"domain:{domain}", "domain")
    key = name_key(label)
    if not key:
        return None
    seed = seeds.names.get(key)
    if seed is None and key in seeds.names:
        return None
    if seed:
        return Match(seed, "seed:name", seeds.labels.get(seed))
    return Match(f"name:{key}", "name")


def canonical_id(kb_id: str, key: str) -> str:
    kind, _, value = key.partition(":")
    part = _slug_part(value)
    if part != value:
        part = f"{part}-{hashlib.sha256(value.encode('utf-8')).hexdigest()[:10]}"
    return _node_id(CANONICAL_TYPE, kb_id, kind, part)


def _mentions(graph: Any, source_name: str, artifact_ids: Iterable[str] | None) -> dict[str, dict]:
    if artifact_ids is None:
        typed = getattr(graph, "typed_nodes", None)
        everything = (
            typed({MENTION_TYPE}, source_name) if callable(typed) else graph.nodes(data=True)
        )
        return {
            str(node): dict(attrs)
            for node, attrs in everything
            if attrs.get("type") == MENTION_TYPE and attrs.get("source_id") == source_name
        }
    targets: set[str] = set()
    for artifact in artifact_ids:
        if not graph.has_node(artifact):
            continue
        for _source, target, edges in graph.out_edges(artifact):
            values = edges.values() if hasattr(edges, "values") else edges
            if any(data.get("type") == "mentions" for data in values):
                targets.add(str(target))
    found: dict[str, dict] = {}
    for target in sorted(targets):
        if graph.has_node(target):
            attrs = dict(graph.nodes[target])
            if attrs.get("type") == MENTION_TYPE:
                found[target] = attrs
    return found


def link_source(
    builder: Any,
    source_name: str,
    *,
    artifact_ids: Iterable[str] | None = None,
    seeds: Seeds | None = None,
    sweep: bool = True,
) -> dict[str, int]:
    graph = builder.graph
    linked = moved = 0
    touched: set[str] = set(getattr(builder, "_canonical_candidates", ()) or ())
    builder._canonical_candidates = set()
    if artifact_ids is None and sweep:
        touched |= _canonicals(graph)
    matches = {
        node_id: (
            str(attrs.get("label") or ""),
            resolve(str(attrs.get("label") or ""), attrs, seeds),
        )
        for node_id, attrs in _mentions(graph, source_name, artifact_ids).items()
    }
    _warm(graph, builder.kb_id, matches)
    for node_id, (label, match) in matches.items():
        beat()
        target = canonical_id(builder.kb_id, match.key) if match else None
        for _source, old, edges in list(graph.out_edges(node_id)):
            values = edges.values() if hasattr(edges, "values") else edges
            if old != target and any(data.get("type") == REFERS_TO for data in values):
                graph.remove_edges_where(node_id, old, lambda data: data.get("type") == REFERS_TO)
                touched.add(str(old))
                moved += 1
        if match is None or target is None:
            continue
        if not graph.has_node(target):
            builder.upsert_node(
                target,
                CANONICAL_TYPE,
                match.seed_label or display_label(label),
                {"entity_key": match.key, "enrichment_pass": PASS_NAME},
            )
        builder.upsert_edge(
            node_id, target, REFERS_TO, {"signal": match.signal, "enrichment_pass": PASS_NAME}
        )
        touched.add(target)
        linked += 1
    return {"linked": linked, "moved": moved, "pruned": settle(builder, touched)}


def _warm(graph: Any, kb_id: str, matches: dict[str, tuple[str, Match | None]]) -> None:
    if not callable(getattr(graph, "prefetch_pairs", None)):
        return
    mentions = sorted(matches)
    targets = {
        node: canonical_id(kb_id, match.key)
        for node, (_label, match) in matches.items()
        if match is not None
    }
    for start in range(0, len(mentions), 1_000):
        graph.out_edges_batch(mentions[start : start + 1_000])
        beat()
    graph.prefetch_nodes(sorted(set(targets.values())))
    graph.prefetch_pairs(targets.items())


def _canonicals(graph: Any) -> set[str]:
    typed = getattr(graph, "typed_nodes", None)
    everything = typed({CANONICAL_TYPE}) if callable(typed) else graph.nodes(data=True)
    return {str(node) for node, attrs in everything if attrs.get("type") == CANONICAL_TYPE}


def note_removed(builder: Any, node_ids: Iterable[str]) -> None:
    graph = builder.graph
    found = getattr(builder, "_canonical_candidates", None)
    if found is None:
        found = builder._canonical_candidates = set()
    for node_id in node_ids:
        if not graph.has_node(node_id):
            continue
        for _source, target, edges in graph.out_edges(node_id):
            values = edges.values() if hasattr(edges, "values") else edges
            if any(data.get("type") == REFERS_TO for data in values):
                found.add(str(target))


def _referrers(graph: Any, targets: set[str]) -> dict[str, set[str]]:
    linked_sources = getattr(graph, "linked_sources", None)
    if callable(linked_sources):
        return {str(t): set(map(str, s)) for t, s in linked_sources(targets).items()}
    found: dict[str, set[str]] = {}
    for target, entries in graph.in_edges_batch(sorted(targets)).items():
        for source, _target, edges in entries:
            values = edges.values() if hasattr(edges, "values") else edges
            if any(data.get("type") == REFERS_TO for data in values):
                found.setdefault(str(target), set()).add(str(source))
    return found


def settle(builder: Any, candidates: Iterable[str]) -> int:
    graph = builder.graph
    candidates = sorted({str(c) for c in candidates})
    if callable(getattr(graph, "prefetch_nodes", None)):
        graph.prefetch_nodes(candidates)
    wanted = {c for c in candidates if graph.has_node(c)}
    if not wanted:
        return 0
    referrers = _referrers(graph, wanted)
    orphans = wanted - referrers.keys()
    if orphans:
        graph.remove_nodes_from(orphans)
    names = {mention for found in referrers.values() for mention in found}
    prefetch = getattr(graph, "prefetch_nodes", None)
    if callable(prefetch) and names:
        prefetch(sorted(names))
    for target in sorted(referrers):
        held = dict(graph.nodes[target])
        key = str(held.get("entity_key") or "")
        if key.startswith("seed:"):
            continue
        label = best_label(
            str(graph.nodes[m].get("label") or "") for m in referrers[target] if graph.has_node(m)
        )
        if label and label != held.get("label"):
            builder.upsert_node(
                target, CANONICAL_TYPE, label, {"entity_key": key, "enrichment_pass": PASS_NAME}
            )
    return len(orphans)


def linked_scope(kb_id: str, source_name: str) -> str:
    return f"entity-registry:{kb_id}:{source_name}"


def owes_whole(state: Any, kb_id: str, source_name: str) -> bool:
    return state.get_fingerprint(linked_scope(kb_id, source_name)) != REVISION


def seeds_for(state: Any, kb_id: str) -> Seeds:
    from pheasant.extensions import installed_extensions

    entries: list[Mapping[str, Any]] = []
    for extension in installed_extensions():
        hook = getattr(extension, "entity_seeds", None)
        if hook is None:
            continue
        try:
            entries.extend(hook(state, kb_id) or ())
        except Exception:  # noqa: BLE001 - seeds sharpen matching; names still match
            continue
    return Seeds.from_entries(entries)
