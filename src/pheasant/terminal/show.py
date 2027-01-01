from __future__ import annotations

import base64
import json
import mimetypes
import sys
from pathlib import Path
from typing import Any

from pheasant.terminal import wire
from pheasant.terminal.wire import Failed

SNIPPET = 400


def write(text: str) -> None:
    out = getattr(sys.stdout, "buffer", None)
    if out is None:
        sys.stdout.write(text + "\n")
        return
    out.write((text + "\n").encode("utf-8"))
    out.flush()


def note(text: str) -> None:
    print(text, file=sys.stderr)


def part(held: Any, path: str) -> Any:
    for step in path.split("."):
        try:
            held = held[int(step)] if isinstance(held, list) else held[step]
        except (KeyError, IndexError, ValueError, TypeError) as exc:
            has = (
                ", ".join(held)
                if isinstance(held, dict)
                else f"{len(held)} items"
                if isinstance(held, list)
                else "no parts"
            )
            raise Failed(f"the answer has no {step} in {path}; it has {has}", wire.USAGE) from exc
    return held


def as_json(held: Any) -> str:
    return json.dumps(held, indent=2, ensure_ascii=False)


def _where(one: dict[str, Any]) -> str:
    place = one.get("place") or {}
    spot = place.get("time") or (f"page {place['page']}" if place.get("page") else "")
    path = one.get("relative_path") or one.get("title") or one.get("url") or one.get("node_id")
    source = one.get("source_id") or (one.get("provenance") or {}).get("source_id") or ""
    base = one.get("knowledge_base") or ""
    return " · ".join(str(x) for x in (path, spot or one.get("heading_path"), source, base) if x)


def _snippet(one: dict[str, Any]) -> str:
    chunks = one.get("chunks") or [{}]
    text = chunks[0].get("text_preview") or one.get("summary") or one.get("snippet") or ""
    text = " ".join(str(text).split())
    return text if len(text) <= SNIPPET else text[:SNIPPET].rstrip() + "…"


def answer(held: Any) -> str | None:
    if not isinstance(held, dict) or "answer" not in held:
        return None
    out = [str(held["answer"] or "")]
    cited = [one for one in held.get("citations") or [] if one.get("used", True)]
    if cited:
        out += ["", "Sources"]
        out += [f"[{one.get('index')}] {_where(one)}" for one in cited]
    if note_ := (held.get("late") or {}).get("note"):
        out += ["", str(note_)]
    if held.get("withheld"):
        out += ["", f"{held['withheld']} more that you cannot open."]
    return "\n".join(out)


def timings(held: Any) -> str:
    timed = held.get("timings") if isinstance(held, dict) else None
    if not timed:
        return "This pheasant did not say where the time went."
    out = [f"{timed['total_ms'] / 1000:.2f} s in all"]
    for name, says in (("first_passages_ms", "first passages"), ("first_words_ms", "first words")):
        if name in timed:
            out.append(f"  {says} after {timed[name] / 1000:.2f} s")
    for one in timed["stages"]:
        line = f"  {'  ' if one.get('within') else ''}{one['stage']}: {one['ms'] / 1000:.2f} s"
        if one.get("model"):
            line += (
                f", {one['model']}, {one['uncached_input_tokens']:,} new and "
                f"{one['cached_input_tokens']:,} cached tokens in"
            )
        out.append(line + (" (cut off)" if one.get("outcome") else ""))
    out.append(f"  not named: {timed['unnamed_ms'] / 1000:.2f} s")
    return "\n".join(out)


def hits(held: Any) -> str | None:
    if not isinstance(held, dict) or not isinstance(held.get("results"), list):
        return None
    if not held["results"]:
        return "Nothing found."
    out = []
    for n, one in enumerate(held["results"], 1):
        if not isinstance(one, dict):
            return None
        out.append(f"{one.get('rank') or n}. {_where(one)}")
        if text := _snippet(one):
            out.append(f"   {text}")
    return "\n".join(out)


def document(held: Any) -> str | None:
    if isinstance(held, dict) and isinstance(held.get("content"), str):
        more = (
            "\n\n(cut short; read a page, a time range or a chunk)" if held.get("truncated") else ""
        )
        return held["content"] + more
    return None


READERS = {
    "ask_knowledge_base": answer,
    "search_context": hits,
    "search_context_batch": hits,
    "read_document": document,
}


def _file_in(held: Any) -> tuple[str, bytes] | None:
    if not isinstance(held, dict):
        return None
    name = str(held.get("filename") or "")
    for key in ("content_base64", "data_base64", "content", "data"):
        text = held.get(key)
        if not isinstance(text, str):
            continue
        if key.endswith("base64") or held.get("encoding") == "base64":
            try:
                return name, base64.b64decode(text, validate=True)
            except ValueError:
                return None
        if name and key == "content":
            return name, text.encode()
    return None


def _write(path: str, data: bytes) -> None:
    try:
        Path(path).write_bytes(data)
    except OSError as exc:
        raise Failed(f"{path} could not be written: {exc}") from exc
    note(f"{path}: {len(data):,} bytes")


def _numbered(path: str, n: int, kind: str) -> str:
    target = Path(path)
    ending = target.suffix or mimetypes.guess_extension(kind) or ""
    return str(target.with_name(f"{target.stem}{f'-{n + 1}' if n else ''}{ending}"))


def show(tool: str, held: Any, others: list[dict[str, Any]], given: Any) -> None:
    out = getattr(given, "out", None)
    field = getattr(given, "field", None)
    if field:
        chosen = part(held, field)
        text = chosen if isinstance(chosen, str) else as_json(chosen)
        return _write(out, text.encode()) if out else write(text)
    pictures = [one for one in others if one.get("data")]
    whole = getattr(given, "json", False)
    if out and pictures and not whole:
        for n, one in enumerate(pictures):
            kind = str(one.get("mimeType") or "")
            _write(_numbered(out, n, kind), base64.b64decode(one["data"]))
        return None
    found = None if whole else _file_in(held)
    if out and found:
        return _write(out, found[1])
    reader = None if whole else READERS.get(tool)
    text = (reader(held) if reader else None) or (
        held if isinstance(held, str) and not whole else as_json(held)
    )
    if out:
        return _write(out, (text + "\n").encode())
    write(text)
    if pictures:
        note(f"{len(pictures)} picture(s) came too: add --out FILE to keep them.")
    return None
