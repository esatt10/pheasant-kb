"""The knowledge gaps queue: questions the region could not answer.

The observation plane already records every question and what came back. A
search that returned nothing, an answer that cited nothing and a person's "Not
answered" mark are each evidence that the corpus is missing something. This
module turns that evidence into a queue a person can work:

* **Grouping** (:func:`scan`). Each failing ask joins the gap whose question
  shares enough content words with it (Jaccard over the search tokenizer's
  words, ``memory.gaps.similarity``), or starts a new one whose id is a hash of
  the knowledge base and its words, so two passes over unchanged observations
  produce the same gaps. An ask is keyed by the observation that recorded it,
  so reading the ledger twice counts it once.
* **Demand** is counted from the asks when read, over ``window_days``: asks,
  distinct sessions, surfaces and signals.
* **Cause** (:func:`diagnose`). One re-search per new or reopened gap says why
  it is open: ``missing`` (nothing like it is indexed), ``not_visible`` (it is,
  but not to the asker; shown only to admins), ``unreadable`` (a sync could not
  read a file whose name matches), ``vocabulary`` (a pending alias proposal
  shares its words) or ``weak_answer`` (a document holding its words is
  indexed, so the answering path missed it).
* **Closing** is :mod:`pheasant.artifacts.gap_recheck`: only a re-ask that finds
  a document that was not there before closes a gap.

No model runs anywhere in this path, and nothing here runs on a request: the
scheduler beat and the post-sync hook call it.

Gaps are rows (:mod:`pheasant.persistence.gap_store`), not indexed records. A
record would be a document the region retrieves, and the re-ask that decides
whether a gap is closed could then find the gap itself.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from pheasant.persistence import gap_store

logger = logging.getLogger(__name__)

STATUSES = ("open", "assigned", "fix_applied", "closed", "rejected")
#: A gap a person is still working: what a re-ask after a sync looks at.
WORKING = ("open", "assigned", "fix_applied")
CAUSES = ("pending", "missing", "not_visible", "unreadable", "vocabulary", "weak_answer")
SIGNALS = ("zero_results", "unsupported", "not_answered")

#: Where the scan's read position lives (``region_settings``).
SCAN_SECTION = "knowledge_gaps_scan"
#: How far back each pass re-reads the ledger: rows reach it through a queue,
#: so a row can land with a ``started_at`` before the last pass's read. Free,
#: because an ask already grouped is skipped by its id.
OVERLAP_SECONDS = 600
#: Route intents that are not questions about the corpus: an answer about the
#: knowledge base itself, a removal, an extension's own command.
NOT_A_QUESTION = frozenset({"inventory", "remove", "extension"})
#: Words a question shares with a document only by accident of English.
_STEM = 5
_TOKEN_CAP = 32


def utc_now() -> datetime:
    return datetime.now(UTC)


def iso(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def settings(config: Any) -> Any:
    return config.memory.gaps


def ledger_on(config: Any) -> bool:
    return bool(config.observability.interactions.enabled)


def enabled(config: Any) -> bool:
    return bool(settings(config).enabled) and ledger_on(config)


# --- words -------------------------------------------------------------------


def tokens(text: str) -> list[str]:
    """A question's content words, as the lexical arm reads them."""

    from pheasant.search.text_store import _query_tokens

    words = [word for word in _query_tokens(str(text or "")) if len(word) > 2]
    return sorted(set(words))[:_TOKEN_CAP]


def similarity(left: list[str] | set[str], right: list[str] | set[str]) -> float:
    a, b = set(left), set(right)
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def stems(words: list[str] | set[str]) -> set[str]:
    """Word stems by prefix, so "rotate" and "rotates" are one word."""

    return {word[:_STEM] for word in words}


def text_stems(text: str) -> set[str]:
    return stems(word.lower() for word in re.findall(r"[A-Za-z][A-Za-z0-9]{2,}", text or ""))


def coverage(question_tokens: list[str], text: str) -> float:
    """Share of a question's words a text holds, by stem."""

    wanted = stems(question_tokens)
    if not wanted:
        return 0.0
    return len(wanted & text_stems(text)) / len(wanted)


def gap_identity(kb_id: str, words: list[str]) -> str:
    digest = hashlib.sha256(f"{kb_id}\x00{' '.join(sorted(words))}".encode()).hexdigest()
    return f"gap_{digest[:20]}"


# --- signals ------------------------------------------------------------------


@dataclass
class Ask:
    id: str
    kb_id: str
    signal: str
    question: str
    principal: str | None = None
    session_id: str | None = None
    modality: str | None = None
    asked_at: str = ""
    words: list[str] = field(default_factory=list)

    def row(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "kb_id": self.kb_id,
            "signal": self.signal,
            "question": self.question[:2000],
            "principal": self.principal,
            "session_id": self.session_id,
            "modality": self.modality,
            "asked_at": self.asked_at,
        }


def signal_of(row: dict[str, Any]) -> str | None:
    """What a ledger row says about its question, or None if it was answered.

    An answer (its row carries an ``answer`` annotation) that cited nothing is
    ``unsupported``; any other call whose results were empty is
    ``zero_results``. A diagram request, an answer about the knowledge base
    itself and a failed call say nothing about the corpus.
    """

    try:
        attributes = json.loads(row.get("attributes_json") or "{}")
    except (TypeError, ValueError):
        attributes = {}
    if "visual" in attributes:
        return None
    answer = attributes.get("answer")
    if isinstance(answer, dict):
        route = answer.get("route") or {}
        if str(route.get("intent") or "") in NOT_A_QUESTION:
            return None
        if str(answer.get("status") or "") == "error":
            return None
        return "unsupported" if int(answer.get("citations") or 0) == 0 else None
    if row.get("result_count") == 0:
        return "zero_results"
    return None


def asks_from_ledger(kb_id: str, rows: list[dict[str, Any]]) -> list[Ask]:
    found: list[Ask] = []
    for row in rows:
        if str(row.get("modality") or "") == "internal":
            continue
        signal = signal_of(row)
        question = str(row.get("query_text") or "").strip()
        if signal is None or not question:
            continue
        found.append(
            Ask(
                id=f"obs:{row['id']}",
                kb_id=kb_id,
                signal=signal,
                question=question,
                principal=row.get("principal"),
                session_id=row.get("session_id"),
                modality=row.get("modality"),
                asked_at=str(row.get("started_at") or ""),
            )
        )
    return found


def asks_from_feedback(kb_id: str, rows: list[dict[str, Any]]) -> list[Ask]:
    return [
        Ask(
            id=f"fb:{row['id']}",
            kb_id=kb_id,
            signal="not_answered",
            question=str(row["question"]).strip(),
            principal=row.get("principal"),
            session_id=row.get("session_id"),
            modality=row.get("modality"),
            asked_at=str(row["created_at"]),
        )
        for row in rows
        if str(row.get("question") or "").strip()
    ]


# --- events ---------------------------------------------------------------------


def record(
    state: Any,
    kb_id: str,
    gap_id: str,
    action: str,
    *,
    actor: str | None = None,
    detail: dict[str, Any] | None = None,
    at: str | None = None,
) -> None:
    gap_store.add_event(
        state,
        event_id=uuid.uuid4().hex,
        gap_id=gap_id,
        kb_id=kb_id,
        at=at or iso(utc_now()),
        actor=actor,
        action=action,
        detail=detail,
    )


# --- grouping --------------------------------------------------------------------


@dataclass
class ScanReport:
    enabled: bool
    reason: str | None = None
    read: int = 0
    asks: int = 0
    created: int = 0
    joined: int = 0
    reopened: int = 0
    diagnosed: int = 0
    read_to: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return dict(self.__dict__)


def _cursor(state: Any, kb_id: str) -> dict[str, Any]:
    rows = state.rows(
        "SELECT data_json FROM region_settings WHERE kb_id=? AND section=?", (kb_id, SCAN_SECTION)
    )
    if not rows:
        return {}
    try:
        return dict(json.loads(rows[0]["data_json"] or "{}"))
    except (TypeError, ValueError):
        return {}


def _save_cursor(state: Any, kb_id: str, data: dict[str, Any]) -> None:
    state.execute(
        """INSERT INTO region_settings(kb_id, section, data_json, updated_at, updated_by)
           VALUES(?,?,?,?,?)
           ON CONFLICT(kb_id, section) DO UPDATE SET data_json=excluded.data_json,
             updated_at=excluded.updated_at, updated_by=excluded.updated_by""",
        (kb_id, SCAN_SECTION, json.dumps(data, sort_keys=True), iso(utc_now()), "knowledge-gaps"),
    )


def _window_start(config: Any, now: datetime) -> str:
    return iso(now - timedelta(days=max(1, int(settings(config).window_days))))


def _best_match(words: list[str], gaps: list[dict[str, Any]], threshold: float) -> dict | None:
    best: dict[str, Any] | None = None
    best_score = 0.0
    for gap in gaps:
        score = similarity(words, gap["tokens"])
        if score >= threshold and score > best_score:
            best, best_score = gap, score
    return best


def _join(
    config: Any, state: Any, kb_id: str, gap: dict[str, Any], ask: Ask, report: ScanReport
) -> set[str]:
    """Add one ask to an existing gap; return the gap's id if its cause must be redone."""

    gap_store.add_ask(state, gap["id"], ask.row())
    report.joined += 1
    fields: dict[str, Any] = {}
    if ask.asked_at > str(gap["last_seen"]):
        fields["last_seen"] = ask.asked_at
        gap["last_seen"] = ask.asked_at
    if ask.asked_at < str(gap["first_seen"]):
        fields["first_seen"] = ask.asked_at
        gap["first_seen"] = ask.asked_at
    redo: set[str] = set()
    status = gap["status"]
    if status == "closed":
        closed_at = str((gap.get("resolution") or {}).get("closed_at") or "")
        if ask.asked_at > closed_at:
            # Asked again, and still unanswered, after the re-ask closed it.
            fields.update(status="open", cause="pending", resolution=None)
            gap.update(status="open", cause="pending", resolution=None)
            record(
                state,
                kb_id,
                gap["id"],
                "reopened",
                detail={"reason": "asked again and still unanswered", "signal": ask.signal},
            )
            report.reopened += 1
            redo.add(gap["id"])
    elif status == "rejected":
        rejected = int(gap.get("rejected_demand") or 0)
        window = gap_store.demand(state, kb_id, _window_start(config, utc_now())).get(gap["id"])
        asks_now = int((window or {}).get("asks") or 0)
        if asks_now >= max(2, 2 * rejected):
            fields.update(status="open", cause="pending", rejected_demand=None)
            gap.update(status="open", cause="pending", rejected_demand=None)
            record(
                state,
                kb_id,
                gap["id"],
                "reopened",
                detail={
                    "reason": "demand doubled since it was rejected",
                    "asks_when_rejected": rejected,
                    "asks_now": asks_now,
                },
            )
            report.reopened += 1
            redo.add(gap["id"])
    if fields:
        fields["updated_at"] = iso(utc_now())
        gap_store.update(state, kb_id, gap["id"], **fields)
    return redo


def _create(state: Any, kb_id: str, ask: Ask, report: ScanReport) -> dict[str, Any]:
    now = iso(utc_now())
    gap = {
        "id": gap_identity(kb_id, ask.words),
        "kb_id": kb_id,
        "question": ask.question[:500],
        "tokens": ask.words,
        "status": "open",
        "cause": "pending",
        "cause_detail": {},
        "owner": None,
        "resolution": None,
        "seen_paths": [],
        "rejected_demand": None,
        "recheck_count": 0,
        "last_rechecked_at": None,
        "first_seen": ask.asked_at,
        "last_seen": ask.asked_at,
        "created_at": now,
        "updated_at": now,
    }
    existing = gap_store.get(state, kb_id, gap["id"])
    if existing is not None:
        return existing
    gap_store.insert(state, gap)
    gap_store.add_ask(state, gap["id"], ask.row())
    record(state, kb_id, gap["id"], "opened", detail={"signal": ask.signal}, at=now)
    report.created += 1
    return gap


def group(
    config: Any, state: Any, kb_id: str, asks: list[Ask], report: ScanReport
) -> tuple[list[dict[str, Any]], set[str], dict[str, str]]:
    """Put each ask not seen before in its gap, opening one where none is close.

    Returns every gap, the ids whose cause must be worked out again, and the
    gap each ask was put in.
    """

    known = gap_store.asked(state, kb_id, [ask.id for ask in asks])
    fresh = [ask for ask in asks if ask.id not in known]
    for ask in fresh:
        ask.words = tokens(ask.question)
    fresh = [ask for ask in fresh if ask.words]
    fresh.sort(key=lambda ask: (ask.asked_at, ask.id))
    report.asks += len(fresh)
    gaps = gap_store.live(state, kb_id)
    redo: set[str] = set()
    placed: dict[str, str] = {}
    threshold = float(settings(config).similarity)
    for ask in fresh:
        match = _best_match(ask.words, gaps, threshold)
        if match is None:
            gap = _create(state, kb_id, ask, report)
            if all(existing["id"] != gap["id"] for existing in gaps):
                gaps.append(gap)
            redo.add(gap["id"])
            placed[ask.id] = gap["id"]
        else:
            redo |= _join(config, state, kb_id, match, ask, report)
            placed[ask.id] = match["id"]
    return gaps, redo, placed


def explain(config: Any, state: Any, kb_id: str, gaps: list[dict], searcher: Any) -> int:
    """Work out the cause of each gap given, at most ``max_causes_per_pass``."""

    done = 0
    for gap in gaps[: max(0, int(settings(config).max_causes_per_pass))]:
        try:
            cause, detail = diagnose(config, state, kb_id, gap, searcher)
        except Exception:  # noqa: BLE001 - a cause is best-effort; the gap stands
            logger.warning("could not work out why gap %s is open", gap["id"], exc_info=True)
            continue
        set_cause(state, kb_id, gap, cause, detail)
        done += 1
    return done


def scan(
    config: Any,
    state: Any,
    kb_id: str,
    *,
    searcher: Any = None,
    now: datetime | None = None,
) -> ScanReport:
    """Read new observations, group failing asks into gaps, and name causes.

    Bounded: at most ``max_rows_per_pass`` ledger rows and
    ``max_causes_per_pass`` re-searches. A capped pass leaves its read
    position at the last row it read, and the next pass continues from there.
    """

    gaps_settings = settings(config)
    if not gaps_settings.enabled:
        return ScanReport(enabled=False, reason="memory.gaps.enabled is off")
    if not ledger_on(config):
        return ScanReport(
            enabled=False, reason="the interaction ledger (observability.interactions) is off"
        )
    now = now or utc_now()
    report = ScanReport(enabled=True)
    cursor = _cursor(state, kb_id)
    window = _window_start(config, now)
    since = str(cursor.get("read_to") or window)
    if not cursor.get("resume"):
        since = max(window, iso(_parse(since) - timedelta(seconds=OVERLAP_SECONDS)))
    limit = max(1, int(gaps_settings.max_rows_per_pass))
    rows = gap_store.observations_since(state, kb_id, since, limit)
    feedback = gap_store.feedback_since(state, kb_id, since, limit)
    report.read = len(rows) + len(feedback)
    asks = asks_from_ledger(kb_id, rows) + asks_from_feedback(kb_id, feedback)
    gaps, redo, _placed = group(config, state, kb_id, asks, report)

    full = len(rows) >= limit or len(feedback) >= limit
    if full:
        last = [str(row["started_at"]) for row in rows[-1:]] + [
            str(row["created_at"]) for row in feedback[-1:]
        ]
        read_to = min(last) if last else iso(now)
    else:
        read_to = iso(now)
    report.read_to = read_to
    _save_cursor(state, kb_id, {"read_to": read_to, "resume": full})

    pending = [gap for gap in gaps if gap["cause"] == "pending" or gap["id"] in redo]
    pending = [gap for gap in pending if gap["status"] in WORKING]
    if searcher is not None and pending:
        report.diagnosed = explain(config, state, kb_id, pending, searcher)
    return report


def _parse(value: str) -> datetime:
    text = str(value or "").replace("Z", "+00:00")
    try:
        moment = datetime.fromisoformat(text)
    except ValueError:
        return utc_now()
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


# --- cause ------------------------------------------------------------------------


def set_cause(state: Any, kb_id: str, gap: dict[str, Any], cause: str, detail: dict) -> None:
    changed = cause != gap.get("cause") or detail != (gap.get("cause_detail") or {})
    if not changed:
        return
    fields: dict[str, Any] = {"cause": cause, "cause_detail": detail, "updated_at": iso(utc_now())}
    if cause == "weak_answer":
        # These held the question's words and the answer still missed them, so
        # finding them again on a re-ask is not evidence the gap was fixed.
        seen = set(gap.get("seen_paths") or [])
        seen |= {document_key(document) for document in detail.get("documents") or []}
        fields["seen_paths"] = sorted(seen)
        gap["seen_paths"] = fields["seen_paths"]
    gap_store.update(state, kb_id, gap["id"], **fields)
    record(state, kb_id, gap["id"], "cause", detail={"cause": cause, "previous": gap.get("cause")})
    gap["cause"], gap["cause_detail"] = cause, detail


def hit_text(state: Any, hit: dict[str, Any]) -> str:
    """Everything a hit says: its title, path and the whole chunk it came from."""

    parts = [str(hit.get(key) or "") for key in ("title", "relative_path", "summary")]
    for chunk in hit.get("chunks") or []:
        parts.append(str(chunk.get("text_preview") or ""))
    chunk_id = hit.get("chunk_id")
    if chunk_id and state is not None:
        rows = state.rows("SELECT text FROM chunks WHERE id=?", (str(chunk_id),))
        if rows:
            parts.append(str(rows[0]["text"] or ""))
    return "\n".join(parts)


def hit_document(hit: dict[str, Any]) -> dict[str, Any]:
    provenance = hit.get("provenance") or {}
    return {
        "source": provenance.get("source_id") or hit.get("source_id"),
        "path": hit.get("relative_path") or provenance.get("relative_path") or hit.get("path"),
        "node_id": hit.get("node_id"),
    }


def document_key(document: dict[str, Any]) -> str:
    return f"{document.get('source')}:{document.get('path')}"


def search_hits(
    config: Any,
    searcher: Any,
    kb_id: str,
    question: str,
    *,
    principal: str | None = None,
    as_asker: bool = False,
    source_name: str | None = None,
    max_results: int = 5,
) -> list[dict[str, Any]]:
    """Search the region for a gap's question, as the system or as its asker.

    The search runs with no identity bound, so ``principal`` is the one the
    ACL filter reads (``security.authorization.scoped_principal`` would put
    the caller's in its place otherwise).
    """

    from pheasant.security.identity import bind_identity, reset_identity

    token = bind_identity(None)
    try:
        response = searcher.search_context(
            kb_id,
            question,
            mode="hybrid",
            max_results=max_results,
            source_name=source_name,
            principal=principal if as_asker else None,
            security=config.security if as_asker else None,
        )
    finally:
        reset_identity(token)
    hits = response.get("results") if isinstance(response, dict) else None
    return [
        hit for hit in hits or [] if isinstance(hit, dict) and hit.get("type") != "relationship"
    ]


def covering(
    config: Any, state: Any, gap: dict[str, Any], hits: list[dict[str, Any]]
) -> list[tuple[dict[str, Any], float]]:
    """Hits that hold enough of the gap's words to answer it, with their share."""

    threshold = float(settings(config).close_coverage)
    found: list[tuple[dict[str, Any], float]] = []
    for hit in hits:
        share = coverage(gap["tokens"], hit_text(state, hit))
        if share >= threshold:
            found.append((hit, share))
    return found


def latest_asker(state: Any, gap_id: str) -> str | None:
    for ask in gap_store.asks(state, gap_id, limit=20):
        if ask.get("principal"):
            return str(ask["principal"])
    return None


def diagnose(
    config: Any, state: Any, kb_id: str, gap: dict[str, Any], searcher: Any
) -> tuple[str, dict[str, Any]]:
    """Why a gap is open, read off what a re-search returns and what syncs failed."""

    system_hits = search_hits(config, searcher, kb_id, gap["question"])
    covered = covering(config, state, gap, system_hits)
    if covered:
        documents = [hit_document(hit) for hit, _ in covered[:3]]
        if bool(getattr(config.security, "acl_enforced", False)):
            asker = latest_asker(state, gap["id"])
            seen = search_hits(
                config, searcher, kb_id, gap["question"], principal=asker, as_asker=True
            )
            if not covering(config, state, gap, seen):
                return "not_visible", {"documents": documents, "asker_sees": 0}
        return "weak_answer", {"documents": documents}
    unreadable = _unreadable_match(config, state, gap)
    if unreadable:
        return "unreadable", unreadable
    alias = _alias_match(state, gap)
    if alias:
        return "vocabulary", alias
    partial = [
        {**hit_document(hit), "share": round(coverage(gap["tokens"], hit_text(state, hit)), 2)}
        for hit in system_hits[:3]
    ]
    return "missing", {"nearest": partial}


def _unreadable_match(config: Any, state: Any, gap: dict[str, Any]) -> dict[str, Any] | None:
    from pheasant.registry.source_registry import SourceRegistry
    from pheasant.sync.health import current_failures

    wanted = stems(gap["tokens"])
    try:
        sources = SourceRegistry(config, state).list_sources(limit=10_000)
    except Exception:  # noqa: BLE001 - a cause is best-effort
        return None
    for source in sources:
        name = str(source.get("name") or source.get("id") or "")
        if not name or name.startswith("__"):
            continue
        try:
            failures = current_failures(state, source)
        except Exception:  # noqa: BLE001
            continue
        if failures is None:
            continue
        for path, (url, error) in failures.items.items():
            words = text_stems(re.sub(r"[_\-./]+", " ", f"{path} {url or ''}"))
            if wanted & words:
                return {"source": name, "path": path, "error": str(error or "")[:300]}
    return None


def _alias_match(state: Any, gap: dict[str, Any]) -> dict[str, Any] | None:
    rows = state.rows(
        "SELECT id, text FROM memory_candidates WHERE status='pending' AND kind='alias' "
        "ORDER BY last_seen DESC LIMIT 200",
        (),
    )
    wanted = stems(gap["tokens"])
    for row in rows:
        if wanted & text_stems(str(row["text"] or "")):
            return {"candidate_id": row["id"], "alias": str(row["text"])[:200]}
    return None
