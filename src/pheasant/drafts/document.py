from __future__ import annotations

import hashlib
import re
from collections.abc import Iterable, Iterator
from typing import Any

from markdown_it import MarkdownIt

from pheasant.drafts import SCHEMA, forms

STATES = (
    "backed",
    "partly",
    "not_backed",
    "no_citation",
    "added",
    "stale",
    "unchecked",
)
ORIGINS = ("source", "person", "added")
ATTENTION = ("not_backed", "partly", "stale")

_PARSER = MarkdownIt("commonmark", {"html": False}).enable("table").enable("strikethrough")
_MARK = r"\[(?:\d{1,3}(?:\s*,\s*\d{1,3})*|\+)\]"
_MARKS = re.compile(rf"\s*({_MARK})")
_NUMBERS = re.compile(r"\d{1,3}")
_BOUNDARY = re.compile(rf"[.!?][\"'”’)\]]*((?:\s*{_MARK})*)(?=\s+|$)")
_ABBREVIATION = re.compile(
    r"(?:\b(?:e\.g|i\.e|etc|vs|cf|approx|no|fig|eq|sec|dr|mr|mrs|ms|st|inc|ltd|co|al)|\b[A-Z])\.$",
    re.I,
)
_LIST_LEAD = re.compile(r"^\s*(?:[-*•]|\d+[.)])\s+")


def new_document(
    *, draft_id: str, title: str, knowledge_base: str, request: str, created_at: str
) -> dict[str, Any]:
    return {
        "schema": SCHEMA,
        "id": draft_id,
        "revision": 1,
        "title": title,
        "knowledge_base": knowledge_base,
        "request": request,
        "created_at": created_at,
        "updated_at": created_at,
        "status": "shaping",
        "brief": {},
        "questions": [],
        "sections": [],
        "sources": [],
        "next_id": 1,
    }


def take_id(document: dict[str, Any], prefix: str) -> str:
    number = int(document.get("next_id") or 1)
    document["next_id"] = number + 1
    return f"{prefix}{number}"


def section_from(document: dict[str, Any], spec: dict[str, Any]) -> dict[str, Any]:
    shape = str(spec.get("shape") or "paragraph")
    title = " ".join(str(spec.get("title") or "Section").split())[:120]
    return {
        "id": take_id(document, "sec"),
        "role": str(spec.get("role") or "custom"),
        "title": title,
        "job": " ".join(str(spec.get("job") or f"Cover {title.lower()}.").split())[:300],
        "query": str(spec.get("query") or title)[:200],
        "shape": shape if shape in forms.SHAPES else "paragraph",
        "critical": bool(spec.get("critical")),
        "heading": title,
        "titled_by": str(spec.get("titled_by") or "form"),
        "passages": [],
        "blocks": [],
        "gap": None,
        "status": "empty",
    }


def units(section: dict[str, Any]) -> Iterator[dict[str, Any]]:
    for block in section.get("blocks") or []:
        yield from block.get("sentences") or []


def sentences(document: dict[str, Any]) -> Iterator[tuple[dict[str, Any], dict[str, Any]]]:
    for section in document.get("sections") or []:
        for unit in units(section):
            yield section, unit


def find_section(document: dict[str, Any], section_id: str) -> dict[str, Any] | None:
    wanted = str(section_id or "").strip().lower()
    for section in document.get("sections") or []:
        if section["id"] == section_id:
            return section
    for section in document.get("sections") or []:
        if wanted in {str(section.get("role")).lower(), str(section.get("title")).lower()}:
            return section
    return None


def find_sentence(
    document: dict[str, Any], sentence_id: str
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]] | None:
    for section in document.get("sections") or []:
        for block in section.get("blocks") or []:
            for unit in block.get("sentences") or []:
                if unit["id"] == sentence_id:
                    return section, block, unit
    return None


def source_by_index(document: dict[str, Any]) -> dict[int, dict[str, Any]]:
    return {int(source["index"]): source for source in document.get("sources") or []}


def passage_hash(text: str) -> str:
    return hashlib.sha256(" ".join(str(text or "").split()).encode("utf-8")).hexdigest()


def _inline(token: Any) -> str:
    parts: list[str] = []
    for child in token.children or []:
        if child.type in {"text", "code_inline"}:
            parts.append(child.content)
        elif child.type in {"softbreak", "hardbreak"}:
            parts.append(" ")
        elif child.type == "image":
            parts.append(child.content)
    return " ".join("".join(parts).split())


def split_sentences(text: str) -> list[str]:
    text = " ".join(str(text or "").split())
    found: list[str] = []
    start = 0
    for match in _BOUNDARY.finditer(text):
        head = text[start : match.start() + 1]
        if text[match.start()] == "." and not match.group(1) and _ABBREVIATION.search(head):
            continue
        found.append(text[start : match.end()].strip())
        start = match.end()
    if text[start:].strip():
        found.append(text[start:].strip())
    merged: list[str] = []
    for piece in found:
        if merged and not _MARKS.sub("", piece).strip():
            merged[-1] += f" {piece}"
        else:
            merged.append(piece)
    return merged


def read_marks(text: str) -> tuple[str, list[int], bool]:
    citations: list[int] = []
    added = False
    for match in _MARKS.finditer(text):
        inner = match.group(1)
        if inner == "[+]":
            added = True
        for number in _NUMBERS.findall(inner):
            if int(number) not in citations:
                citations.append(int(number))
    clean = _MARKS.sub("", text)
    clean = re.sub(r"\s+([.,;:!?])", r"\1", clean)
    return " ".join(clean.split()), citations, added


def _unit(
    document: dict[str, Any], text: str, *, known: set[int], written_by: str
) -> dict[str, Any] | None:
    clean, cited, _marked = read_marks(text)
    if not clean:
        return None
    return make_unit(document, clean, [n for n in cited if n in known], written_by=written_by)


def make_unit(
    document: dict[str, Any],
    text: str,
    citations: Iterable[int] = (),
    *,
    written_by: str,
    cells: list[str] | None = None,
) -> dict[str, Any]:
    cited = list(citations)
    unit: dict[str, Any] = {
        "id": take_id(document, "s"),
        "text": text,
        "citations": cited,
        "origin": "source" if cited else ("added" if written_by == "pheasant" else "person"),
    }
    if cells is not None:
        unit["cells"] = cells
    if written_by == "person":
        unit["edited"] = True
    unit["state"] = state_of(unit)
    return unit


def blocks_from_markdown(
    document: dict[str, Any], markdown: str, *, written_by: str
) -> tuple[str | None, list[dict[str, Any]], list[str]]:
    known = set(source_by_index(document))
    heading: str | None = None
    gaps: list[str] = []
    kept: list[str] = []
    fenced = False
    for line in str(markdown or "").splitlines():
        if line.lstrip().startswith(("```", "~~~")):
            fenced = not fenced
        lead = re.match(r"^\s*(HEADING|GAP):\s*(.*)$", line) if not fenced else None
        if lead and lead.group(1) == "HEADING":
            heading = read_marks(lead.group(2).strip(" *#"))[0][:160] or heading
        elif lead:
            text = read_marks(lead.group(2))[0]
            if text:
                gaps.append(text)
        else:
            kept.append(line)
    blocks: list[dict[str, Any]] = []
    tokens = _PARSER.parse("\n".join(kept))
    position = 0
    while position < len(tokens):
        token = tokens[position]
        if token.type == "heading_open":
            text = read_marks(_inline(tokens[position + 1]))[0]
            if heading is None and not blocks:
                heading = text[:160] or None
            elif text:
                unit = _unit(document, text, known=known, written_by=written_by)
                _append(blocks, "paragraph", [unit])
            position += 3
        elif token.type in {"bullet_list_open", "ordered_list_open"}:
            position, items = _list_items(tokens, position)
            made = [_unit(document, text, known=known, written_by=written_by) for text in items]
            _append(blocks, "list" if token.type == "bullet_list_open" else "steps", made)
        elif token.type == "table_open":
            position, columns, rows = _table(tokens, position)
            _append_table(document, blocks, columns, rows, known, written_by)
        elif token.type in {"fence", "code_block"}:
            text = token.content.rstrip("\n")
            if text.strip():
                unit = make_unit(document, text, _quoted_in(document, text), written_by=written_by)
                block = {"type": "code", "sentences": [unit]}
                if token.info.strip():
                    block["language"] = token.info.split()[0][:20]
                blocks.append(block)
            position += 1
        elif token.type == "inline":
            made = [
                _unit(document, text, known=known, written_by=written_by)
                for text in split_sentences(_inline(token))
            ]
            _append(blocks, "paragraph", made)
            position += 1
        else:
            position += 1
    return heading, blocks, gaps


def _quoted_in(document: dict[str, Any], code: str) -> list[int]:
    lines = [" ".join(line.split()) for line in code.splitlines() if line.strip()]
    for source in document.get("sources") or []:
        text = " ".join(str(source.get("text") or "").split())
        if lines and all(line in text for line in lines):
            return [int(source["index"])]
    return []


def _append(blocks: list[dict[str, Any]], kind: str, made: list[dict[str, Any] | None]) -> None:
    kept = [unit for unit in made if unit is not None]
    if kept:
        blocks.append({"type": kind, "sentences": kept})


def _list_items(tokens: list[Any], position: int) -> tuple[int, list[str]]:
    level = tokens[position].level
    closing = tokens[position].type.replace("_open", "_close")
    items: list[str] = []
    position += 1
    while not (tokens[position].type == closing and tokens[position].level == level):
        if tokens[position].type == "list_item_open":
            items.append("")
        elif tokens[position].type == "inline" and items:
            items[-1] = f"{items[-1]} {_inline(tokens[position])}".strip()
        elif tokens[position].type in {"fence", "code_block"} and items:
            items[-1] = f"{items[-1]} {' '.join(tokens[position].content.split())}".strip()
        position += 1
    return position + 1, [item for item in items if item]


def _table(tokens: list[Any], position: int) -> tuple[int, list[str], list[list[str]]]:
    columns: list[str] = []
    rows: list[list[str]] = []
    header = True
    while tokens[position].type != "table_close":
        token = tokens[position]
        if token.type == "tbody_open":
            header = False
        elif token.type == "tr_open" and not header:
            rows.append([])
        elif token.type == "inline":
            text = _inline(token)
            if header:
                columns.append(read_marks(text)[0])
            else:
                rows[-1].append(text)
        position += 1
    return position + 1, columns, rows


def _append_table(
    document: dict[str, Any],
    blocks: list[dict[str, Any]],
    columns: list[str],
    rows: list[list[str]],
    known: set[int],
    written_by: str,
) -> None:
    kept = [(place, name) for place, name in enumerate(columns) if not _citation_column(name)]
    made = []
    for row in rows:
        cited = [n for n in read_marks(" ".join(row))[1] if n in known]
        cells = [read_marks(row[place])[0] if place < len(row) else "" for place, _ in kept]
        if not any(cells):
            continue
        text = row_text([name for _, name in kept], cells)
        made.append(make_unit(document, text, cited, written_by=written_by, cells=cells))
    if made:
        blocks.append({"type": "table", "columns": [name for _, name in kept], "sentences": made})


def _citation_column(name: str) -> bool:
    return name.strip().lower() in {"source", "sources", "citation", "citations", "ref", "refs"}


def row_text(columns: list[str], cells: list[str]) -> str:
    pairs = [
        f"{column}: {cell}" if column else cell
        for column, cell in zip(columns, cells, strict=False)
        if cell
    ]
    return "; ".join(pairs)


def markdown_of(section: dict[str, Any]) -> str:
    lines: list[str] = []
    for block in section.get("blocks") or []:
        marks = [
            "".join(f"[{n}]" for n in unit["citations"])
            or ("[+]" if unit["origin"] == "added" else "")
            for unit in block["sentences"]
        ]
        pairs = list(zip(block["sentences"], marks, strict=True))
        if block["type"] == "table":
            lines.append("| " + " | ".join([*block["columns"], "Sources"]) + " |")
            lines.append("|" + " --- |" * (len(block["columns"]) + 1))
            for unit, mark in pairs:
                cells = [cell.replace("|", "\\|") for cell in unit["cells"]]
                lines.append("| " + " | ".join([*cells, mark]) + " |")
        elif block["type"] == "code":
            lines.append(f"```{block.get('language') or ''}\n{block['sentences'][0]['text']}\n```")
        elif block["type"] == "paragraph":
            lines.append(" ".join(f"{unit['text']} {mark}".strip() for unit, mark in pairs))
        else:
            for number, (unit, mark) in enumerate(pairs, 1):
                lead = f"{number}." if block["type"] == "steps" else "-"
                lines.append(f"{lead} {unit['text']} {mark}".rstrip())
        lines.append("")
    return "\n".join(lines).strip()


def carry_over(old: dict[str, Any], blocks: list[dict[str, Any]]) -> None:
    before: dict[tuple[str, tuple[int, ...]], list[dict[str, Any]]] = {}
    by_text: dict[str, list[dict[str, Any]]] = {}
    for unit in units(old):
        before.setdefault((unit["text"], tuple(unit["citations"])), []).append(unit)
        by_text.setdefault(unit["text"], []).append(unit)
    for block in blocks:
        for place, unit in enumerate(block["sentences"]):
            same = before.get((unit["text"], tuple(unit["citations"])))
            if same:
                block["sentences"][place] = same.pop(0)


def state_of(unit: dict[str, Any]) -> str:
    if unit.get("origin") == "added":
        return "added"
    if unit.get("stale"):
        return "stale"
    if not unit.get("citations"):
        return "no_citation"
    found = str((unit.get("check") or {}).get("state") or "unchecked")
    return found if found in STATES else "unchecked"


def _served_standing(document: dict[str, Any]) -> None:
    gone = {
        int(source["index"]): str((source.get("validity") or {}).get("note") or "")
        for source in document.get("sources") or []
        if source.get("origin") == "served" and source.get("status") == "changed"
    }
    for _section, unit in sentences(document):
        cited = [n for n in unit.get("citations") or [] if n in gone]
        if cited and (not unit.get("stale") or unit.get("stale_by") == "served"):
            unit |= {"stale": True, "stale_by": "served", "stale_note": gone[cited[0]]}
        elif not cited and unit.get("stale_by") == "served":
            for key in ("stale", "stale_by", "stale_note"):
                unit.pop(key, None)


def refresh(document: dict[str, Any]) -> dict[str, Any]:
    _served_standing(document)
    counts = dict.fromkeys(STATES, 0)
    total = 0
    for section, unit in sentences(document):
        unit["state"] = state_of(unit)
        counts[unit["state"]] += 1
        total += 1
        section["status"] = "written"
    cited = total - counts["added"] - counts["no_citation"]
    document["support"] = {
        "total": total,
        "cited": cited,
        **counts,
        "backed_percent": round(100 * counts["backed"] / total) if total else 0,
        "added_percent": round(100 * counts["added"] / total) if total else 0,
    }
    document["ready"] = readiness(document)
    return document


def word_count(document: dict[str, Any]) -> int:
    return sum(len(unit["text"].split()) for _section, unit in sentences(document))


def _rule_met(document: dict[str, Any], rule: dict[str, Any]) -> bool:
    kind = rule["kind"]
    if kind == "max_words":
        return 0 < word_count(document) <= int(rule["count"])
    wanted = rule.get("sections") or [rule.get("section")]
    chosen = [s for s in document.get("sections") or [] if s.get("role") in wanted]
    if not chosen:
        return False
    if kind == "shaped":
        return any(
            block["type"] in {"table", "steps"} and len(block["sentences"]) > 1
            for section in chosen
            for block in section["blocks"]
        ) or any("for example" in unit["text"].lower() for s in chosen for unit in units(s))
    held = [unit for section in chosen for unit in units(section)]
    if kind == "min_items":
        return len(held) >= int(rule["count"])
    if kind == "cited":
        return bool(held) and all(
            unit["citations"] or re.search(r"\b(?:19|20)\d\d\b", unit["text"]) for unit in held
        )
    if kind == "mentions":
        text = " ".join(unit["text"] for unit in held).lower()
        return any(word in text for word in rule["words"])
    return bool(held) or bool(chosen[0].get("gap") and chosen[0].get("role") == "gaps")


def readiness(document: dict[str, Any]) -> list[dict[str, Any]]:
    form = forms.by_intent(str((document.get("brief") or {}).get("intent") or ""))
    if form is None or not any(True for _ in sentences(document)):
        return []
    found = [
        {
            "id": rule["id"],
            "kind": "form",
            "text": rule["text"],
            "section": rule.get("section") or (rule.get("sections") or [None])[0],
            "met": _rule_met(document, rule),
        }
        for rule in form["ready"]
    ]
    return found + _answers_met(document)


def _answers_met(document: dict[str, Any]) -> list[dict[str, Any]]:
    from pheasant.drafts.words import content_words

    held = set()
    for section, unit in sentences(document):
        held |= content_words(f"{section['heading']} {unit['text']}")
    held |= content_words(str(document.get("title") or ""))
    found = []
    brief = document.get("brief") or {}
    for key, label in (("scope", "Your scope"), ("reader", "Your reader")):
        entry = brief.get(key) or {}
        value = str(entry.get("value") or "")
        if entry.get("by") != "person" or not value:
            continue
        wanted = content_words(value)
        if key == "reader":
            named = any(value.lower() in unit["text"].lower() for _s, unit in sentences(document))
            met = named or bool(document.get("written_for") == value)
        else:
            met = bool(wanted) and len(wanted & held) >= max(1, round(len(wanted) * 0.5))
        found.append(
            {
                "id": f"answer_{key}",
                "kind": "answer",
                "text": f"{label}: {value}",
                "section": None,
                "met": met,
            }
        )
    return found


def follow_ups(document: dict[str, Any], limit: int = 3) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    level = str(((document.get("brief") or {}).get("latitude") or {}).get("value") or "minimal")
    for section in document.get("sections") or []:
        held = list(units(section))
        name = section["title"]
        if not held:
            found.append(
                {
                    "section": section["id"],
                    "action": "write_section",
                    "text": f"{name} is empty. Look for support again?",
                    "weight": 5,
                }
            )
            continue
        broken = [u for u in held if u["state"] in {"not_backed", "stale"}]
        if broken:
            found.append(
                {
                    "section": section["id"],
                    "sentence": broken[0]["id"],
                    "action": "find_support",
                    "text": f"{name} has a sentence its source doesn't back. Find support?",
                    "weight": 4 + len(broken),
                }
            )
        added = [u for u in held if u["state"] == "added"]
        if added and len(added) == len(held):
            found.append(
                {
                    "section": section["id"],
                    "sentence": added[0]["id"],
                    "action": "find_support",
                    "text": f"{name} has no source. Find one, or mark it as yours?",
                    "weight": 4,
                }
            )
        partly = [u for u in held if u["state"] == "partly"]
        if partly:
            found.append(
                {
                    "section": section["id"],
                    "sentence": partly[0]["id"],
                    "action": "trim",
                    "text": f"{name} says a little more than its source. Trim it?",
                    "weight": 2 + len(partly),
                }
            )
    if level == "strict" and any(s.get("gap") for s in document.get("sections") or []):
        thin = next(s for s in document["sections"] if s.get("gap"))
        found.append(
            {
                "section": thin["id"],
                "action": "raise_latitude",
                "text": f"{thin['title']} has a gap. Let me add a marked idea?",
                "weight": 3,
            }
        )
    found.sort(key=lambda item: -item["weight"])
    seen: set[str] = set()
    kept = []
    for item in found:
        if item["section"] in seen:
            continue
        seen.add(item["section"])
        kept.append({key: value for key, value in item.items() if key != "weight"})
    return kept[:limit]


def cap_added(document: dict[str, Any], cap: float) -> list[dict[str, Any]]:
    removed: list[dict[str, Any]] = []
    while True:
        everything = list(sentences(document))
        added = [(section, unit) for section, unit in everything if _pheasants(unit)]
        if not added or len(added) <= cap * len(everything) + 1e-9:
            return removed
        cited = {section["id"] for section, unit in everything if unit.get("origin") != "added"}
        crowd: dict[str, int] = {}
        for section, _unit in added:
            crowd[section["id"]] = crowd.get(section["id"], 0) + 1
        section, unit = max(
            reversed(added), key=lambda pair: (pair[0]["id"] in cited, crowd[pair[0]["id"]])
        )
        drop_sentence(section, unit["id"])
        removed.append({"section": section["id"], "text": unit["text"], "reason": "over the limit"})


def _pheasants(unit: dict[str, Any]) -> bool:
    return unit.get("origin") == "added" and not unit.get("edited")


def drop_sentence(section: dict[str, Any], sentence_id: str) -> None:
    for block in section["blocks"]:
        block["sentences"] = [u for u in block["sentences"] if u["id"] != sentence_id]
    section["blocks"] = [block for block in section["blocks"] if block["sentences"]]
