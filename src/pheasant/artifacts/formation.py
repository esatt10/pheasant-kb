from __future__ import annotations

import json
import logging
import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, datetime
from hashlib import blake2b
from typing import Any

from pheasant.artifacts.store import MemoryRecord, MemoryStore, memory_source

logger = logging.getLogger(__name__)

SESSION_DIGEST_RULE = "session-digest-v1"

FORMED_TAG = "formed"

MAX_QUERIES = 10
MAX_PATHS = 10
MAX_GAPS = 5


def _answered(result_count: Any) -> bool:
    return int(result_count or 0) > 0


@dataclass
class Interaction:
    event_id: str
    query: str
    node_ids: list[str] = field(default_factory=list)
    paths: list[str] = field(default_factory=list)
    started_at: str = ""


@dataclass
class SessionObservations:
    session_id: str
    principal: str | None
    modalities: set[str] = field(default_factory=set)
    queries: list[str] = field(default_factory=list)
    paths: Counter[str] = field(default_factory=Counter)
    gaps: list[str] = field(default_factory=list)
    interactions: list[Interaction] = field(default_factory=list)
    observations: int = 0
    first_seen: str = ""
    last_seen: str = ""


def _candidate_sessions(state: Any, *, min_observations: int, limit: int) -> list[str]:
    rows = state.rows(
        "SELECT session_id, MAX(started_at) AS last_seen FROM interaction_events "
        "WHERE session_id IS NOT NULL AND session_id <> '' "
        "GROUP BY session_id HAVING COUNT(*) >= ? "
        "ORDER BY MAX(started_at) DESC, session_id LIMIT ?",
        (int(min_observations), int(limit)),
    )
    return [str(row["session_id"]) for row in rows]


def _rows(state: Any, session_ids: list[str]) -> list[Any]:
    if not session_ids:
        return []
    placeholders = ",".join("?" for _ in session_ids)
    return state.rows(
        "SELECT id, session_id, principal, modality, query_text, result_ids_json, "
        "result_paths_json, result_count, top_score, started_at "
        f"FROM interaction_events WHERE session_id IN ({placeholders}) "
        "ORDER BY started_at, id",
        tuple(session_ids),
    )


def collect_sessions(
    state: Any, *, min_observations: int, max_sessions: int
) -> list[SessionObservations]:
    candidates = _candidate_sessions(state, min_observations=min_observations, limit=max_sessions)
    grouped: dict[tuple[str, str | None], SessionObservations] = {}
    for row in _rows(state, candidates):
        session_id = str(row["session_id"])
        principal = row["principal"] or None
        key = (session_id, principal)
        entry = grouped.get(key)
        if entry is None:
            entry = SessionObservations(session_id=session_id, principal=principal)
            grouped[key] = entry
        entry.observations += 1
        entry.modalities.add(str(row["modality"] or ""))
        started = str(row["started_at"] or "")
        entry.first_seen = entry.first_seen or started
        entry.last_seen = max(entry.last_seen, started)

        query = (row["query_text"] or "").strip()
        if query and query not in entry.queries:
            entry.queries.append(query)
        paths: list[str] = []
        node_ids: list[str] = []
        try:
            paths = [str(path) for path in json.loads(row["result_paths_json"] or "[]")]
            node_ids = [str(node) for node in json.loads(row["result_ids_json"] or "[]")]
        except (TypeError, ValueError):
            pass
        entry.paths.update(paths)
        if query:
            entry.interactions.append(
                Interaction(
                    event_id=str(row["id"]),
                    query=query,
                    node_ids=node_ids,
                    paths=paths,
                    started_at=started,
                )
            )
        if query and not _answered(row["result_count"]) and query not in entry.gaps:
            entry.gaps.append(query)

    ready = [entry for entry in grouped.values() if entry.observations >= min_observations]
    ready.sort(key=lambda item: (item.last_seen, item.session_id), reverse=True)
    return ready[:max_sessions]


def digest_text(session: SessionObservations) -> str:
    modality = "/".join(sorted(m for m in session.modalities if m)) or "unknown"
    lines = [
        f"Session {session.session_id} ({modality}): "
        f"{session.observations} interactions "
        f"from {session.first_seen or 'unknown'} to {session.last_seen or 'unknown'}."
    ]

    if session.queries:
        lines.append("")
        lines.append("Asked about:")
        lines.extend(f"- {query}" for query in session.queries[:MAX_QUERIES])

    if session.paths:
        lines.append("")
        lines.append("Most-consulted:")
        ranked = sorted(session.paths.items(), key=lambda item: (-item[1], item[0]))
        lines.extend(f"- {path} ({count})" for path, count in ranked[:MAX_PATHS])

    if session.gaps:
        lines.append("")
        lines.append("Found nothing for:")
        lines.extend(f"- {gap}" for gap in session.gaps[:MAX_GAPS])

    return "\n".join(lines)


def _current_digest(
    records: list[MemoryRecord], session: SessionObservations
) -> MemoryRecord | None:
    for record in records:
        if (
            record.scope == "session"
            and record.subject == session.session_id
            and (record.written_by or None) == session.principal
            and SESSION_DIGEST_RULE in (record.tags or ())
        ):
            return record
    return None


def run_session_digests(
    engine: Any,
    *,
    now: datetime | None = None,
    records: list[MemoryRecord] | None = None,
) -> dict[str, Any]:
    config = engine.config
    settings = getattr(getattr(config, "memory", None), "formation", None)
    if settings is None or not getattr(settings, "enabled", False):
        return {}
    if not getattr(settings, "session_digest", True):
        return {}
    if SESSION_DIGEST_RULE not in (getattr(settings, "rules", None) or []):
        return {}
    source = memory_source(config, getattr(engine, "state", None))
    if source is None:
        return {}

    state = engine.state
    sessions = collect_sessions(
        state,
        min_observations=max(1, int(getattr(settings, "min_observations", 3))),
        max_sessions=max(1, int(getattr(settings, "max_candidates_per_pass", 50))),
    )
    if not sessions:
        return {}

    store = MemoryStore(source.path)
    live = records if records is not None else store.list_records(current_only=True)
    superseded = MemoryStore.superseded_ids(live)
    current = [record for record in live if record.record_id not in superseded]

    written: list[str] = []
    refined: list[str] = []
    unchanged = 0
    for session in sessions:
        text = digest_text(session)
        existing = _current_digest(current, session)
        if existing is not None and existing.text.strip() == text.strip():
            unchanged += 1
            continue
        try:
            record, created = store.append(
                text,
                scope="session",
                subject=session.session_id,
                supersedes=existing.record_id if existing is not None else None,
                tags=(SESSION_DIGEST_RULE, FORMED_TAG),
                written_by=session.principal,
                now=now,
            )
        except ValueError:
            logger.debug("Skipped a session digest with an unusable subject", exc_info=True)
            continue
        if not created:
            unchanged += 1
            continue
        (refined if existing is not None else written).append(record.record_id)

    report: dict[str, Any] = {"rule_id": SESSION_DIGEST_RULE, "sessions": len(sessions)}
    if written:
        report["created"] = written
    if refined:
        report["refined"] = refined
    if unchanged:
        report["unchanged"] = unchanged
    return report


ALIAS_RULE = "alias-cooccurrence-v1"
PATH_RULE = "path-affinity-v1"
GAP_RULE = "retrieval-gap-v1"

CANDIDATE_RULES = (ALIAS_RULE, PATH_RULE, GAP_RULE)

MAX_EVIDENCE_EVENTS = 20

MIN_PREFIX_SEGMENTS = 1

MAX_GAP_QUERY_CHARS = 200


def params_hash(settings: Any) -> str:
    payload = "|".join(
        str(getattr(settings, name, ""))
        for name in ("min_observations", "min_sessions", "max_candidates_per_pass")
    )
    return blake2b(payload.encode(), digest_size=8).hexdigest()


def candidate_id(
    rule_id: str, scope: str, subject: str | None, kind: str, text: str, digest: str
) -> str:
    from pheasant.artifacts.normalize import normalized_text

    payload = f"{rule_id}|{scope}|{subject or ''}|{kind}|{normalized_text(text)}|{digest}"
    return blake2b(payload.encode(), digest_size=16).hexdigest()


@dataclass
class Candidate:
    rule_id: str
    scope: str
    kind: str
    text: str
    subject: str | None = None
    written_by: str | None = None
    evidence: dict[str, Any] = field(default_factory=dict)
    observations: int = 1
    sessions: int = 1
    first_seen: str = ""
    last_seen: str = ""

    def row(self, digest: str) -> dict[str, Any]:
        return {
            "id": candidate_id(
                self.rule_id, self.scope, self.subject, self.kind, self.text, digest
            ),
            "rule_id": self.rule_id,
            "params_hash": digest,
            "scope": self.scope,
            "subject": self.subject,
            "kind": self.kind,
            "text": self.text,
            "written_by": self.written_by,
            "evidence_json": json.dumps(self.evidence, sort_keys=True),
            "observations": self.observations,
            "sessions": self.sessions,
            "first_seen": self.first_seen,
            "last_seen": self.last_seen,
        }


def _tokens(query: str) -> list[str]:
    from pheasant.search.text_store import _query_tokens

    return _query_tokens(query)


def _path_prefix(paths: list[str]) -> str | None:
    if len(paths) < 2:
        return None
    segments = [path.split("/")[:-1] for path in paths]
    if not all(segments):
        return None
    shared: list[str] = []
    for parts in zip(*segments, strict=False):
        if len(set(parts)) != 1:
            break
        shared.append(parts[0])
    if len(shared) < MIN_PREFIX_SEGMENTS:
        return None
    return "/".join(shared) + "/"


def _chunk_texts(state: Any, node_ids: list[str]) -> dict[str, str]:
    if not node_ids:
        return {}
    placeholders = ",".join("?" for _ in node_ids)
    texts: dict[str, str] = {}
    for row in state.rows(
        f"SELECT artifact_id, text FROM chunks WHERE artifact_id IN ({placeholders})",
        tuple(node_ids),
    ):
        key = str(row["artifact_id"])
        texts[key] = (texts.get(key, "") + " " + str(row["text"] or "")).strip().lower()
    return texts


def mine_aliases(sessions: list[SessionObservations], state: Any, settings: Any) -> list[Candidate]:
    min_observations = max(1, int(getattr(settings, "min_observations", 3)))
    min_sessions = max(1, int(getattr(settings, "min_sessions", 2)))

    hits: dict[str, list[str]] = {}
    seen_in: dict[str, set[str]] = {}
    events: dict[str, list[str]] = {}
    asked: Counter[str] = Counter()
    for session in sessions:
        for call in session.interactions:
            for token in _tokens(call.query):
                asked[token] += 1
                seen_in.setdefault(token, set()).add(session.session_id)
                hits.setdefault(token, []).extend(call.node_ids)
                events.setdefault(token, []).append(call.event_id)
    if not asked:
        return []

    texts = _chunk_texts(state, sorted({node for ids in hits.values() for node in ids}))

    out: list[Candidate] = []
    for token in sorted(asked):
        if asked[token] < min_observations or len(seen_in[token]) < min_sessions:
            continue
        bodies = [texts[node] for node in hits[token] if node in texts]
        if not bodies:
            continue
        if any(token in body for body in bodies):
            continue
        if _is_inflection(token, bodies):
            continue
        target = _dominant_term(bodies, exclude={token}, state=state)
        if target is None:
            continue
        out.append(
            Candidate(
                rule_id=ALIAS_RULE,
                scope="org",
                kind="alias",
                text=f"{token} -> {target}",
                evidence={
                    "token": token,
                    "target": target,
                    "asked": asked[token],
                    "sessions": sorted(seen_in[token]),
                    "event_ids": events[token][:MAX_EVIDENCE_EVENTS],
                },
                observations=asked[token],
                sessions=len(seen_in[token]),
                first_seen=min(s.first_seen for s in sessions if s.first_seen),
                last_seen=max(s.last_seen for s in sessions if s.last_seen),
            )
        )
    return out


def _dominant_term(bodies: list[str], *, exclude: set[str], state: Any = None) -> str | None:
    from pheasant.search.text_store import _STOPWORDS

    counts: Counter[str] = Counter()
    for body in bodies:
        seen = {
            token
            for token in re.findall(r"[a-z][a-z0-9_-]{2,}", body)
            if token not in _STOPWORDS and token not in exclude
        }
        counts.update(seen)
    universal = sorted(term for term, count in counts.items() if count == len(bodies))
    if not 1 <= len(universal) <= MAX_UNIVERSAL_TERMS:
        return None

    frequencies = _corpus_frequencies(state)
    if not frequencies:
        return universal[0]
    return min(universal, key=lambda term: (frequencies.get(term, -1), term))


MAX_UNIVERSAL_TERMS = 8


def _corpus_frequencies(state: Any) -> dict[str, int]:
    if state is None:
        return {}
    try:
        from pheasant.search.text_store import corpus_vocabulary

        return {term: doc for term, doc in corpus_vocabulary(state, limit=512)}
    except Exception:  # noqa: BLE001 - a missing vocabulary is not a failure
        logger.debug("Corpus vocabulary unavailable for alias ranking", exc_info=True)
        return {}


_INFLECTION_PREFIX = 5


def _is_inflection(token: str, bodies: list[str]) -> bool:
    if len(token) < _INFLECTION_PREFIX:
        return False
    stem = token[:_INFLECTION_PREFIX]
    for body in bodies:
        for term in re.findall(r"[a-z][a-z0-9_-]{2,}", body):
            if term != token and term.startswith(stem):
                return True
    return False


def mine_path_affinity(sessions: list[SessionObservations], settings: Any) -> list[Candidate]:
    min_observations = max(1, int(getattr(settings, "min_observations", 3)))
    min_sessions = max(1, int(getattr(settings, "min_sessions", 2)))

    landed: dict[str, list[str]] = {}
    seen_in: dict[str, set[str]] = {}
    events: dict[str, list[str]] = {}
    asked: Counter[str] = Counter()
    for session in sessions:
        for call in session.interactions:
            if not call.paths:
                continue
            for token in _tokens(call.query):
                asked[token] += 1
                seen_in.setdefault(token, set()).add(session.session_id)
                landed.setdefault(token, []).extend(call.paths)
                events.setdefault(token, []).append(call.event_id)

    out: list[Candidate] = []
    for token in sorted(asked):
        if asked[token] < min_observations or len(seen_in[token]) < min_sessions:
            continue
        prefix = _path_prefix(sorted(set(landed[token])))
        if prefix is None:
            continue
        out.append(
            Candidate(
                rule_id=PATH_RULE,
                scope="org",
                kind="preference",
                text=f"when: {token} -> prefer: {prefix}",
                evidence={
                    "token": token,
                    "prefix": prefix,
                    "paths": sorted(set(landed[token]))[:MAX_PATHS],
                    "sessions": sorted(seen_in[token]),
                    "event_ids": events[token][:MAX_EVIDENCE_EVENTS],
                },
                observations=asked[token],
                sessions=len(seen_in[token]),
                first_seen=min(s.first_seen for s in sessions if s.first_seen),
                last_seen=max(s.last_seen for s in sessions if s.last_seen),
            )
        )
    return out


def mine_gaps(sessions: list[SessionObservations], settings: Any) -> list[Candidate]:
    min_observations = max(1, int(getattr(settings, "min_observations", 3)))
    min_sessions = max(1, int(getattr(settings, "min_sessions", 2)))

    asked: Counter[str] = Counter()
    seen_in: dict[str, set[str]] = {}
    events: dict[str, list[str]] = {}
    first: dict[str, str] = {}
    last: dict[str, str] = {}
    for session in sessions:
        by_query = {call.query: call.event_id for call in session.interactions}
        for gap in session.gaps:
            key = gap.strip()
            if not key:
                continue
            asked[key] += 1
            seen_in.setdefault(key, set()).add(session.session_id)
            if key in by_query:
                events.setdefault(key, []).append(by_query[key])
            first[key] = min(first.get(key, session.first_seen), session.first_seen)
            last[key] = max(last.get(key, ""), session.last_seen)

    out: list[Candidate] = []
    for query in sorted(asked):
        if asked[query] < min_observations or len(seen_in[query]) < min_sessions:
            continue
        quoted = query[:MAX_GAP_QUERY_CHARS]
        out.append(
            Candidate(
                rule_id=GAP_RULE,
                scope="org",
                kind="fact",
                subject="retrieval-gaps",
                text=(
                    f'Nothing indexed answers "{quoted}". '
                    f"Asked {asked[query]} times across {len(seen_in[query])} sessions "
                    f"with no result above the score threshold."
                ),
                evidence={
                    "query": quoted,
                    "asked": asked[query],
                    "sessions": sorted(seen_in[query]),
                    "event_ids": events.get(query, [])[:MAX_EVIDENCE_EVENTS],
                },
                observations=asked[query],
                sessions=len(seen_in[query]),
                first_seen=first[query],
                last_seen=last[query],
            )
        )
    return out


def run_candidate_rules(engine: Any, *, now: datetime | None = None) -> dict[str, Any]:
    config = engine.config
    settings = getattr(getattr(config, "memory", None), "formation", None)
    if settings is None or not getattr(settings, "enabled", False):
        return {}
    enabled = set(getattr(settings, "rules", None) or [])
    if not enabled & set(CANDIDATE_RULES):
        return {}

    state = engine.state
    sessions = collect_sessions(
        state,
        min_observations=1,
        max_sessions=max(1, int(getattr(settings, "max_candidates_per_pass", 50)) * 10),
    )
    if not sessions:
        return {}

    digest = params_hash(settings)
    proposed: list[Candidate] = []
    if ALIAS_RULE in enabled:
        proposed.extend(mine_aliases(sessions, state, settings))
    if PATH_RULE in enabled:
        proposed.extend(mine_path_affinity(sessions, settings))
    if GAP_RULE in enabled:
        proposed.extend(mine_gaps(sessions, settings))

    proposed.sort(key=lambda c: (-c.observations, -c.sessions, c.rule_id, c.text))
    limit = max(1, int(getattr(settings, "max_candidates_per_pass", 50)))

    opened: list[str] = []
    for candidate in proposed[:limit]:
        row = candidate.row(digest)
        try:
            if state.upsert_memory_candidate(row):
                opened.append(row["id"])
        except Exception:  # noqa: BLE001 - one bad proposal must not end the pass
            logger.debug("Could not record a memory candidate", exc_info=True)

    report: dict[str, Any] = {"proposed": len(proposed), "open": len(opened)}
    if getattr(settings, "auto_admit", False):
        report["admitted"] = auto_admit(engine, now=now)
    return report


def admit(
    engine: Any,
    candidate_id_: str,
    *,
    admitted_by: str,
    now: datetime | None = None,
) -> dict[str, Any]:
    state = engine.state
    candidate = state.get_memory_candidate(candidate_id_)
    if candidate is None:
        raise KeyError(f"Unknown memory candidate: {candidate_id_}")
    if candidate["status"] != "pending":
        raise ValueError(
            f"candidate {candidate_id_} is already {candidate['status']}; "
            "a decision is final, and re-deciding would write a second record"
        )
    source = memory_source(engine.config, state)
    if source is None:
        raise ValueError("no `type: memory` source is configured to admit into")

    store = MemoryStore(source.path)
    record, created = store.append(
        str(candidate["text"]),
        scope=str(candidate["scope"]),
        subject=candidate["subject"],
        kind=str(candidate["kind"] or "fact"),
        tags=(str(candidate["rule_id"]), FORMED_TAG),
        written_by=candidate["written_by"],
        now=now,
    )
    stamp = (now or datetime.now(UTC)).isoformat(timespec="seconds").replace("+00:00", "Z")
    state.decide_memory_candidate(
        candidate_id_,
        status="admitted",
        admitted_by=admitted_by,
        record_id=record.record_id,
        when=stamp,
    )
    return {
        "candidate_id": candidate_id_,
        "record_id": record.record_id,
        "created": created,
        "admitted_by": admitted_by,
    }


def reject(
    engine: Any, candidate_id_: str, *, rejected_by: str, now: datetime | None = None
) -> dict[str, Any]:
    state = engine.state
    candidate = state.get_memory_candidate(candidate_id_)
    if candidate is None:
        raise KeyError(f"Unknown memory candidate: {candidate_id_}")
    stamp = (now or datetime.now(UTC)).isoformat(timespec="seconds").replace("+00:00", "Z")
    decided = state.decide_memory_candidate(
        candidate_id_, status="rejected", admitted_by=rejected_by, when=stamp
    )
    return {"candidate_id": candidate_id_, "rejected": decided}


def auto_admit(engine: Any, *, now: datetime | None = None) -> list[str]:
    state = engine.state
    admitted: list[str] = []
    for candidate in state.list_memory_candidates(status="pending"):
        try:
            result = admit(
                engine, candidate["id"], admitted_by=f"rule:{candidate['rule_id']}", now=now
            )
        except (KeyError, ValueError):
            continue
        admitted.append(result["record_id"])
    return admitted


def expire_candidates(engine: Any, *, now: datetime | None = None) -> int:
    settings = getattr(getattr(engine.config, "memory", None), "formation", None)
    days = int(getattr(settings, "candidate_ttl_days", 30) or 0)
    if days <= 0:
        return 0
    from datetime import timedelta

    cutoff = (now or datetime.now(UTC)) - timedelta(days=days)
    stamp = cutoff.isoformat(timespec="microseconds").replace("+00:00", "Z")
    return engine.state.expire_memory_candidates(older_than=stamp)
