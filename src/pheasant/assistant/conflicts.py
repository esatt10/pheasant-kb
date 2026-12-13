"""Whether an answer's cited sources disagree, judged once per pair of passages.

Every answer cites passages that a search ranked together, and nothing asked
whether two of them say different things: an old runbook beside the new one,
two teams' versions of a policy, a vendor page beside its own changelog. This
asks, after the answer is written, about the pairs of cited documents:

1. **Pairs.** The citations the answer used (all of them if it marked none),
   one passage per document, skipping memory records, live results and
   attachments, so at most ``max_pairs`` pairs.
2. **Ledger.** A pair already judged is read from ``evidence_stances``, keyed
   by both passages' text hashes, so it is judged once while both are
   unchanged and an edit to either is simply a new pair. A repeated question
   makes no call.
3. **Judge.** The rest go to the answer's model in one JSON call, each typed
   as one of :data:`STANCES` with a probability and the claim in dispute.
4. **Say so.** A pair typed :data:`SHOWN` at ``threshold`` or above, and not
   dismissed, is returned in a ``conflicts`` block with both dates and the
   newer side named, and the answer gains one note that names both citations.

The verdict is a model's, so it is a note and a queue entry, never a reason to
drop or rewrite anything: resolving a conflict is a person's act
(``services/conflicts.py``). The indexer never judges (rule 1).
"""

from __future__ import annotations

import hashlib
import json
import logging
import time
from datetime import UTC, datetime
from typing import Any

logger = logging.getLogger(__name__)

#: The kinds of relation one passage has to another (after the CONFLICTS
#: benchmark's five types, with "complementary" for passages that add up).
STANCES = ("none", "complementary", "conflicting", "opinions", "outdated", "misinformation")
#: The kinds that are a disagreement a reader should see.
SHOWN = ("conflicting", "opinions", "outdated", "misinformation")
#: How each kind is named on the card and in the note.
LABELS = {
    "conflicting": "conflicting information",
    "opinions": "differing opinions",
    "outdated": "outdated information",
    "misinformation": "one source is likely wrong",
}

SYSTEM = (
    "You compare pairs of passages from one knowledge base and say how each pair relates. "
    "For every pair, choose one stance: none (unrelated or about different things), "
    "complementary (consistent, each adds detail), conflicting (they state different facts "
    "about the same thing), opinions (they recommend or judge differently), outdated (one "
    "states something the other replaced; say which is newer only from the dates given), "
    "misinformation (one is clearly wrong given the other). Give a probability from 0 to 1 "
    "that the stance is right, and when they disagree, the disputed point in under 20 words. "
    'Reply with JSON only: {"pairs": [{"pair": 1, "stance": "...", "probability": 0.0, '
    '"claim": "..."}]}'
)


def pair_key(a_hash: str, b_hash: str) -> str:
    """The ledger's key for two passages: order-free, content-addressed."""

    first, second = sorted((str(a_hash), str(b_hash)))
    return hashlib.sha256(f"{first}|{second}".encode()).hexdigest()


def _hash(row: dict[str, Any]) -> str:
    return str(
        row.get("text_hash") or hashlib.sha256(str(row.get("text") or "").encode()).hexdigest()
    )


def _candidates(citations: list[dict[str, Any]], max_pairs: int) -> list[dict[str, Any]]:
    """One citation per document, the used ones first, few enough for ``max_pairs``."""

    usable = [
        c
        for c in citations
        if isinstance(c, dict)
        and c.get("chunk_id")
        and not c.get("memory")
        and c.get("origin") not in {"attachment", "live"}
        and c.get("type") != "web_page"
    ]
    used = [c for c in usable if c.get("used")]
    pool = used if len(used) >= 2 else usable
    documents = 2
    while documents * (documents + 1) // 2 <= max_pairs:
        documents += 1
    picked: list[dict[str, Any]] = []
    seen: set[tuple[Any, Any]] = set()
    for citation in pool:
        where = (citation.get("source_id"), citation.get("relative_path"))
        if where in seen:
            continue
        seen.add(where)
        picked.append(citation)
        if len(picked) == documents:
            break
    return picked


def _chunks(state: Any, chunk_ids: list[str]) -> dict[str, dict[str, Any]]:
    if not chunk_ids:
        return {}
    marks = ",".join("?" for _ in chunk_ids)
    rows = state.rows(
        "SELECT c.id, c.text, c.text_hash, c.artifact_id, a.mtime, a.last_indexed_at "
        f"FROM chunks c LEFT JOIN artifacts a ON a.id = c.artifact_id WHERE c.id IN ({marks})",
        tuple(chunk_ids),
    )
    return {str(r["id"]): dict(r) for r in rows}


def _ledger(state: Any, kb_id: str, keys: list[str]) -> dict[str, dict[str, Any]]:
    if not keys:
        return {}
    marks = ",".join("?" for _ in keys)
    rows = state.rows(
        "SELECT s.*, r.action AS resolution FROM evidence_stances s "
        "LEFT JOIN conflict_resolutions r ON r.kb_id = s.kb_id AND r.pair_key = s.pair_key "
        f"WHERE s.kb_id = ? AND s.pair_key IN ({marks})",
        (kb_id, *keys),
    )
    return {str(r["pair_key"]): dict(r) for r in rows}


def _quote(text: str, limit: int) -> str:
    flat = " ".join(str(text or "").split())
    return flat if len(flat) <= limit else flat[:limit].rstrip() + "…"


def _judge(
    llm: Any, question: str, pairs: list[tuple[dict, dict, dict, dict]], settings: Any
) -> dict[int, dict[str, Any]]:
    """One call over every unjudged pair; ``{pair number: verdict}``."""

    from pheasant.assistant import replies

    lines = [f"Question being answered: {question}", ""]
    for number, (a_cite, a_row, b_cite, b_row) in enumerate(pairs, start=1):
        lines.append(f"Pair {number}")
        for label, cite, row in (("A", a_cite, a_row), ("B", b_cite, b_row)):
            when = row.get("mtime") or row.get("last_indexed_at") or "unknown date"
            lines.append(
                f"{label}: {cite.get('relative_path') or cite.get('title')} (dated {when})\n"
                + _quote(row.get("text") or cite.get("snippet") or "", settings.passage_chars)
            )
        lines.append("")
    raw = llm.complete(
        SYSTEM,
        "\n".join(lines),
        max_output_tokens=int(settings.max_output_tokens),
        json_mode=True,
    )
    parsed = replies.json_object(raw) or {}
    verdicts: dict[int, dict[str, Any]] = {}
    for item in parsed.get("pairs") or []:
        if not isinstance(item, dict):
            continue
        try:
            number = int(item.get("pair"))
            probability = max(0.0, min(1.0, float(item.get("probability") or 0.0)))
        except (TypeError, ValueError):
            continue
        stance = str(item.get("stance") or "").strip().lower()
        if stance not in STANCES or not 1 <= number <= len(pairs):
            continue
        claim = " ".join(str(item.get("claim") or "").split())[:300] or None
        verdicts[number] = {"stance": stance, "probability": probability, "claim": claim}
    return verdicts


def _date(value: Any) -> str | None:
    if not value:
        return None
    text = str(value)
    try:
        return (
            datetime.fromisoformat(text.replace("Z", "+00:00"))
            .astimezone(UTC)
            .isoformat(timespec="seconds")
        )
    except ValueError:
        return text


def _short_date(value: str | None) -> str:
    if not value:
        return "undated"
    try:
        return datetime.fromisoformat(value).strftime("%b %-d, %Y")
    except ValueError:
        return value


def date_citations(state: Any, citations: list[dict[str, Any]]) -> None:
    """``modified_at`` and ``indexed_at`` on each citation of a file, in place."""

    chunk_ids = [str(c["chunk_id"]) for c in citations if isinstance(c, dict) and c.get("chunk_id")]
    rows = _chunks(state, sorted(set(chunk_ids)))
    for citation in citations:
        row = rows.get(str(citation.get("chunk_id") or "")) if isinstance(citation, dict) else None
        if row is not None:
            citation["modified_at"] = _date(row.get("mtime"))
            citation["indexed_at"] = _date(row.get("last_indexed_at"))


def check(
    payload: dict[str, Any],
    *,
    state: Any,
    kb_id: str,
    settings: Any,
    llm: Any,
) -> dict[str, Any]:
    """The ``conflicts`` block for a finished answer; notes the answer in place."""

    started = time.monotonic()
    citations = [c for c in payload.get("citations") or [] if isinstance(c, dict)]
    date_citations(state, citations)
    block: dict[str, Any] = {"mode": "on", "checked": 0, "judged": 0, "reused": 0, "pairs": []}
    picked = _candidates(citations, int(settings.max_pairs))
    if len(picked) < 2:
        block["skipped"] = "fewer than two cited documents"
        return block
    rows = _chunks(state, [str(c["chunk_id"]) for c in picked])
    pairs: list[tuple[str, dict, dict, dict, dict]] = []
    for i, a_cite in enumerate(picked):
        for b_cite in picked[i + 1 :]:
            a_row, b_row = rows.get(str(a_cite["chunk_id"])), rows.get(str(b_cite["chunk_id"]))
            if a_row is None or b_row is None:
                continue
            pairs.append((pair_key(_hash(a_row), _hash(b_row)), a_cite, a_row, b_cite, b_row))
    pairs = pairs[: int(settings.max_pairs)]
    block["checked"] = len(pairs)
    known = _ledger(state, kb_id, [p[0] for p in pairs])
    fresh = [p for p in pairs if p[0] not in known]
    block["reused"] = len(pairs) - len(fresh)
    if fresh and llm is None:
        block["skipped"] = "no model connected"
    elif fresh:
        try:
            verdicts = _judge(
                llm,
                str(payload.get("search_question") or payload.get("question") or ""),
                [(a, ar, b, br) for _k, a, ar, b, br in fresh],
                settings,
            )
        except Exception as exc:  # a failed judgement never costs the answer
            logger.info("conflict check failed: %s", exc)
            verdicts = {}
            block["skipped"] = f"the judgement failed ({type(exc).__name__})"
        now = datetime.now(UTC).isoformat(timespec="seconds")
        written: list[tuple[Any, ...]] = []
        for number, (key, a_cite, a_row, b_cite, b_row) in enumerate(fresh, start=1):
            verdict = verdicts.get(number)
            if verdict is None:
                continue
            record = {
                "pair_key": key,
                "stance": verdict["stance"],
                "probability": verdict["probability"],
                "claim": verdict["claim"],
                "a_chunk": a_cite["chunk_id"],
                "b_chunk": b_cite["chunk_id"],
                "a_document": a_row.get("artifact_id"),
                "b_document": b_row.get("artifact_id"),
                "a_source": a_cite.get("source_id"),
                "b_source": b_cite.get("source_id"),
                "a_path": a_cite.get("relative_path"),
                "b_path": b_cite.get("relative_path"),
                "a_quote": _quote(a_row.get("text") or "", 400),
                "b_quote": _quote(b_row.get("text") or "", 400),
                "model": getattr(llm, "model_id", None) or getattr(llm, "model", None),
                "resolution": None,
            }
            known[key] = record
            written.append(
                (kb_id, *(record[k] for k in _COLUMNS), now),
            )
        block["judged"] = len(written)
        _write(state, written)
    for key, a_cite, a_row, b_cite, b_row in pairs:
        verdict = known.get(key)
        if not verdict or verdict.get("stance") not in SHOWN:
            continue
        if float(verdict.get("probability") or 0.0) < float(settings.threshold):
            continue
        if verdict.get("resolution") == "dismiss":
            continue
        block["pairs"].append(_shown(key, verdict, a_cite, a_row, b_cite, b_row))
    block["seconds"] = round(time.monotonic() - started, 3)
    _note(payload, block["pairs"])
    return block


_COLUMNS = (
    "pair_key",
    "stance",
    "probability",
    "claim",
    "a_chunk",
    "b_chunk",
    "a_document",
    "b_document",
    "a_source",
    "b_source",
    "a_path",
    "b_path",
    "a_quote",
    "b_quote",
    "model",
)


def _write(state: Any, rows: list[tuple[Any, ...]]) -> None:
    """One batched insert: the only write this check makes."""

    if not rows:
        return
    columns = ", ".join(("kb_id", *_COLUMNS, "judged_at"))
    marks = ", ".join("?" for _ in range(len(_COLUMNS) + 2))
    try:
        state.backend.executemany(
            f"INSERT INTO evidence_stances({columns}) VALUES({marks}) "
            "ON CONFLICT(kb_id, pair_key) DO NOTHING",
            rows,
        )
        state.backend.commit()
    except Exception:  # the ledger is a cache: a lost write costs one more call
        logger.warning("could not keep conflict verdicts", exc_info=True)


def _side(cite: dict[str, Any], row: dict[str, Any], quote: str | None) -> dict[str, Any]:
    return {
        "index": cite.get("index"),
        "source": cite.get("source_id"),
        "path": cite.get("relative_path"),
        "title": cite.get("title"),
        "quote": quote or _quote(row.get("text") or "", 400),
        "modified_at": _date(row.get("mtime")),
        "indexed_at": _date(row.get("last_indexed_at")),
    }


def _shown(
    key: str, verdict: dict[str, Any], a_cite: dict, a_row: dict, b_cite: dict, b_row: dict
) -> dict[str, Any]:
    a = _side(
        a_cite,
        a_row,
        verdict.get("a_quote") if verdict.get("a_chunk") == a_cite.get("chunk_id") else None,
    )
    b = _side(
        b_cite,
        b_row,
        verdict.get("b_quote") if verdict.get("b_chunk") == b_cite.get("chunk_id") else None,
    )
    newer = None
    a_when, b_when = a["modified_at"] or a["indexed_at"], b["modified_at"] or b["indexed_at"]
    if a_when and b_when and a_when != b_when:
        newer = "a" if a_when > b_when else "b"
    stance = str(verdict.get("stance"))
    return {
        "id": key,
        "type": stance,
        "label": LABELS.get(stance, stance),
        "probability": round(float(verdict.get("probability") or 0.0), 3),
        "claim": verdict.get("claim"),
        "a": a,
        "b": b,
        "newer": newer,
        "status": "resolved" if verdict.get("resolution") else "open",
    }


def _note(payload: dict[str, Any], shown: list[dict[str, Any]]) -> None:
    """One sentence under the answer naming the first open disagreement."""

    open_pairs = [p for p in shown if p["status"] == "open"]
    if not open_pairs or not payload.get("answer"):
        return
    pair = open_pairs[0]
    a, b = pair["a"], pair["b"]
    parts = [
        f"[{side['index']}] ({_short_date(side['modified_at'] or side['indexed_at'])})"
        for side in (a, b)
    ]
    sentence = f"Sources disagree ({pair['label']}): {parts[0]} and {parts[1]}"
    if pair["newer"]:
        sentence += f"; [{(a if pair['newer'] == 'a' else b)['index']}] is newer"
    more = len(open_pairs) - 1
    if more:
        sentence += f", and {more} more pair{'s' if more > 1 else ''} disagree"
    payload["answer"] = f"{payload['answer']}\n\n_{sentence}._"


def as_json(block: dict[str, Any]) -> str:  # pragma: no cover - debugging aid
    return json.dumps(block, indent=2, sort_keys=True)
