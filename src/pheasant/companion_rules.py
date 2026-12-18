"""Conservative English extraction from complete, independently citable lines."""

import hashlib
import re
from collections import defaultdict, deque
from pathlib import PurePosixPath
from typing import Any

VERSION = "definition-default-v1"
_SUBJECT = r"[A-Za-zΑ-Ωα-ω][\w-]*(?: [\w-]+){0,6}"
_DEFAULT = re.compile(
    rf"(?P<subject>{_SUBJECT}) defaults to (?P<value>\d+(?:\.\d+)?"
    r"(?: milliseconds?| seconds?| minutes?| hours?| days?| bytes?| MB| GB|%)?|true|false)\."
)
_DEFINE = re.compile(
    rf"(?P<subject>{_SUBJECT}) (?:is defined as|refers to) "
    r"(?P<value>[\w][\w ,’'()/-]{2,230})\."
)
_SKIP = re.compile(
    r"(?i)(?:^|/)(?:vendor|generated|dist|node_modules|third_party|\.git)(?:/|$)"
    r"|password|secret|api[_ -]?key|access[_ -]?token|private[_ -]?key"
)


def _digest(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def valid_span(evidence: dict, text: str) -> bool:
    """Resolve half-open UTF-8 offsets, rejecting partial characters and clipping."""
    try:
        loc = evidence["locator"]
        start, end = loc["start"], loc["end"]
        raw = text.encode()
        if not (
            loc["unit"] == "utf8_byte"
            and loc["kind"] == "text_span"
            and type(start) is int
            and type(end) is int
            and 0 <= start < end <= len(raw)
        ):
            return False
        span = raw[start:end]
        span.decode()
        return _digest(span) == evidence["span_digest"]
    except (KeyError, TypeError, UnicodeError):
        return False


def _extract(line: str) -> tuple[str, str, str] | None:
    if _SKIP.search(line):
        return None
    match = _DEFAULT.fullmatch(line) or _DEFINE.fullmatch(line)
    if not match:
        return None
    subject, value = match.groups()
    if re.search(
        r"(?i)\b(it|that|this|he|she|they|there|what|which|when|if|unless|not|never|"
        r"may|must|should|might|can|could|would|will|also|sometimes|usually|however)\b",
        subject,
    ):
        return None
    if match.re is _DEFAULT:
        return "default", subject, value
    if len(value.split()) < 3 or value.lower() in {"a related topic", "a possible option"}:
        return None
    return "definition", subject, value


def generate(
    artifact_id: str, revision: str, path: str, chunks: list[dict]
) -> tuple[str, list[dict[str, Any]]]:
    """Round-robin sections. Conflicting values abstain instead of choosing one."""
    path = path.replace("\\", "/")
    if _SKIP.search(path) or (
        not path.startswith(("http://", "https://"))
        and PurePosixPath(path).suffix.lower()
        not in {".md", ".markdown", ".txt", ".rst", ".pdf", ".epub", ".docx", ".html", ".htm"}
    ):
        return "unsupported", []
    if not any(c["text"].strip() for c in chunks):
        return "unsupported", []
    groups: dict[str, deque] = defaultdict(deque)
    values: dict[tuple[str, str], set[str]] = defaultdict(set)
    deferred = len(chunks) > 256
    for chunk in chunks[:256]:
        section = chunk.get("section") or ""
        text = chunk["text"]
        if len(text) > 65536:
            deferred = True
            continue
        offset = 0
        for raw in text.splitlines(keepends=True):
            start = offset
            offset += len(raw.encode())
            line = raw.rstrip("\r\n")
            result = _extract(line) if len(line) <= 320 else None
            if not result:
                continue
            kind, subject, value = result
            key = (kind, subject)
            if value in values[key]:
                continue
            values[key].add(value)
            groups[section].append((key, value, chunk["chunk_id"], start, line))
    rows = []
    while groups:
        for section in list(groups):
            key, value, chunk_id, start, line = groups[section].popleft()
            if not groups[section]:
                del groups[section]
            if len(values[key]) != 1:
                continue
            if len(rows) == 32:
                return "budget_deferred", rows
            kind, subject = key
            question = (
                f"What is the default value of {subject}?"
                if kind == "default"
                else f"What does {subject} mean?"
            )
            span = line.encode()
            digest = _digest(span)
            identity = _digest(f"{artifact_id}\0{kind}\0{subject}".encode())[7:]
            rows.append(
                {
                    "schema": "pheasant.question-companion.v1",
                    "id": "q_" + identity,
                    "label_revision": 1,
                    "answer_revision": _digest(f"{identity}\0{value}".encode()),
                    "evidence_revision": _digest(
                        f"{revision}\0{chunk_id}\0{start}\0{digest}\0{VERSION}".encode()
                    ),
                    "section": section,
                    "question": question,
                    "minimal_answer": value,
                    "kind": kind,
                    "language": "en",
                    "fidelity": "machine_checked",
                    "generation": {"method": "rules", "version": VERSION},
                    "validation": {
                        "method": "literal_grammar",
                        "version": VERSION,
                        "decision": "supported",
                    },
                    "evidence": [
                        {
                            "chunk_id": chunk_id,
                            "span_digest": digest,
                            "locator": {
                                "kind": "text_span",
                                "unit": "utf8_byte",
                                "start": start,
                                "end": start + len(span),
                            },
                        }
                    ],
                }
            )
    if deferred:
        return "budget_deferred", rows
    return ("ready" if rows else "no_supported_questions"), rows
