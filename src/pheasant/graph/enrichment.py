from __future__ import annotations

import ast
import hashlib
import re
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import urlparse

from pheasant.config.schema import SourceConfig
from pheasant.graph import boilerplate
from pheasant.graph.code_analysis import analyze as analyze_code
from pheasant.graph.code_imports import CODE_REFERENCE_TYPES, resolve_code_import
from pheasant.graph.media_links import image_links, strip_inline_media_data
from pheasant.graph.symbol_ids import unique_symbol_id
from pheasant.ingestion.content_types import ARTIFACT_TYPES
from pheasant.ingestion.pipeline import ParsedArtifact

ENRICHED_NODE_TYPES = {"symbol", "entity", "concept", "external_reference"}
ENRICHED_EDGE_TYPES = {
    "references",
    "embeds",
    "imports",
    "calls",
    "similar_to",
    "derived_from",
    "mentions",
}

MAX_ENRICHMENT_NODE_ID_LENGTH = 512

STOPWORDS = {
    "about",
    "after",
    "also",
    "and",
    "are",
    "but",
    "can",
    "for",
    "from",
    "has",
    "into",
    "its",
    "not",
    "the",
    "this",
    "with",
    "your",
}

SINGULARIZE_STOPLIST = frozenset(
    {
        "analysis",
        "axis",
        "basis",
        "bias",
        "bus",
        "canvas",
        "class",
        "css",
        "data",
        "dns",
        "focus",
        "gas",
        "https",
        "ies",
        "index",
        "ios",
        "is",
        "its",
        "less",
        "lens",
        "news",
        "os",
        "pass",
        "process",
        "series",
        "species",
        "status",
        "this",
        "thus",
        "tls",
        "ux",
        "yes",
    }
)


@dataclass(frozen=True)
class EnrichmentNode:
    id: str
    type: str
    label: str
    attrs: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class EnrichmentEdge:
    source: str
    target: str
    type: str
    attrs: dict[str, Any] = field(default_factory=dict)


@dataclass
class ArtifactEnrichment:
    nodes: list[EnrichmentNode] = field(default_factory=list)
    edges: list[EnrichmentEdge] = field(default_factory=list)
    terms: list[dict[str, Any]] = field(default_factory=list)
    symbols: list[dict[str, Any]] = field(default_factory=list)
    concept_terms: set[str] = field(default_factory=set)
    symbol_names: dict[str, str] = field(default_factory=dict, repr=False)

    def extend(self, other: ArtifactEnrichment) -> None:
        self.nodes.extend(other.nodes)
        self.edges.extend(other.edges)
        self.terms.extend(other.terms)
        for symbol in other.symbols:
            if symbol["id"] not in self.symbol_names:
                self.symbol_names[symbol["id"]] = symbol["name"]
                self.symbols.append(symbol)
        self.concept_terms.update(other.concept_terms)


class ArtifactEnrichmentPass(Protocol):
    name: str

    def run(
        self,
        kb_id: str,
        source: SourceConfig,
        artifact: ParsedArtifact,
    ) -> ArtifactEnrichment: ...


class CodeEnrichmentPass:
    name = "code"

    def run(
        self,
        kb_id: str,
        source: SourceConfig,
        artifact: ParsedArtifact,
    ) -> ArtifactEnrichment:
        if Path(artifact.relative_path).suffix.lower() != ".py":
            return _other_language(kb_id, source, artifact)
        text = artifact_text(artifact)
        enrichment = _base_concepts(kb_id, source, artifact, text)
        try:
            tree = ast.parse(text)
        except SyntaxError:
            return enrichment

        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    _add_external_reference(
                        enrichment,
                        kb_id,
                        source,
                        artifact,
                        alias.name,
                        "imports",
                        "python_import",
                    )
            elif isinstance(node, ast.ImportFrom) and node.module:
                _add_external_reference(
                    enrichment,
                    kb_id,
                    source,
                    artifact,
                    node.module,
                    "imports",
                    "python_import",
                )
            elif isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
                symbol_type = "class" if isinstance(node, ast.ClassDef) else "function"
                _add_symbol(
                    enrichment,
                    kb_id,
                    source,
                    artifact,
                    node.name,
                    symbol_type,
                    node.lineno,
                    getattr(node, "end_lineno", node.lineno),
                )
                if isinstance(node, ast.ClassDef):
                    _add_entity(enrichment, kb_id, source, artifact, node.name)
            elif isinstance(node, (ast.Assign, ast.AnnAssign)):
                for target in _assignment_targets(node):
                    if target.isupper():
                        _add_symbol(
                            enrichment,
                            kb_id,
                            source,
                            artifact,
                            target,
                            "constant",
                            node.lineno,
                            getattr(node, "end_lineno", node.lineno),
                        )
            elif isinstance(node, ast.Call):
                call_name = _call_name(node.func)
                if call_name:
                    _add_call(enrichment, kb_id, source, artifact, call_name, node.lineno)
        return enrichment


def _other_language(
    kb_id: str, source: SourceConfig, artifact: ParsedArtifact
) -> ArtifactEnrichment:
    text = artifact_text(artifact)
    analysis = analyze_code(artifact.relative_path, text)
    if analysis is None:
        return ArtifactEnrichment()
    language = analysis.language
    enrichment = _base_concepts(kb_id, source, artifact, text)
    for item in analysis.imports:
        _add_external_reference(
            enrichment,
            kb_id,
            source,
            artifact,
            item.spec,
            "imports",
            item.reference_type,
            {"language": language},
        )
    for symbol in analysis.symbols:
        _add_symbol(
            enrichment,
            kb_id,
            source,
            artifact,
            symbol.name,
            symbol.kind,
            symbol.start_line,
            symbol.end_line,
            language,
        )
        if symbol.kind == "class":
            _add_entity(enrichment, kb_id, source, artifact, symbol.name)
    for call in analysis.calls:
        _add_call(enrichment, kb_id, source, artifact, call.name, call.line, language)
    return enrichment


class MarkdownDocumentEnrichmentPass:
    name = "markdown_document"

    def run(
        self,
        kb_id: str,
        source: SourceConfig,
        artifact: ParsedArtifact,
    ) -> ArtifactEnrichment:
        suffix = Path(artifact.relative_path).suffix.lower()
        if suffix not in {".md", ".txt", ".html", ".xml"}:
            return ArtifactEnrichment()
        text = strip_inline_media_data(artifact_text(artifact))
        enrichment = _base_concepts(kb_id, source, artifact, text)
        for heading in re.findall(r"(?m)^#{1,6}\s+(.+?)\s*$", text):
            _add_concept(enrichment, kb_id, source, artifact, _clean_inline(heading), 2.0)
        images, text = image_links(text)
        for target, alt in images:
            _add_external_reference(
                enrichment,
                kb_id,
                source,
                artifact,
                target,
                "embeds",
                "image_link",
                extra={"alt": alt} if alt else None,
            )
        for target in _markdown_links(text):
            if target.lower().startswith("data:"):
                continue
            ref_type = "url" if target.startswith(("http://", "https://")) else "document_link"
            _add_external_reference(
                enrichment,
                kb_id,
                source,
                artifact,
                target,
                "references",
                ref_type,
            )
        for citation in _citation_candidates(text):
            _add_external_reference(
                enrichment,
                kb_id,
                source,
                artifact,
                citation,
                "references",
                "citation",
            )
        for entity in _entity_candidates(boilerplate.entity_text(text, suffix, source)):
            if not boilerplate.is_furniture_entity(entity):
                _add_entity(enrichment, kb_id, source, artifact, entity)
        return enrichment


class SemanticSimilarityPass:
    name = "semantic_similarity"

    def run(
        self,
        artifacts: list[tuple[str, dict[str, Any]]],
        changed_ids: set[str] | None = None,
    ) -> list[EnrichmentEdge]:
        terms_by_id: dict[str, set[str]] = {}
        postings: dict[str, list[str]] = {}
        for node_id, attrs in artifacts:
            terms = set(attrs.get("concept_terms") or [])
            if len(terms) < 2:
                continue
            terms_by_id[node_id] = terms
            for term in terms:
                postings.setdefault(term, []).append(node_id)

        edges: list[EnrichmentEdge] = []
        seen: set[tuple[str, str]] = set()
        walk = (
            [node_id for node_id in terms_by_id if node_id in changed_ids]
            if changed_ids is not None
            else list(terms_by_id)
        )
        for left_id in walk:
            left_terms = terms_by_id[left_id]
            candidates = {
                candidate
                for term in left_terms
                for candidate in postings.get(term, ())
                if candidate != left_id
            }
            for right_id in candidates:
                pair = (left_id, right_id) if left_id < right_id else (right_id, left_id)
                if pair in seen:
                    continue
                seen.add(pair)
                right_terms = terms_by_id[right_id]
                shared = left_terms & right_terms
                union = left_terms | right_terms
                score = len(shared) / len(union)
                if len(shared) < 2 and score < 0.25:
                    continue
                attrs = {
                    "confidence": round(min(1.0, score), 3),
                    "shared_concepts": sorted(shared)[:12],
                    "enrichment_pass": self.name,
                }
                edges.append(EnrichmentEdge(pair[0], pair[1], "similar_to", attrs))
                edges.append(EnrichmentEdge(pair[1], pair[0], "similar_to", attrs))
        return edges


ARTIFACT_NODE_TYPES = ARTIFACT_TYPES


@dataclass(frozen=True)
class _ArtifactRef:
    node_id: str
    source_id: str
    relative_path: str


class PathIndex(dict[str, list[_ArtifactRef]]):
    _tails: dict[str, list[str]] | None = None

    def ending(self, candidate: str) -> list[str]:
        if self._tails is None:
            self._tails = {}
            for path in self:
                parts = path.split("/")
                for depth in (1, 2):
                    if len(parts) >= depth:
                        self._tails.setdefault("/".join(parts[-depth:]), []).append(path)
        needle = "/" + candidate
        tail = "/".join(candidate.split("/")[-2:])
        return [
            path for path in self._tails.get(tail, ()) if path == candidate or path.endswith(needle)
        ]


def resolve_cross_source_edges(
    nodes: list[tuple[str, dict[str, Any]]],
    edges: list[tuple[str, str, str, str | None]],
) -> list[EnrichmentEdge]:
    by_path = PathIndex()
    importer_path: dict[str, str] = {}
    for node_id, attrs in nodes:
        if attrs.get("type") not in ARTIFACT_NODE_TYPES:
            continue
        rel = attrs.get("relative_path")
        src = attrs.get("source_id")
        if not rel or not src:
            continue
        by_path.setdefault(_norm_rel(rel), []).append(_ArtifactRef(node_id, src, rel))
        importer_path[node_id] = rel

    ext_nodes = {
        node_id: attrs for node_id, attrs in nodes if attrs.get("type") == "external_reference"
    }
    out: list[EnrichmentEdge] = []
    seen: set[tuple[str, str, str]] = set()
    for artifact_id, ext_id, edge_type, reference_type in edges:
        ext = ext_nodes.get(ext_id)
        if ext is None:
            continue
        source_id = ext.get("source_id")
        reference = ext.get("reference")
        if not reference or not source_id:
            continue
        targets = _resolve_reference(
            reference, reference_type, by_path, importer_path.get(artifact_id)
        )
        for target in targets:
            if target.node_id == artifact_id:
                continue
            same_source = target.source_id == source_id
            key = (artifact_id, target.node_id, edge_type)
            if key in seen:
                continue
            seen.add(key)
            out.append(
                EnrichmentEdge(
                    artifact_id,
                    target.node_id,
                    edge_type,
                    {
                        "source_id": source_id,
                        "target_source_id": target.source_id,
                        "reference": reference,
                        "reference_type": reference_type,
                        "cross_source": not same_source,
                        "enrichment_pass": (
                            "internal_resolution" if same_source else "cross_source_resolution"
                        ),
                    },
                )
            )
    out.sort(key=lambda e: (e.source, e.target, e.type))
    return out


def _resolve_reference(
    reference: str,
    reference_type: str | None,
    by_path: dict[str, list[_ArtifactRef]],
    importer: str | None = None,
) -> list[_ArtifactRef]:
    if reference_type == "python_import":
        return _resolve_python_import(reference, by_path)
    if reference_type in {"document_link", "url"}:
        return _resolve_document_link(reference, by_path)
    if reference_type in CODE_REFERENCE_TYPES:
        return resolve_code_import(
            reference,
            reference_type,
            importer,
            by_path,
            lambda candidate: _match_suffix(candidate, by_path),
        )
    return []


def _resolve_python_import(
    module: str,
    by_path: dict[str, list[_ArtifactRef]],
) -> list[_ArtifactRef]:
    parts = [part for part in module.replace("\\", "/").split(".") if part]
    if not parts:
        return []
    base = "/".join(parts)
    candidates = (f"{base}.py", f"{base}/__init__.py")
    for candidate in candidates:
        matches = _match_suffix(candidate, by_path)
        if matches:
            return matches
    return []


def _resolve_document_link(
    target: str,
    by_path: dict[str, list[_ArtifactRef]],
) -> list[_ArtifactRef]:
    if target.startswith("pheasant://document/"):
        from urllib.parse import unquote

        source, _, path = target[len("pheasant://document/") :].partition("/")
        return [
            ref
            for ref in by_path.get(_norm_rel(unquote(path)), [])
            if ref.source_id == unquote(source)
        ]
    if target.startswith(("http://", "https://", "mailto:")):
        return []
    cleaned = target.split("#", 1)[0].split("?", 1)[0].strip()
    if not cleaned:
        return []
    cleaned = cleaned.lstrip("./")
    norm = _norm_rel(cleaned)
    direct = by_path.get(norm)
    if direct:
        return direct
    if "." not in Path(norm).name:
        for suffix in (".md", ".txt"):
            matches = by_path.get(norm + suffix)
            if matches:
                return matches
    return _match_suffix(norm, by_path)


def _match_suffix(
    candidate: str,
    by_path: dict[str, list[_ArtifactRef]],
) -> list[_ArtifactRef]:
    candidate = _norm_rel(candidate)
    direct = by_path.get(candidate)
    if direct:
        return direct
    paths = by_path if isinstance(by_path, PathIndex) else PathIndex(by_path)
    matches = [ref for path in paths.ending(candidate) for ref in paths[path]]
    matches.sort(key=lambda ref: (ref.source_id, ref.relative_path, ref.node_id))
    return matches


def _norm_rel(value: str) -> str:
    return value.replace("\\", "/").strip("/").lower()


def artifact_text(artifact: ParsedArtifact) -> str:
    return "\n\n".join(chunk.text for chunk in artifact.chunks)


def _base_concepts(
    kb_id: str,
    source: SourceConfig,
    artifact: ParsedArtifact,
    text: str,
) -> ArtifactEnrichment:
    return ArtifactEnrichment()


def _add_symbol(
    enrichment: ArtifactEnrichment,
    kb_id: str,
    source: SourceConfig,
    artifact: ParsedArtifact,
    name: str,
    symbol_type: str,
    start_line: int,
    end_line: int,
    language: str = "python",
) -> None:
    def mint(suffix: str) -> str:
        line = f"{name}-{start_line}{suffix}"
        return _node_id("symbol", kb_id, source.name, artifact.relative_path, line)

    symbol_id = unique_symbol_id(mint, enrichment.symbol_names, name)
    if symbol_id is None:
        return
    enrichment.symbol_names[symbol_id] = name
    attrs = {
        "source_id": source.name,
        "artifact_id": artifact.id,
        "relative_path": artifact.relative_path,
        "language": language,
        "symbol_type": symbol_type,
        "name": name,
        "qualified_name": name,
        "start_line": start_line,
        "end_line": end_line,
        "enrichment_pass": "code",
    }
    enrichment.nodes.append(EnrichmentNode(symbol_id, "symbol", name, attrs))
    enrichment.edges.append(
        EnrichmentEdge(artifact.id, symbol_id, "mentions", {"source_id": source.name})
    )
    enrichment.edges.append(
        EnrichmentEdge(symbol_id, artifact.id, "derived_from", {"source_id": source.name})
    )
    enrichment.terms.append(_term(artifact, symbol_id, "symbol", name, 3.0))
    enrichment.symbols.append(
        {
            "id": symbol_id,
            "artifact_id": artifact.id,
            "source_id": source.name,
            "language": language,
            "symbol_type": symbol_type,
            "name": name,
            "qualified_name": name,
            "start_line": start_line,
            "end_line": end_line,
            "signature": None,
            "docstring_summary": None,
        }
    )
    for concept in _identifier_terms(name):
        _add_concept(enrichment, kb_id, source, artifact, concept, 1.5)


def _add_call(
    enrichment: ArtifactEnrichment,
    kb_id: str,
    source: SourceConfig,
    artifact: ParsedArtifact,
    name: str,
    line: int,
    language: str = "python",
) -> None:
    parts = ("call", name) if language == "python" else ("call", language, name)
    symbol_id = _node_id("symbol", kb_id, source.name, *parts)
    attrs = {
        "source_id": source.name,
        "symbol_type": "call_target",
        "name": name,
        "language": language,
        "line": line,
        "enrichment_pass": "code",
    }
    enrichment.nodes.append(EnrichmentNode(symbol_id, "symbol", name, attrs))
    enrichment.edges.append(
        EnrichmentEdge(
            artifact.id,
            symbol_id,
            "calls",
            {"source_id": source.name, "line": line},
        )
    )
    enrichment.terms.append(_term(artifact, symbol_id, "symbol", name, 1.5))


def _add_external_reference(
    enrichment: ArtifactEnrichment,
    kb_id: str,
    source: SourceConfig,
    artifact: ParsedArtifact,
    target: str,
    edge_type: str,
    reference_type: str,
    extra: dict[str, Any] | None = None,
) -> None:
    label = _reference_label(target)
    node_id = _node_id("external_reference", kb_id, source.name, reference_type, target)
    attrs = {
        "source_id": source.name,
        "artifact_id": artifact.id,
        "reference": target,
        "reference_type": reference_type,
        "enrichment_pass": "reference_extraction",
        **(extra or {}),
    }
    enrichment.nodes.append(EnrichmentNode(node_id, "external_reference", label, attrs))
    enrichment.edges.append(
        EnrichmentEdge(
            artifact.id,
            node_id,
            edge_type,
            {"source_id": source.name, "reference_type": reference_type},
        )
    )
    enrichment.terms.append(_term(artifact, node_id, "external_reference", label, 1.25))


def _add_concept(
    enrichment: ArtifactEnrichment,
    kb_id: str,
    source: SourceConfig,
    artifact: ParsedArtifact,
    concept: str,
    weight: float,
) -> None:
    return


def _add_entity(
    enrichment: ArtifactEnrichment,
    kb_id: str,
    source: SourceConfig,
    artifact: ParsedArtifact,
    entity: str,
) -> None:
    normalized = entity.strip()
    if not normalized or normalized.lower() in STOPWORDS:
        return
    node_id = _node_id("entity", kb_id, source.name, normalized)
    attrs = {
        "source_id": source.name,
        "artifact_id": artifact.id,
        "entity_type": "named_mention",
        "enrichment_pass": "entity_extraction",
    }
    enrichment.nodes.append(EnrichmentNode(node_id, "entity", normalized, attrs))
    enrichment.edges.append(
        EnrichmentEdge(artifact.id, node_id, "mentions", {"source_id": source.name})
    )
    enrichment.edges.append(
        EnrichmentEdge(node_id, artifact.id, "derived_from", {"source_id": source.name})
    )
    enrichment.terms.append(_term(artifact, node_id, "entity", normalized, 1.5))


def _concept_candidates(text: str, relative_path: str) -> set[str]:
    tokens = [_normalize_concept(token) for token in _split_identifier(Path(relative_path).stem)]
    normalized_tokens = [token for token in tokens if token and token not in STOPWORDS]
    words = [_normalize_concept(match) for match in re.findall(r"[A-Za-z][A-Za-z0-9_]{2,}", text)]
    words = [word for word in words if word and word not in STOPWORDS]
    counts = Counter(words)
    concepts = set(normalized_tokens)
    concepts.update(word for word, count in counts.items() if count >= 2)
    concepts.update(_keyword_bigrams(words))
    return {concept for concept in concepts if concept and concept not in STOPWORDS}


def _keyword_bigrams(words: list[str]) -> set[str]:
    concepts: set[str] = set()
    for left, right in zip(words, words[1:], strict=False):
        if left in STOPWORDS or right in STOPWORDS:
            continue
        if left == right:
            continue
        concepts.add(f"{left} {right}")
    return concepts


def _entity_candidates(text: str) -> set[str]:
    candidates = set(re.findall(r"\b[A-Z][A-Za-z0-9]+(?:[A-Z][A-Za-z0-9]+)+\b", text))
    candidates.update(re.findall(r"\b[A-Z][a-z]+(?:[ \t]+[A-Z][a-z]+){1,3}\b", text))
    return candidates


_CITATION_RE = re.compile(r"\[@?([A-Za-z0-9_.:-]+)\]")
_CITATION_NOISE = frozenset(
    {"x", "X", "ok", "tbd", "todo", "na", "n/a", "unreleased", "yes", "no", "y", "n"}
)
_VERSION_PLACEHOLDER_RE = re.compile(r"^[vV]?[\dxXyYzZ]+([._-][\dxXyYzZ]+)*$")


def _citation_candidates(text: str) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for match in _CITATION_RE.findall(text):
        label = match.strip()
        lowered = label.lower()
        if len(label) < 3 or lowered in _CITATION_NOISE:
            continue
        if _VERSION_PLACEHOLDER_RE.match(label):
            continue
        if lowered in seen:
            continue
        seen.add(lowered)
        out.append(label)
    return out


def _markdown_links(text: str) -> set[str]:
    links = set(re.findall(r"\[[^\]]+\]\(([^)]+)\)", text))
    links.update(re.findall(r"\[\[([^\]]+)\]\]", text))
    links.update(re.findall(r"https?://[^\s)>\]]+", text))
    return {link.strip() for link in links if link.strip()}


def _assignment_targets(node: ast.AST) -> list[str]:
    if isinstance(node, ast.Assign):
        return [target.id for target in node.targets if isinstance(target, ast.Name)]
    if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
        return [node.target.id]
    return []


def _call_name(node: ast.AST) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        parent = _call_name(node.value)
        return f"{parent}.{node.attr}" if parent else node.attr
    return None


def _term(
    artifact: ParsedArtifact,
    node_id: str,
    node_type: str,
    value: str,
    weight: float,
) -> dict[str, Any]:
    return {
        "artifact_id": artifact.id,
        "source_id": artifact.source_id,
        "node_id": node_id,
        "node_type": node_type,
        "term": value,
        "normalized_term": _normalize_term(value),
        "weight": weight,
    }


def _identifier_terms(value: str) -> set[str]:
    terms = {_normalize_term(value)}
    parts = [_normalize_term(part) for part in _split_identifier(value)]
    parts = [part for part in parts if part and part not in STOPWORDS]
    terms.update(parts)
    if len(parts) > 1:
        terms.add(" ".join(parts))
    return {term for term in terms if term}


def _split_identifier(value: str) -> list[str]:
    spaced = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", value)
    return re.split(r"[^A-Za-z0-9]+", spaced)


def _clean_inline(value: str) -> str:
    value = re.sub(r"`([^`]+)`", r"\1", value)
    value = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", value)
    return value.strip(" #\t")


def _normalize_term(value: str) -> str:
    parts = [_slug_part(part) for part in _split_identifier(value)]
    return " ".join(part for part in parts if part)


def _singularize_word(word: str) -> str:
    if len(word) < 4 or word in SINGULARIZE_STOPLIST or word.endswith("ss"):
        return word
    if word.endswith("ies"):
        return word[:-3] + "y"
    if word.endswith("es") and word[:-2].endswith(("s", "x", "z", "ch", "sh")):
        return word[:-2]
    if word.endswith("s"):
        return word[:-1]
    return word


def _normalize_concept(value: str) -> str:
    normalized = _normalize_term(value)
    if not normalized:
        return ""
    return " ".join(_singularize_word(token) for token in normalized.split(" "))


def _reference_label(value: str) -> str:
    try:
        parsed = urlparse(value)
    except ValueError:
        return value
    if parsed.netloc:
        return parsed.netloc + parsed.path
    return value


def _node_id(prefix: str, *parts: str) -> str:
    node_id = prefix + ":" + ":".join(_slug_part(part) for part in parts if part)
    if len(node_id) <= MAX_ENRICHMENT_NODE_ID_LENGTH:
        return node_id
    digest = hashlib.sha256(node_id.encode("utf-8")).hexdigest()[:16]
    suffix = f":sha256={digest}"
    return node_id[: MAX_ENRICHMENT_NODE_ID_LENGTH - len(suffix)].rstrip(":-._") + suffix


def _slug_part(value: str) -> str:
    value = value.lower().strip()
    value = re.sub(r"[^a-z0-9._-]+", "-", value)
    return value.strip("-._") or "item"
