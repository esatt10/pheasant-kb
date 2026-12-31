from __future__ import annotations

import re
import urllib.parse
from typing import Any

from pheasant.services import agent_actions
from pheasant.services.agent_talk_text import TEXTS

Part = dict[str, Any]
MARKDOWN_LIMIT = 12_000
MAX_BLOCKS = 48
MAX_LABEL = 75
FIELDS = 10
CARD_VERSION = "1.5"
CARD_TYPE = "application/vnd.microsoft.card.adaptive"
SAY = "pheasant_say"
APPROVE, DECLINE = "approve", "decline"
DELETE = agent_actions.DELETE
_TABLE = re.compile(r"^\s*\|.*\|\s*$\n^\s*\|[\s:|-]+\|\s*$", re.MULTILINE)
_ROW = re.compile(r"^\s*\|(.*)\|\s*$")
_RULE = re.compile(r"^[\s:|-]+$")
_FENCE = re.compile(r"^```(\w*)\s*$")
_HEADING = re.compile(r"^#{1,6}\s+(.*)$")


def needs_layout(text: str) -> bool:
    return bool(_TABLE.search(text)) or "```" in text


def buttons(part: Part, base: str) -> list[dict[str, str]]:
    kind = part["type"]
    found: list[dict[str, str]] = []
    if kind == "item":
        if part["usable"]:
            found.append({"label": use_label(part["item"]), "say": f"use {part['code']}"})
        found.append({"label": "Not useful", "say": f"not useful {part['code']}"})
        found.append({"label": "Change it first", "to": f"/watches?item={part['item']['id']}"})
    elif kind == "finding" and part["can_review"]:
        found.append({"label": "Confirm", "say": f"confirm {part['code']}"})
    elif kind == "choices":
        found += [{"label": o["label"], "say": o["say"]} for o in part["options"][:5]]
    elif kind == "action" and part.get("approval") and part["level"] < DELETE:
        says = part.get("press_says") or part["confirm"]
        found.append({"label": says, "say": f"{APPROVE} {part['approval']}"})
        found.append({"label": "No thanks", "say": f"{DECLINE} {part['approval']}"})
        found.append({"label": "See it in pheasant", "to": f"/agent?approval={part['approval']}"})
    elif kind == "action" and part.get("approval"):
        found.append({"label": "Check it in pheasant", "to": f"/agent?approval={part['approval']}"})
    elif kind in {"action", "correction"}:
        text = str(part.get("said") or part.get("title") or "")[:1500]
        said = urllib.parse.quote(text if text.startswith("@agent") else f"@agent {text}")
        found.append({"label": "Check it in pheasant", "to": f"/?say={said}"})
    elif kind == "link":
        found.append({"label": part["label"], "to": part["to"]})
    return [
        {**one, "url": f"{base}{one['to']}"} if "to" in one else one
        for one in found
        if "say" in one or base
    ]


def use_label(item: dict[str, Any]) -> str:
    if item["destination"]:
        return f"Post to {item['destination']['label']}"
    return "Use this change" if len(item["edits"]) == 1 else "Use these changes"


def _slack_button(one: dict[str, str], number: int, first: bool) -> dict[str, Any]:
    made: dict[str, Any] = {
        "type": "button",
        "action_id": f"{SAY}:{number}",
        "text": {"type": "plain_text", "text": one["label"][:MAX_LABEL]},
    }
    if "url" in one:
        made["url"] = one["url"]
    else:
        made["value"] = one["say"]
        if first and one["say"].startswith(("use ", "confirm ", f"{APPROVE} ")):
            made["style"] = "primary"
    return made


def slack(parts: list[Part], base: str) -> list[dict[str, Any]]:
    blocks: list[dict[str, Any]] = []
    left = MARKDOWN_LIMIT
    for part in parts:
        kind = part["type"]
        if kind == "facts":
            blocks.append(
                {
                    "type": "section",
                    "text": {"type": "mrkdwn", "text": f"*{part['title']}*"},
                    "fields": [
                        {"type": "mrkdwn", "text": f"*{row['label']}*\n{row['value']}"}
                        for row in part["rows"][:FIELDS]
                    ],
                }
            )
        elif kind not in ("choices", "link") and left > 0:
            if kind in ("item", "finding", "result", "task") and blocks:
                blocks.append({"type": "divider"})
            text = TEXTS[kind](part)[:left]
            left -= len(text)
            blocks.append({"type": "markdown", "text": text})
        if made := buttons(part, base):
            elements = [
                _slack_button(one, len(blocks) * 10 + n, n == 0) for n, one in enumerate(made)
            ]
            blocks.append({"type": "actions", "elements": elements})
    return blocks[:MAX_BLOCKS]


def _text(text: str, **style: Any) -> dict[str, Any]:
    return {"type": "TextBlock", "text": text, "wrap": True, **style}


def _teams_table(lines: list[str]) -> dict[str, Any]:
    rows = [[cell.strip() for cell in _ROW.match(line)[1].split("|")] for line in lines]
    rows = [row for row in rows if not _RULE.match("|".join(row) or "x")]
    width = max(len(row) for row in rows)
    return {
        "type": "Table",
        "columns": [{"width": 1}] * width,
        "rows": [
            {
                "type": "TableRow",
                "cells": [
                    {"type": "TableCell", "items": [_text(cell)]}
                    for cell in [*row, *[""] * (width - len(row))]
                ],
            }
            for row in rows
        ],
    }


def teams_body(text: str) -> list[dict[str, Any]]:
    body: list[dict[str, Any]] = []
    prose: list[str] = []
    lines = text.splitlines()
    at = 0

    def said() -> None:
        if block := "\n".join(prose).strip():
            body.append(_text(block))
        prose.clear()

    while at < len(lines):
        line = lines[at]
        end = at + 1
        if _FENCE.match(line):
            while end < len(lines) and not _FENCE.match(lines[end]):
                end += 1
            said()
            body.append(_text("\n\n".join(lines[at + 1 : end]), fontType="Monospace"))
            end += 1
        elif _ROW.match(line) and end < len(lines) and _TABLE.match(f"{line}\n{lines[end]}"):
            while end < len(lines) and _ROW.match(lines[end]):
                end += 1
            said()
            body.append(_teams_table(lines[at:end]))
        elif heading := _HEADING.match(line):
            said()
            body.append(_text(heading[1], weight="Bolder", size="Medium"))
        else:
            prose.append(line[2:] if line.startswith("> ") else line)
        at = end
    said()
    return body


def teams(parts: list[Part], base: str) -> dict[str, Any]:
    body: list[dict[str, Any]] = []
    for part in parts:
        kind = part["type"]
        shown: list[dict[str, Any]] = []
        if kind == "facts":
            shown = [
                _text(part["title"], weight="Bolder"),
                {
                    "type": "FactSet",
                    "facts": [{"title": r["label"], "value": r["value"]} for r in part["rows"]],
                },
            ]
        elif kind not in ("choices", "link"):
            shown = teams_body(TEXTS[kind](part))
        actions = [
            {"type": "Action.OpenUrl", "title": one["label"], "url": one["url"]}
            if "url" in one
            else {"type": "Action.Submit", "title": one["label"], "data": {SAY: one["say"]}}
            for one in buttons(part, base)
        ]
        if actions:
            shown.append({"type": "ActionSet", "actions": actions})
        body.append({"type": "Container", "separator": bool(body), "items": shown})
    return {"type": "AdaptiveCard", "version": CARD_VERSION, "body": body}
