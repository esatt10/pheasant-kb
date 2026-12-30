from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from pheasant.terminal import wire
from pheasant.terminal.catalog import Tool
from pheasant.terminal.wire import Failed

OURS = ("region", "kb", "json", "field", "out", "timeout", "file", "args", "yes")

PLAIN = {
    "integer": "a whole number",
    "number": "a number",
    "object": "a JSON object",
    "array": "a list",
    "boolean": "true or false",
}


class Parser(argparse.ArgumentParser):
    def error(self, message: str) -> Any:
        raise Failed(f"{message}\nSee: {self.prog} --help", wire.USAGE)


def kinds(field: dict[str, Any]) -> set[str]:
    if "anyOf" in field:
        return set().union(*(kinds(one) for one in field["anyOf"])) - {"null"}
    held = field.get("type")
    if held is None:
        return {"object"} if "$ref" in field else {"any"}
    return set(held if isinstance(held, list) else [held]) - {"null"}


def _items(field: dict[str, Any]) -> set[str]:
    for one in (field, *field.get("anyOf", ())):
        if "items" in one:
            return kinds(one["items"]) or {"any"}
    return {"any"}


def value(said: str, wanted: set[str], name: str) -> Any:
    if wanted == {"string"}:
        return said
    try:
        held = json.loads(said)
    except ValueError:
        held = said
    fits = {
        "object": isinstance(held, dict),
        "array": isinstance(held, list),
        "boolean": isinstance(held, bool),
        "integer": isinstance(held, int) and not isinstance(held, bool),
        "number": isinstance(held, int | float) and not isinstance(held, bool),
        "any": True,
    }
    if any(fits.get(one) for one in wanted):
        return held
    if "string" in wanted:
        return said
    takes = " or ".join(PLAIN.get(one, one) for one in sorted(wanted))
    raise Failed(f"--{name} takes {takes}, not {said!r}", wire.USAGE)


def _spelled(name: str) -> str:
    return f"tool-{name}" if name in OURS else name.replace("_", "-")


def _meta(field: dict[str, Any], wanted: set[str]) -> str:
    if choices := field.get("enum"):
        return "|".join(str(one) for one in choices)
    named = {"string": "TEXT", "integer": "N", "number": "N", "object": "JSON", "any": "VALUE"}
    if "array" in wanted:
        return named.get(next(iter(_items(field))), "VALUE")
    return named.get(sorted(wanted)[-1] if wanted else "any", "VALUE")


def shared(parser: argparse.ArgumentParser) -> None:
    group = parser.add_argument_group("every command")
    group.add_argument(
        "--region", metavar="URL", help="the pheasant to ask (else $PHEASANT_REGION_URL, or login)"
    )
    group.add_argument(
        "--kb", "--knowledge-base", metavar="NAME", help="work in one knowledge base"
    )
    group.add_argument("--json", action="store_true", help="print the whole answer as JSON")
    group.add_argument(
        "--field", metavar="A.B.0", help="print one part of the answer, as results.0.title"
    )
    group.add_argument("--out", "-o", metavar="FILE", help="write the answer or its file here")
    group.add_argument("--timeout", type=float, default=600.0, metavar="SECONDS")


def parser_for(tool: Tool, prog: str, positional: list[str] | None = None) -> Parser:
    parser = Parser(
        prog=prog,
        description=tool.says,
        formatter_class=argparse.RawDescriptionHelpFormatter,
        allow_abbrev=False,
        argument_default=argparse.SUPPRESS,
    )
    needed = tool.needed
    places = [
        name
        for name in (positional if positional is not None else needed)
        if name in tool.fields and name != "knowledge_base"
    ]
    if positional is None:
        places = [name for name in places if not kinds(tool.fields[name]) & {"array", "object"}]
    for name in places:
        parser.add_argument(f"@{name}", nargs="?", metavar=name.upper())
    inputs = parser.add_argument_group("its own options")
    for name, field in tool.fields.items():
        if name == "knowledge_base":
            continue
        wanted = kinds(field)
        says = field.get("description") or ("needed" if name in needed else "")
        if field.get("default") not in (None, "", [], {}):
            says = f"{says} (default {json.dumps(field['default'])})".strip()
        flag = f"--{_spelled(name)}"
        says = says.replace("%", "%%")
        if wanted == {"boolean"}:
            inputs.add_argument(
                flag, dest=f"={name}", action=argparse.BooleanOptionalAction, help=says or None
            )
            continue
        many = {"action": "append"} if "array" in wanted else {}
        says = f"{says} (repeat for several)".strip() if many else says
        inputs.add_argument(
            flag, dest=f"={name}", metavar=_meta(field, wanted), help=says or None, **many
        )
    inputs.add_argument(
        "--file",
        action="append",
        metavar="NAME=PATH",
        help="read an option from a file, or - for what is piped in",
    )
    inputs.add_argument(
        "--args", metavar="JSON", help="options as one JSON object, or - to pipe it"
    )
    shared(parser)
    return parser


def _read(path: str) -> str:
    try:
        if path == "-":
            return sys.stdin.buffer.read().decode("utf-8")
        return Path(path).read_text("utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise Failed(f"{path} could not be read as text: {exc}", wire.USAGE) from exc


def values(tool: Tool, held: argparse.Namespace, knowledge_base: str) -> dict[str, Any]:
    given = vars(held)
    out: dict[str, Any] = {}
    if "args" in given:
        said = _read("-") if given["args"] == "-" else given["args"]
        try:
            whole = json.loads(said)
        except ValueError as exc:
            raise Failed(f"--args is not JSON: {exc}", wire.USAGE) from exc
        if not isinstance(whole, dict):
            raise Failed("--args takes one JSON object", wire.USAGE)
        out.update(whole)
    for pair in given.get("file", ()):
        name, _, path = pair.partition("=")
        name = name.replace("-", "_")
        if name not in tool.fields or not path:
            raise Failed(f"--file {pair}: write it as OPTION=PATH", wire.USAGE)
        text = _read(path)
        wanted = kinds(tool.fields[name])
        out[name] = text if "string" in wanted else value(text, wanted, name)
    for key, said in given.items():
        if not key.startswith(("@", "=")) or said is None:
            continue
        name = key[1:]
        wanted = kinds(tool.fields[name])
        if isinstance(said, bool):
            out[name] = said
        elif isinstance(said, list):
            out[name] = _several(said, wanted, tool.fields[name], name)
        else:
            out[name] = value(said, wanted, _spelled(name))
    if knowledge_base and "knowledge_base" in tool.fields and tool.path.startswith("/mcp"):
        out.setdefault("knowledge_base", knowledge_base)
    missing = [_spelled(name) for name in tool.needed if name not in out]
    if missing:
        one = "knowledge-base"
        if one in missing:
            missing[missing.index(one)] = "kb"
        more = ". See yours with: pheasant kbs" if "kb" in missing else ""
        raise Failed(
            f"it still needs {', '.join('--' + name for name in missing)}{more}", wire.USAGE
        )
    return out


def _several(said: list[str], wanted: set[str], field: dict[str, Any], name: str) -> Any:
    if len(said) == 1:
        try:
            whole = json.loads(said[0])
        except ValueError:
            whole = None
        if isinstance(whole, list) or (isinstance(whole, dict) and "object" in wanted):
            return whole
    return [value(one, _items(field), _spelled(name)) for one in said]
