"""Canonical entities over the mention nodes, matched by rule.

Entity extraction mints one ``entity`` node per (source, spelling):
``entity:<kb>:<source>:<slug>``. So one company, product or system is a node
per source that names it, and per way of writing it -- ``ServicePrincipal``
and ``Service Principal``, ``The Terraform`` and ``Terraform``, ``APIs`` and
``API`` -- and nothing says they are one thing.

This adds that, without touching a mention node or its id: each mention gets
one ``refers_to`` edge to a ``canonical_entity`` node, and the canonical node
is the registry entry. Matching is deterministic (rule 1) and conservative,
strongest signal first:

1. an id an extension stamped on the mention (``company_id``: GTM's catalog);
2. an email address (the mention's ``email``, or a label that is one);
3. a web domain (``domain``/``url``, or a label that is one);
4. the normalized name: NFKC, CamelCase split, case folded, punctuation and
   spacing dropped, a leading article or preposition dropped, a trailing
   legal suffix (Inc, Corp, GmbH ...) dropped, an acronym's plural
   (``APIs``) made singular, dotted initials closed up (``J.P.``), and the
   last word of a name of several words made singular (``Logic Apps``). A
   one-word name keeps its number (``Window`` is not ``Windows``), and one
   word in capitals keeps its case (``CHECK`` is a keyword or a heading,
   ``Check`` a word).

Extensions may contribute **seeds** (`Extension.entity_seeds`): a known
entity with its names, domains and emails, so a mention spelled like a
catalog company's name or domain joins the company's entry. A name two seeds
share is ambiguous and joins neither.

Canonical nodes are bookkeeping, not content: their search text is empty
(`graph.simple.UNSEARCHED_NODE_TYPES`) and ``refers_to`` is never ranked
(`graph.provenance.UNRANKED_EDGE_TYPES`), so retrieval is unchanged. A
canonical entity is named by the best spelling among everything that refers
to it now (`settle`), and removed once nothing does: when its last mention is
retracted by a sync that runs this pass, or by the next full one. A read of
one in between finds no mention and answers 404.
"""

from __future__ import annotations

import hashlib
import re
import unicodedata
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from pheasant.graph.enrichment import _node_id, _slug_part
from pheasant.graph.provenance import REFERS_TO

CANONICAL_TYPE = "canonical_entity"
MENTION_TYPE = "entity"
PASS_NAME = "entity_registry"
#: Recorded per source once every one of its mentions has been linked. A
#: source indexed before the registry existed (or under an older revision)
#: links all of its mentions on its next sync, of any mode, then only what
#: each commit changes. "2": a pass that linked without indexing anything
#: recorded "1" and never saved what it drew, so no "1" can be trusted.
#: "3" removes old name-only links when multiple seeds claim the same alias.
REVISION = "3"

#: Dropped from the front of a name: they are how a sentence led into it.
LEADING_WORDS = frozenset(
    {
        "the", "a", "an", "in", "on", "at", "for", "to", "from", "with", "by", "of",
        "each", "every", "this", "that", "these", "those", "our", "your", "their",
        "its", "my", "via", "per",
    }
)  # fmt: skip
#: Dropped from the end of an organization's name.
LEGAL_SUFFIXES = frozenset(
    {
        "inc", "incorporated", "corp", "corporation", "llc", "ltd", "limited", "co",
        "plc", "gmbh", "ag", "sa", "nv", "bv", "llp", "lp", "pty", "srl", "spa",
    }
)  # fmt: skip

#: A run of letters or digits in any script, or of ``&``, ``+``, ``#`` (AT&T, C++).
_TOKEN = re.compile(r"(?:[^\W_]|[&+#])+")
_EMAIL = re.compile(r"^[A-Za-z0-9._%+-]+@([A-Za-z0-9-]+\.)+[A-Za-z]{2,}$")
_DOMAIN = re.compile(
    r"^(?:[a-z][a-z0-9+.-]*://)?(?:www\.)?((?:[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.)+[a-z]{2,})(?:[:/?#].*)?$",
    re.IGNORECASE,
)


def name_key(label: str) -> str | None:
    """The spelling-independent key of a name, or None for a name with none."""

    text = unicodedata.normalize("NFKC", str(label or "")).strip()
    if not text:
        return None
    text = re.sub(r"[’']s\b", "", text)  # possessive
    text = re.sub(r"\b([A-Z]{2,})s\b", r"\1", text)  # APIs -> API
    text = re.sub(
        r"\b(?:[A-Za-z]\.){2,}", lambda m: m.group(0).replace(".", ""), text
    )  # J.P. -> JP, S.A. -> SA
    raw = _TOKEN.findall(text)
    while raw and raw[0].casefold() in LEADING_WORDS:
        raw.pop(0)
    while len(raw) > 1 and raw[-1].casefold() in LEGAL_SUFFIXES:
        raw.pop()
    if not raw:
        return None
    if len(raw) == 1 and raw[0].isupper():
        # One word in capitals is an acronym, a keyword or a heading: CHECK
        # is not Check, and an acronym is spelled in capitals everywhere.
        return "^" + raw[0] if len(raw[0]) >= 2 else None
    spaced = " ".join(raw)
    spaced = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", spaced)  # ServicePrincipal
    spaced = re.sub(r"(?<=[A-Z])(?=[A-Z][a-z])", " ", spaced)  # HTTPServer
    words = _TOKEN.findall(spaced.casefold())
    if len(words) > 1 and not raw[-1].isupper():
        # A name of several words names one thing in either number: Logic
        # Apps, LogicApp. One word does not: Windows is not a window.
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
    """``microsoft.com`` from a URL, a bare host or ``www.`` form; else None."""

    text = str(value or "").strip()
    if not text or " " in text or "@" in text:
        return None
    match = _DOMAIN.match(text)
    return match.group(1).casefold() if match else None


def email_key(value: Any) -> str | None:
    text = str(value or "").strip()
    return text.casefold() if _EMAIL.match(text) else None


def display_label(label: str) -> str:
    """A spelling without the words a sentence led into it with: ``The Kestrel
    Gateway`` reads ``Kestrel Gateway``."""

    words = str(label or "").split()
    while len(words) > 1 and words[0].casefold() in LEADING_WORDS:
        words.pop(0)
    return " ".join(words)


def label_rank(label: str) -> tuple:
    """Which of two spellings names an entity better: smaller wins.

    Total, so the canonical label does not depend on which source synced
    first: not shouted, written as words rather than run together
    (``Kestrel Gateway`` before ``KestrelGateway``), shortest, then
    alphabetical.
    """

    text = str(label)
    shouted = text.isupper() and len(text) > 3
    joined = " " not in text and bool(re.search(r"[a-z][A-Z]", text))
    return (shouted, joined, len(text), text.casefold(), text)


def best_label(labels: Iterable[str]) -> str | None:
    found = {display_label(label) for label in labels if label and display_label(label)}
    return min(found, key=label_rank) if found else None


@dataclass
class Seeds:
    """Known entities from extensions, indexed by each way of naming them."""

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
        # Two seeds sharing an alias: it identifies neither.
        index[alias] = key if held == key else None


@dataclass(frozen=True)
class Match:
    key: str  #: the canonical key, e.g. ``name:serviceprincipal``
    signal: str  #: company_id | email | domain | name | seed:<signal>
    seed_label: str | None = None


def resolve(
    label: str, attrs: Mapping[str, Any] | None = None, seeds: Seeds | None = None
) -> Match | None:
    """The canonical key a mention belongs to, strongest signal first."""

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
    """The canonical node's id: readable, and one per key.

    Node ids slug their parts (lowercase, anything else a dash), which is not
    one-to-one on keys: ``c++`` and ``c#``, ``^CHECK`` and ``check``, would
    share an id. A value the slug would change carries a digest of itself.
    """

    kind, _, value = key.partition(":")
    part = _slug_part(value)
    if part != value:
        part = f"{part}-{hashlib.sha256(value.encode('utf-8')).hexdigest()[:10]}"
    return _node_id(CANONICAL_TYPE, kb_id, kind, part)


def _mentions(graph: Any, source_name: str, artifact_ids: Iterable[str] | None) -> dict[str, dict]:
    """The source's mention nodes: every one, or those its changed artifacts name."""

    if artifact_ids is None:
        typed = getattr(graph, "typed_nodes", None)
        # The row working set reads one type off the rows; the resident graph
        # holds every node already, so a snapshot of it is the read (other lanes
        # write the same graph, so never its live mapping).
        everything = typed({MENTION_TYPE}) if callable(typed) else graph.nodes(data=True)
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
) -> dict[str, int]:
    """Give each of ``source_name``'s mentions its ``refers_to`` edge.

    ``artifact_ids`` None reads every mention of the source (a full sync);
    otherwise only those the changed artifacts name. Idempotent: an
    unchanged mention re-asserts an unchanged edge, which writes nothing.
    Every canonical entity the pass touched is then settled: its label read
    again off everything that refers to it, or removed when nothing does.
    """

    graph = builder.graph
    linked = moved = 0
    touched: set[str] = set(getattr(builder, "_canonical_candidates", ()) or ())
    builder._canonical_candidates = set()
    if artifact_ids is None:
        # A full pass rebuilt the source's mentions: any canonical entity may
        # have lost its last one, or the spelling it was named by.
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
    """Read what the loop below asks of the row working set in a few batched
    statements, not three per mention: 1,612 statements for one full sync's
    pass, about 50 s at the hosted region's round trips, under the commit mutex."""

    if not callable(getattr(graph, "prefetch_pairs", None)):
        return  # the resident graph holds it all already
    mentions = sorted(matches)
    targets = {
        node: canonical_id(kb_id, match.key)
        for node, (_label, match) in matches.items()
        if match is not None
    }
    for start in range(0, len(mentions), 1_000):
        graph.out_edges_batch(mentions[start : start + 1_000])
    graph.prefetch_nodes(sorted(set(targets.values())))
    graph.prefetch_pairs(targets.items())


def _canonicals(graph: Any) -> set[str]:
    typed = getattr(graph, "typed_nodes", None)
    everything = typed({CANONICAL_TYPE}) if callable(typed) else graph.nodes(data=True)
    return {str(node) for node, attrs in everything if attrs.get("type") == CANONICAL_TYPE}


def note_removed(builder: Any, node_ids: Iterable[str]) -> None:
    """Remember the canonical entities ``node_ids`` (about to go) refer to."""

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
    """Name each canonical entity among ``candidates`` by its referrers' best
    spelling, and remove the ones nothing refers to. Returns how many went.

    The label is a function of what refers to the entity now, never of the
    order sources were synced in, so an incremental sync names it exactly as
    a full one would. A seeded entity keeps its seed's name.
    """

    graph = builder.graph
    candidates = sorted({str(c) for c in candidates})
    if callable(getattr(graph, "prefetch_nodes", None)):
        graph.prefetch_nodes(candidates)  # one read, not one per candidate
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
    """Whether ``source_name`` has mentions this revision never linked."""

    return state.get_fingerprint(linked_scope(kb_id, source_name)) != REVISION


def seeds_for(state: Any, kb_id: str) -> Seeds:
    """Every installed extension's seeds for ``kb_id``; a failing one is skipped."""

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
