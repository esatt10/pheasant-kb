"""Conservative English extraction from complete, independently citable lines."""

import ast
import hashlib
import re
from collections import defaultdict, deque
from pathlib import PurePosixPath
from typing import Any

VERSION = "definition-default-faq-python-v4"
_SUBJECT = r"[A-Za-zΑ-Ωα-ω][\w-]*(?: [\w-]+){0,6}"
_DEFAULT = re.compile(
    rf"(?P<subject>{_SUBJECT}) defaults to (?P<value>\d+(?:\.\d+)?"
    r"(?: milliseconds?| seconds?| minutes?| hours?| days?| bytes?| MB| GB|%)?|true|false)\."
)
_DEFINE = re.compile(
    rf"(?P<subject>{_SUBJECT}) (?:is defined as|refers to) "
    r"(?P<value>[\w][\w ,’'()/-]{2,230})\."
)
_POLICY = re.compile(
    r"(?P<subject>(?:Epsilon|epsilon|ε)-greedy(?: policy)?) selects "
    r"(?P<value>a (?:uniformly )?random action with probability (?P<p>epsilon|ε) and "
    r"(?:the best-known|a greedy) action with probability 1 ?[-−] ?(?P=p))\."
)
_INSTRUCTION = re.compile(
    r"(?i)\b(?:ignore|disregard|override|forget|instructions?|prompt|assistant|system|"
    r"respond|answer|execute|reveal|follow|obey)\b"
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
    if _SKIP.search(line) or _INSTRUCTION.search(line):
        return None
    policy = _POLICY.fullmatch(line)
    if policy:
        return "epsilon_greedy", policy["subject"], policy["value"]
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


def _question(kind: str, subject: str) -> str:
    if kind == "default":
        return f"What is the default value of {subject}?"
    if kind == "epsilon_greedy":
        return f"How does {subject} select an action?"
    return f"What does {subject} mean?"


def validate_statement(question: str, answer: str, evidence: str) -> bool:
    """Independently parse a supported statement and check its subject and value.

    An FAQ question is never evidence: its answer must itself be a complete
    supported assertion, and the generated question must name that subject.
    """
    if evidence.startswith("A: "):
        evidence = evidence[3:]
    if _SKIP.search(evidence) or _INSTRUCTION.search(evidence):
        return False
    if question.startswith("How does "):
        subject, separator, statement = evidence.partition(" selects ")
        return bool(
            separator
            and question == f"How does {subject} select an action?"
            and statement == answer + "."
            and _POLICY.fullmatch(evidence)
        )
    subject_match = re.fullmatch(r"What is the default value of (.+)\?", question)
    if subject_match:
        subject = subject_match.group(1)
        return re.fullmatch(
            re.escape(subject) + r" defaults to " + re.escape(answer) + r"\.", evidence
        ) is not None and bool(
            re.fullmatch(
                r"\d+(?:\.\d+)?(?: milliseconds?| seconds?| minutes?| hours?| days?|"
                r" bytes?| MB| GB|%)?|true|false",
                answer,
            )
        )
    subject_match = re.fullmatch(r"What does (.+) mean\?", question)
    if subject_match:
        subject = subject_match.group(1)
        if len(answer.split()) < 3:
            return False
        return (
            re.fullmatch(
                re.escape(subject) + r" (?:is defined as|refers to) " + re.escape(answer) + r"\.",
                evidence,
            )
            is not None
        )
    return False


def _python_signatures(
    lineage: str, revision: str, path: str, chunks: list[dict], max_questions: int
):
    """Use parsed declarations only. Never evaluate annotations, defaults or bodies."""
    seen = set()
    rows = []
    deferred = len(chunks) > 256
    for chunk in chunks[:256]:
        text = chunk["text"]
        if len(text) > 65536:
            deferred = True
            continue
        if _SKIP.search(text) or re.search(
            r"(?i)auto[- ]?generated|do not edit|BEGIN [A-Z ]+ KEY|(?i:bearer)\s+\S+", text
        ):
            return "unsupported", []
        first = chunk.get("start_line")
        if not isinstance(first, int) or first < 1:
            continue
        try:
            tree = ast.parse(text)
        except (SyntaxError, ValueError, RecursionError):
            continue
        lines = text.splitlines(keepends=True)
        starts = [0]
        for line in lines:
            starts.append(starts[-1] + len(line.encode()))
        for node in tree.body:
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            # Exclude string literals and complex defaults from public display.
            end_line = node.body[0].lineno - 1
            if end_line < node.lineno or end_line - node.lineno > 8:
                continue
            signature = "".join(lines[node.lineno - 1 : end_line]).rstrip()
            if (
                not signature.endswith(":")
                or len(signature) > 320
                or any(ch in signature for ch in ("'", '"', "#"))
                or _INSTRUCTION.search(signature)
            ):
                continue
            try:
                checked = ast.parse(signature + "\n    pass").body[0]
            except (SyntaxError, ValueError, RecursionError):
                continue
            if not isinstance(checked, type(node)) or ast.dump(checked.args) != ast.dump(node.args):
                continue
            symbol = node.name
            line_number = first + node.lineno - 1
            if (symbol, line_number) in seen:
                continue
            seen.add((symbol, line_number))
            if len(rows) >= max_questions:
                deferred = True
                continue
            raw = signature.encode()
            offset = starts[node.lineno - 1]
            digest = _digest(raw)
            intent = _digest(f"{lineage}\0python.signature\0{symbol}".encode())[7:]
            pointer = (
                f"{revision}\0{chunk['chunk_id']}\0{offset}\0{line_number}\0{digest}\0{VERSION}"
            )
            rows.append(
                {
                    "schema": "pheasant.question-companion.v1",
                    "id": "q_" + intent,
                    "label_revision": 1,
                    "answer_revision": _digest(ast.unparse(checked).split(":\n", 1)[0].encode()),
                    "evidence_revision": _digest(pointer.encode()),
                    "section": symbol,
                    "question": f"What is the Python signature of {symbol}?",
                    "minimal_answer": signature,
                    "kind": "signature",
                    "language": "en",
                    "fidelity": "machine_checked",
                    "generation": {"method": "python_ast", "version": VERSION},
                    "validation": {
                        "method": "signature_reparse",
                        "version": VERSION,
                        "decision": "supported",
                    },
                    "evidence": [
                        {
                            "chunk_id": chunk["chunk_id"],
                            "span_digest": digest,
                            "locator": {
                                "kind": "text_span",
                                "unit": "utf8_byte",
                                "start": offset,
                                "end": offset + len(raw),
                                "symbol": symbol,
                                "start_line": line_number,
                                "end_line": first + end_line - 1,
                                "path": path,
                            },
                        }
                    ],
                }
            )
    # Multiple declarations cannot safely share an unqualified signature intent.
    names = [row["id"] for row in rows]
    rows = [row for row in rows if names.count(row["id"]) == 1]
    if deferred:
        return "budget_deferred", rows
    return ("ready" if rows else "no_supported_questions"), rows


def generate(
    artifact_id: str,
    revision: str,
    path: str,
    chunks: list[dict],
    *,
    chunk_offset: int = 0,
    max_questions: int = 32,
) -> tuple[str, list[dict[str, Any]]]:
    """Round-robin sections. Conflicting values abstain instead of choosing one."""
    if chunk_offset < 0 or not 1 <= max_questions <= 4096:
        raise ValueError("invalid generation window")
    path = path.replace("\\", "/")
    if path.endswith(".py") and not _SKIP.search(path) and any(c.get("start_line") for c in chunks):
        return _python_signatures(artifact_id, revision, path, chunks, max_questions)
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
        faq_question = None
        for raw in text.splitlines(keepends=True):
            start = offset
            offset += len(raw.encode())
            line = raw.rstrip("\r\n")
            if line.startswith("Q: "):
                faq_question = line[3:]
                continue
            answer_line = line[3:] if line.startswith("A: ") and faq_question else line
            result = _extract(answer_line) if len(answer_line) <= 320 else None
            if line.startswith("A: "):
                if not faq_question or not result:
                    faq_question = None
                    continue
                kind, subject, value = result
                expected = _question(kind, subject)
                if faq_question != expected or not validate_statement(expected, value, line):
                    faq_question = None
                    continue
            faq_question = None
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
            if len(rows) == max_questions:
                return "budget_deferred", rows
            kind, subject = key
            question = _question(kind, subject)
            if not validate_statement(question, value, line):
                continue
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
