from __future__ import annotations

from datetime import datetime
from typing import Any

Part = dict[str, Any]
MAX_PAGES = 8


def _day(stamp: Any) -> str:
    if not stamp:
        return ""
    try:
        return datetime.fromisoformat(str(stamp)).strftime("%b %d, %H:%M UTC")
    except ValueError:
        return str(stamp)


def _pages(pages: list[dict[str, Any]]) -> str:
    return ", ".join(str(page.get("path")) for page in pages[:3])


def item_text(part: Part) -> str:
    item = part["item"]
    lines = [f"**{item['title']}**"]
    if item["summary"]:
        lines.append(item["summary"])
    for edit in item["edits"]:
        lines.append(f"- Now: {edit['before']}\n- New: {edit['text']}")
    if item["text"] is not None:
        lines.append("\n".join(f"> {line}" for line in item["text"].splitlines() or [""]))
    if item["why"]:
        lines.append(f"Why you: {item['why']}")
    if item["sources"]:
        lines.append(f"Pages: {_pages(item['sources'])}")
    return "\n\n".join(lines)


def task_text(task: dict[str, Any]) -> str:
    after = f". Next: {_day(task['next'])}" if task["next"] else f". {task['state'].title()}"
    return f"**{task['task']}**\n\n{task['when']}{after}"


def card_text(part: Part) -> str:
    card = part["card"]
    rows = [
        ("What", card["task"]),
        ("When", card["when"]),
        ("Looks at", card["looks_at_says"]),
        ("If nothing changed", card["if_nothing_changed"]),
        ("Cost", card["cost"]),
    ]
    if card["posting"]:
        rows.append(("Posts to", card["posting"]["says"]))
    lines = [f"- **{label}:** {value}" for label, value in rows]
    return "\n".join(["Check this task before it starts:", "", *lines])


def result_text(part: Part) -> str:
    run, task = part["run"], part["task"]
    head = f"**{task['task']}**, {_day(run['due_at'])}"
    if run["state"] == "nothing_new":
        return f"{head}\n\nNothing changed."
    return f"{head}\n\n{run['answer'] or run['error'] or run['state']}"


def finding_text(part: Part) -> str:
    finding = part["finding"]
    who = finding["agent"] or finding["written_by"] or "an agent"
    cites = _pages(finding["evidence"])
    return f"{finding['text']}\n\nFrom {who}" + (f", citing {cites}" if cites else "")


def log_text(part: Part) -> str:
    lines = [f"**{part['title']}**", ""]
    for line in part["lines"]:
        named = f": {', '.join(line['examples'])}" if line["examples"] else ""
        lines.append(f"- {line['label']} ({line['changes']}){named}. {line['why']}".rstrip())
    return "\n".join(lines)


def facts_text(part: Part) -> str:
    rows = [f"| {row['label']} | {row['value']} |" for row in part["rows"]]
    return "\n".join([f"| {part['title']} | |", "|---|---|", *rows])


def _node(node: dict[str, Any]) -> str:
    value = f": {node['value']:g}" if isinstance(node.get("value"), (int, float)) else ""
    return f"{node.get('label') or ''}{value}"


def _outline(diagram: dict[str, Any]) -> str:
    nodes = {str(node.get("id")): _node(node) for node in diagram.get("nodes") or []}
    lines, linked = [f"**{diagram.get('title') or 'Diagram'}**", ""], set()
    for edge in diagram.get("edges") or []:
        ends = [str(edge.get("from")), str(edge.get("to"))]
        if not all(end in nodes for end in ends):
            continue
        linked.update(ends)
        said = f" ({edge['label']})" if edge.get("label") else ""
        lines.append(f"- {nodes[ends[0]]} → {nodes[ends[1]]}{said}")
    lines += [f"- {label}" for name, label in nodes.items() if name not in linked]
    return "\n".join(lines)


def drawing_text(visual: dict[str, Any] | None) -> str:
    from pheasant.assistant import visual_export

    diagram = (visual or {}).get("diagram")
    if not diagram or (visual or {}).get("status") != "ok":
        return ""
    return visual_export.to_markdown(diagram) or _outline(diagram)


def source_lines(citations: list[dict[str, Any]]) -> list[str]:
    lines = []
    for cited in citations[:MAX_PAGES]:
        title = str(cited.get("title") or cited.get("relative_path") or cited.get("url") or "page")
        url = str(cited.get("url") or "")
        named = f"[{title}]({url})" if url.startswith(("http://", "https://")) else title
        lines.append(f"[{cited.get('index', '?')}] {named}")
    if len(citations) > MAX_PAGES:
        lines.append(f"and {len(citations) - MAX_PAGES} more")
    return lines


def answer_text(part: Part) -> str:
    found = part["answer"]
    said = [str(found.get("answer") or "").strip() or "I could not find that."]
    if drawn := drawing_text(found.get("visual")):
        said.append(drawn)
    if lines := source_lines([c for c in found.get("citations") or [] if isinstance(c, dict)]):
        said.append("**Sources**\n" + "\n".join(f"- {line}" for line in lines))
    return "\n\n".join(said)


def _step_lines(one: dict[str, Any]) -> list[str]:
    said = [f"{one['n']}. **{one['title']}**"]
    more = [str(one["problem"])] if one.get("problem") else []
    more += [f"{row['label']}: {row['value']}" for row in one["rows"]]
    more += [f"{item['address']}" for item in one.get("items") or ()]
    more += [str(warning) for warning in one["warnings"]]
    more += [f"Cost: {one['cost']}"] if one.get("cost") else []
    more += [f"Undo: {one['undo']}"] if one.get("undo") else []
    if one["after"]:
        more.append(f"Waits for step {' and '.join(str(n) for n in one['after'])}")
    if one["state"] not in ("ready", "unclear", "refused"):
        more.append(str(one.get("says") or one.get("error") or one["state"]).capitalize())
    if one["press"] == "own" and one["state"] == "ready":
        more.append("This one has its own approval")
    return [*said, *(f"   - {line}" for line in more)]


def list_text(part: Part) -> str:
    lines = [f"**{part['list_title']}**", ""]
    for one in part["steps"]:
        lines += _step_lines(one)
    return "\n".join(lines)


def action_text(part: Part) -> str:
    if len(part.get("steps") or ()) > 1:
        return list_text(part)
    lines = [f"**{part['title']}**", ""]
    lines += [f"- **{row['label']}:** {row['value']}" for row in part["rows"]]
    for item in part.get("items") or ():
        why = f": {item['why']}" if item.get("why") else ""
        lines.append(f"- {item['address']}{why}")
    lines += [f"- {warning}" for warning in part["warnings"]]
    lines += [f"- Then: {later}" for later in part.get("then_says") or ()]
    return "\n".join(lines)


def done_text(part: Part) -> str:
    return f"**{part['title']}**\n\n{part.get('says') or 'Done.'}"


def correction_text(part: Part) -> str:
    said = part["correct"] or "Say what the right answer is."
    return f"Check this correction before it is used: {said}"


def sets_text(part: Part) -> str:
    lines = [
        f"- **{one['name']}**: {one['about'] or str(len(one['steps'])) + ' steps'}"
        + (f" ({one['problem']})" if one["problem"] else "")
        for one in part["sets"]
    ]
    return "\n".join(lines) or "You have no sets yet."


TEXTS = {
    "sets": sets_text,
    "action": action_text,
    "done": done_text,
    "correction": correction_text,
    "text": lambda part: part["text"],
    "facts": facts_text,
    "log": log_text,
    "item": item_text,
    "task": lambda part: task_text(part["task"]),
    "card": card_text,
    "result": result_text,
    "finding": finding_text,
    "answer": answer_text,
    "question": lambda part: part["question"],
    "choices": lambda part: "\n".join(f"- {option['label']}" for option in part["options"]),
    "link": lambda part: part["label"],
}


def as_text(parts: list[Part]) -> str:
    return "\n\n".join(TEXTS[part["type"]](part) for part in parts)
