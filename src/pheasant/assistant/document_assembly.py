from __future__ import annotations

import logging
import math
import re
from typing import Any

from pheasant.search import media_hits
from pheasant.search.media_hits import is_recording

logger = logging.getLogger(__name__)

CODE_EXTENSIONS = frozenset(
    {
        ".py",
        ".pyi",
        ".js",
        ".jsx",
        ".ts",
        ".tsx",
        ".java",
        ".go",
        ".rs",
        ".rb",
        ".cs",
        ".cpp",
        ".cc",
        ".c",
        ".h",
        ".hpp",
        ".swift",
        ".kt",
        ".scala",
        ".php",
        ".sh",
        ".bash",
        ".ps1",
        ".sql",
        ".r",
        ".m",
        ".lua",
        ".pl",
        ".yaml",
        ".yml",
        ".toml",
        ".json",
        ".ini",
        ".cfg",
        ".env",
        ".tf",
        ".dockerfile",
        ".gradle",
        ".proto",
        ".graphql",
    }
)

LARGE_FILE_BYTES = 40_000

ADJACENT_CHUNKS = 1

QUESTION_ANCHORS = 2

QUESTION_ANCHOR_RATIO = 0.5

MAX_QUESTION_TERMS = 12

DOCUMENT_FRAMING = frozenset(
    """
    say says said article articles page pages post posts blog guide guides
    section sections chapter chapters cover covers covered discuss discusses
    discussed mention mentions mentioned talk talks write writes written
    according regarding summary summarize summarise
    """.split()
)

FUNCTION_WORDS = frozenset(
    """
    a an the this that these those there here it its
    i we you me my our your us they them their
    is are was were be been being am do does did doing done
    have has had having can could should would will shall may might must
    of to in on at by for from with without into onto about across over under
    and or not but if then than as so such via per
    what which who whom whose when where why how
    """.split()
)


def question_terms(question: str | None, stopwords: frozenset[str]) -> list[str]:
    words = re.findall(r"[a-z0-9]+(?:['’][a-z]+)?", (question or "").lower())
    content = {word for word in words if len(word) > 1 and word not in stopwords} - DOCUMENT_FRAMING
    phrasal = {
        word for word in words if len(word) > 1 and word not in FUNCTION_WORDS
    } - DOCUMENT_FRAMING
    terms = list(dict.fromkeys(word for word in words if word in content))
    pairs = [
        f"{first} {second}"
        for first, second in zip(words, words[1:], strict=False)
        if first in phrasal and second in phrasal and (first in content or second in content)
    ]
    return list(dict.fromkeys([*pairs, *terms]))[:MAX_QUESTION_TERMS]


def question_anchors(
    counts: list[list[int]],
    lengths: list[int],
    exclude: set[int],
    *,
    limit: int = QUESTION_ANCHORS,
) -> list[int]:
    total = len(counts)
    if total < 2 or not counts or not counts[0]:
        return []
    average = (sum(lengths) / total) or 1.0
    frequency = [sum(1 for row in counts if row[j] > 0) for j in range(len(counts[0]))]
    scores: list[tuple[float, int]] = []
    for index, (row, length) in enumerate(zip(counts, lengths, strict=True)):
        norm = 1.2 * (0.25 + 0.75 * (length or average) / average)
        score = 0.0
        for j, tf in enumerate(row):
            if tf <= 0 or frequency[j] >= total:
                continue
            idf = math.log(1 + (total - frequency[j] + 0.5) / (frequency[j] + 0.5))
            score += idf * tf * 2.2 / (tf + norm)
        if score > 0:
            scores.append((score, index))
    scores.sort(key=lambda item: (-item[0], item[1]))
    if not scores:
        return []
    best = scores[0][0]
    chosen: list[int] = []
    for score, index in scores:
        if len(chosen) >= limit or score < best * QUESTION_ANCHOR_RATIO:
            break
        if index not in exclude:
            chosen.append(index)
    return chosen


def _is_code(relative_path: str | None, language: str | None) -> bool:
    if language:
        return True
    if not relative_path:
        return False
    suffix = relative_path[relative_path.rfind(".") :].lower() if "." in relative_path else ""
    name = relative_path.rsplit("/", 1)[-1].lower()
    return suffix in CODE_EXTENSIONS or name in ("dockerfile", "makefile")


def _reassemble(
    rows: list,
    anchor_ids: set[str],
    allowance: int,
    *,
    focused: bool = False,
) -> tuple[str, int, bool]:
    blocks: list[str] = []
    for row in rows:
        label_bits = []
        if row["start_line"] is not None and row["end_line"] is not None:
            label_bits.append(f"lines {row['start_line']}-{row['end_line']}")
        heading = str(row["heading_path"] or "").strip()
        if heading:
            label_bits.append(heading)
        label = f"--- {' · '.join(label_bits)} ---\n" if label_bits else ""
        blocks.append(label + str(row["text"] or ""))

    anchors = [i for i, row in enumerate(rows) if str(row["id"]) in anchor_ids]

    if focused:
        wanted = {0}
        for anchor in anchors:
            for offset in range(-ADJACENT_CHUNKS, ADJACENT_CHUNKS + 1):
                if 0 <= anchor + offset < len(rows):
                    wanted.add(anchor + offset)
        order = sorted(wanted)
    else:
        total = sum(len(block) + 2 for block in blocks)
        if total <= allowance:
            return "\n\n".join(blocks), len(blocks), False
        order = [0, *anchors]
        for anchor in anchors:
            for offset in (1, -1, 2, -2):
                if 0 <= anchor + offset < len(rows):
                    order.append(anchor + offset)
        order.extend(range(len(rows)))

    chosen: set[int] = set()
    spent = 0
    for index in order:
        if index in chosen:
            continue
        cost = len(blocks[index]) + 2
        if spent + cost > allowance:
            continue
        chosen.add(index)
        spent += cost
    if not chosen:
        return blocks[order[0]][:allowance], 1, True

    parts: list[str] = []
    previous = -1
    for index in sorted(chosen):
        gap = index - previous - 1
        if gap > 0 and previous >= 0:
            parts.append(f"--- … {gap} chunk(s) omitted … ---")
        parts.append(blocks[index])
        previous = index
    if previous < len(rows) - 1:
        parts.append(f"--- … {len(rows) - 1 - previous} chunk(s) omitted … ---")
    return "\n\n".join(parts), len(chosen), len(chosen) < len(rows)


def _chunk_label(row: Any) -> str:
    label_bits = []
    if row["start_line"] is not None and row["end_line"] is not None:
        label_bits.append(f"lines {row['start_line']}-{row['end_line']}")
    heading = str(row["heading_path"] or "").strip()
    if heading:
        label_bits.append(heading)
    return f"--- {' · '.join(label_bits)} ---\n" if label_bits else ""


def _descriptor_selection(
    rows: list[Any],
    anchor_ids: set[str],
    allowance: int,
    *,
    focused: bool,
    question_positions: list[int] | None = None,
) -> tuple[list[int], bool, bool]:
    lengths = [len(_chunk_label(row)) + int(row["text_length"] or 0) for row in rows]
    anchors = [i for i, row in enumerate(rows) if str(row["id"]) in anchor_ids]
    extra = [i for i in (question_positions or []) if 0 <= i < len(rows) and i not in anchors]
    if extra:
        if not focused and sum(length + 2 for length in lengths) <= allowance:
            return list(range(len(rows))), False, True
        order = [0, *anchors, *extra]
        offsets = range(-ADJACENT_CHUNKS, ADJACENT_CHUNKS + 1) if focused else (1, -1, 2, -2)
        for position in anchors:
            for offset in offsets:
                if 0 <= position + offset < len(rows):
                    order.append(position + offset)
        if not focused:
            order.extend(range(len(rows)))
    elif focused:
        wanted = {0}
        for anchor in anchors:
            for offset in range(-ADJACENT_CHUNKS, ADJACENT_CHUNKS + 1):
                if 0 <= anchor + offset < len(rows):
                    wanted.add(anchor + offset)
        order = sorted(wanted)
    else:
        if sum(length + 2 for length in lengths) <= allowance:
            return list(range(len(rows))), False, True
        order = [0, *anchors]
        for anchor in anchors:
            for offset in (1, -1, 2, -2):
                if 0 <= anchor + offset < len(rows):
                    order.append(anchor + offset)
        order.extend(range(len(rows)))

    chosen: list[int] = []
    spent = 0
    for index in order:
        if index in chosen:
            continue
        cost = lengths[index] + 2
        if spent + cost <= allowance:
            chosen.append(index)
            spent += cost
    if not chosen and order:
        return [order[0]], True, False
    return sorted(chosen), len(chosen) < len(rows), False


def _selected_output_length(
    rows: list[Any],
    selected: list[int],
    text_limits: dict[str, int],
    allowance: int,
    *,
    truncated: bool,
    all_fit: bool,
) -> int:
    if not selected:
        return 0
    block_lengths = {
        index: len(_chunk_label(rows[index]))
        + min(int(rows[index]["text_length"] or 0), text_limits[str(rows[index]["id"])])
        for index in selected
    }
    if all_fit:
        return sum(block_lengths.values()) + 2 * max(0, len(selected) - 1)
    if (
        truncated
        and len(selected) == 1
        and len(_chunk_label(rows[selected[0]])) + int(rows[selected[0]]["text_length"] or 0)
        > allowance
    ):
        return allowance
    parts: list[int] = []
    previous = -1
    for index in selected:
        gap = index - previous - 1
        if gap > 0 and previous >= 0:
            parts.append(len(f"--- … {gap} chunk(s) omitted … ---"))
        parts.append(block_lengths[index])
        previous = index
    if previous < len(rows) - 1:
        parts.append(len(f"--- … {len(rows) - 1 - previous} chunk(s) omitted … ---"))
    return sum(parts) + 2 * max(0, len(parts) - 1)


def _reassemble_selected(
    rows: list[Any],
    selected: list[int],
    texts: dict[str, str],
    allowance: int,
    *,
    truncated: bool,
    all_fit: bool,
) -> tuple[str, int, bool]:
    blocks = [_chunk_label(row) + str(texts.get(str(row["id"]), "")) for row in rows]
    if all_fit:
        return "\n\n".join(blocks), len(blocks), False
    if truncated and len(selected) == 1 and len(blocks[selected[0]]) > allowance:
        return blocks[selected[0]][:allowance], 1, True
    parts: list[str] = []
    previous = -1
    for index in selected:
        gap = index - previous - 1
        if gap > 0 and previous >= 0:
            parts.append(f"--- … {gap} chunk(s) omitted … ---")
        parts.append(blocks[index])
        previous = index
    if previous < len(rows) - 1:
        parts.append(f"--- … {len(rows) - 1 - previous} chunk(s) omitted … ---")
    return "\n\n".join(parts), len(selected), truncated


def document_descriptors(
    config: Any, state: Any, artifact_ids: list[str], question: str | None
) -> dict[str, list[Any]]:
    marks = ",".join("?" * len(artifact_ids))
    hidden = media_hits.left_out(config, state, artifact_ids, question or "")
    found: dict[str, list[Any]] = {}
    for row in state.rows(
        "SELECT artifact_id, id, chunk_index, heading_path, start_line, end_line, "
        "LENGTH(text) AS text_length "
        f"FROM chunks WHERE artifact_id IN ({marks}) ORDER BY artifact_id, chunk_index",
        tuple(artifact_ids),
    ):
        if str(row["id"]) not in hidden:
            found.setdefault(str(row["artifact_id"]), []).append(row)
    return found


CONTENT_DEFAULTS: dict[str, Any] = {
    "include_full_content": True,
    "passage_chars": 6000,
    "code_passage_chars": 24_000,
    "large_file_bytes": 40_000,
    "context_budget_chars": 60_000,
}


def moment_documents(retriever: Any, citations: list[dict]) -> dict[int, Any]:
    from pheasant.assistant.retrieval import Document

    wanted = {
        str(c["chunk_id"]): c
        for c in citations
        if c.get("chunk_id") and is_recording(c.get("place"))
    }
    state = getattr(retriever, "state", None)
    if not wanted or state is None:
        return {}
    rows = state.rows(
        "SELECT id, text FROM chunks WHERE id = ANY(?::text[])",
        (list(wanted),),
    )
    return {
        wanted[str(row["id"])]["index"]: Document(
            node_id=str(wanted[str(row["id"])]["node_id"]), text=str(row["text"])
        )
        for row in rows
    }


def hydrate_citations(
    retriever: Any,
    citations: list[dict],
    options: dict | None = None,
    *,
    question: str | None = None,
) -> dict:
    settings = {**CONTENT_DEFAULTS, **(options or {})}
    if not settings.get("include_full_content") or retriever is None or not citations:
        return {}

    node_ids: list[str] = []
    anchors: dict[str, list[str]] = {}
    first_citation: dict[str, int] = {}
    moments = moment_documents(retriever, citations)
    for citation in citations:
        node_id = citation.get("node_id")
        if not node_id or citation["index"] in moments:
            continue
        if node_id not in first_citation:
            first_citation[node_id] = citation["index"]
            node_ids.append(node_id)
        if citation.get("chunk_id"):
            anchors.setdefault(node_id, []).append(str(citation["chunk_id"]))

    if not node_ids:
        return moments
    allowances: dict[str, int] = {}
    if settings.get("scale_document_chars"):
        base = int(settings["passage_chars"])
        per_passage = int(settings.get("chars_per_passage") or 4000)
        allowances = {
            node_id: max(base, len(anchors.get(node_id, ())) * per_passage) for node_id in node_ids
        }
    try:
        documents = retriever.documents(
            node_ids,
            anchors=anchors,
            max_chars=int(settings["passage_chars"]),
            code_max_chars=int(settings["code_passage_chars"]),
            large_file_bytes=int(settings["large_file_bytes"]),
            budget_chars=int(settings["context_budget_chars"]),
            **({"allowances": allowances} if allowances else {}),
            **({"question": question} if question else {}),
        )
    except Exception:  # pragma: no cover - degrade to snippets, never fail
        logger.debug("could not hydrate citation content", exc_info=True)
        return moments
    return moments | {
        first_citation[node_id]: document
        for node_id, document in documents.items()
        if node_id in first_citation
    }


def reading_question(state: Any) -> str:
    return str(state.get("search_question") or state.get("question") or "")


def read_detail(documents: dict) -> str:
    whole = sum(1 for doc in documents.values() if not doc.truncated)
    if whole == len(documents):
        return f"read {len(documents)} file(s) in full from their chunks"
    found = sum(getattr(doc, "question_chunks", 0) for doc in documents.values())
    also = f"; {found} passage(s) found by the question inside them" if found else ""
    excerpted = len(documents) - whole
    return f"read {len(documents)} file(s) from their chunks ({excerpted} excerpted{also})"
