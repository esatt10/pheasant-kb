from __future__ import annotations

import json
import re
from typing import Any
from urllib.parse import quote

from pheasant.drafts import ADDED_LABEL
from pheasant.drafts.view import lead, meta, stamp, summary, where

_SPECIAL = re.compile(r"([\\`*_\[\]<>|~&])")
_LINE_START = re.compile(r"^(\s*)([#+-]|\d+(?=[.)]))")


def escape(text: str) -> str:
    out = _SPECIAL.sub(r"\\\1", " ".join(str(text or "").split()))
    match = _LINE_START.match(out)
    if match and not match.group(2).isdigit():
        out = f"{match.group(1)}\\{out[len(match.group(1)) :]}"
    elif match:
        out = re.sub(r"^(\s*\d+)([.)])", r"\1\\\2", out)
    return out


def json_file(view: dict[str, Any]) -> bytes:
    return (json.dumps(view, indent=2, ensure_ascii=False, sort_keys=False) + "\n").encode("utf-8")


def marks(unit: dict[str, Any]) -> str:
    if unit["origin"] == "added":
        return f" *({ADDED_LABEL})*"
    return "".join(f" [\\[{n}\\]](#source-{n})" for n in unit["citations"])


def _fence(text: str) -> str:
    longest = max((len(run) for run in re.findall(r"`+", text)), default=0)
    return "`" * max(3, longest + 1)


def section_lines(section: dict[str, Any], mark: Any = marks) -> list[str]:
    lines: list[str] = []
    for block in section["blocks"]:
        held = block["sentences"]
        if block["type"] == "table":
            lines.append("| " + " | ".join([*map(escape, block["columns"]), "Sources"]) + " |")
            lines.append("|" + " --- |" * (len(block["columns"]) + 1))
            for unit in held:
                cells = [escape(cell) for cell in unit["cells"]]
                lines.append("| " + " | ".join([*cells, mark(unit).strip()]) + " |")
        elif block["type"] == "code":
            unit = held[0]
            fence = _fence(unit["text"])
            lines += [f"{fence}{block.get('language') or ''}", unit["text"], fence]
            if mark(unit):
                lines += ["", mark(unit).strip()]
        elif block["type"] == "paragraph":
            lines.append(" ".join(escape(unit["text"]) + mark(unit) for unit in held))
        else:
            for number, unit in enumerate(held, 1):
                bullet = f"{number}." if block["type"] == "steps" else "-"
                lines.append(f"{bullet} {escape(unit['text'])}{mark(unit)}")
        lines.append("")
    return lines


def _front(value: Any) -> str:
    return json.dumps(" ".join(str(value or "").split()), ensure_ascii=False)


def markdown_file(view: dict[str, Any]) -> bytes:
    brief = view["brief"]
    lines = [
        "---",
        f"title: {_front(view['title'])}",
        f"intent: {_front(brief.get('intent'))}",
        f"reader: {_front(brief.get('reader'))}",
        f"creativity: {_front(brief.get('latitude'))}",
        f"knowledge_base: {_front(view['knowledge_base'])}",
        f"draft: {_front(view['id'])}",
        f"revision: {view['revision']}",
        "made_with: pheasant",
        "---",
        "",
        f"# {escape(view['title'])}",
        "",
        escape(meta(view)),
        "",
    ]
    lines += [f"> **{name}:** {escape(value)}  " for name, value in lead(view)]
    lines.append("")
    for section in view["sections"]:
        if section["blocks"]:
            lines += [f"## {escape(section['heading'])}", "", *section_lines(section)]
    if view["not_covered"]:
        lines += ["## Not covered by the sources", ""]
        lines += [
            f"- **{escape(gap['section'])}:** {escape(gap['text'])}" for gap in view["not_covered"]
        ]
        lines.append("")
    if view["citations"]:
        lines += ["## Sources", ""]
        lines += [
            f'{c["index"]}. <a id="source-{c["index"]}"></a>{escape(where(c))}'
            for c in view["citations"]
        ]
        lines.append("")
    lines += [escape(summary(view)), "", escape(stamp(view)), ""]
    return "\n".join(lines).encode("utf-8")


def _unsupported(unit: dict[str, Any]) -> bool:
    return unit["origin"] == "added" or unit["state"] == "not_backed"


def evidence_page(view: dict[str, Any], *, owner: str | None, saved_at: str) -> str:
    left_out = 0

    def mark(unit: dict[str, Any]) -> str:
        return "".join(f" [{n}]" for n in unit["citations"])

    lines = [
        f"# {escape(view['title'])}",
        "",
        f"- Artifact: `{view['id']}`",
        f"- Kind: Draft ({view['brief'].get('form') or 'no form'}), revision {view['revision']}",
        f"- Saved by: {escape(owner or 'shared')}",
        f"- Saved: {str(saved_at)[:16].replace('T', ' ')} UTC",
        "",
    ]
    for section in view["sections"]:
        blocks = []
        for block in section["blocks"]:
            kept = [unit for unit in block["sentences"] if not _unsupported(unit)]
            left_out += len(block["sentences"]) - len(kept)
            if kept:
                blocks.append({**block, "sentences": kept})
        if blocks:
            lines += [
                f"## {escape(section['title'])}",
                "",
                *section_lines({**section, "blocks": blocks}, mark),
            ]
    if left_out:
        lines += [
            f"{left_out} sentence{'s' if left_out != 1 else ''} that no source backs "
            f"{'are' if left_out != 1 else 'is'} left out of this copy.",
            "",
        ]
    if view["citations"]:
        lines += ["## Sources", ""]
        for citation in view["citations"]:
            target = (
                "pheasant://document/"
                + quote(str(citation.get("source") or ""), safe="")
                + "/"
                + quote(str(citation.get("path") or ""), safe="/")
            )
            label = where(citation).replace("[", "(").replace("]", ")")
            if citation.get("origin") == "served":
                lines.append(f"{citation['index']}. {label}")
                continue
            lines.append(f"{citation['index']}. [{label}]({target})")
        lines.append("")
    return "\n".join(lines)
