from __future__ import annotations

import argparse
import getpass
import json
import os
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

from pheasant.terminal import catalog, flags, sets, show, wire
from pheasant.terminal.wire import Failed, Region

ENDED = frozenset({"failed", "superseded", "removed"})
TIMED = frozenset({"ask_knowledge_base", "search_context"})
SKIPPED_FOLDERS = frozenset({"node_modules", "__pycache__"})


@dataclass(frozen=True)
class Short:
    tool: str
    says: str
    places: tuple[str, ...] = ()


SHORT: dict[str, Short] = {
    "search": Short("search_context", "find passages, pages, pictures and moments", ("query",)),
    "ask": Short("ask_knowledge_base", "ask a question and get a cited answer", ("question",)),
    "read": Short("read_document", "read a document, one page or a time range", ("path",)),
    "add": Short("add_source", "add a folder, repository, page or video link", ("target",)),
    "compose": Short("compose_artifact", "build a new file from documented parts", ("request",)),
    "agent": Short("talk_to_agent", "ask for a change in plain words", ("text",)),
    "browse": Short("browse_source", "a source's folders and files", ("source_name", "path")),
    "sources": Short("list_sources", "the sources of a knowledge base"),
    "kbs": Short("list_knowledge_bases", "the knowledge bases you can open"),
    "jobs": Short("list_jobs", "what is running now"),
    "media": Short("manage_media", "how pages, pictures, sound and video are read", ("action",)),
}


def _parser(name: str, says: str) -> flags.Parser:
    return flags.Parser(prog=f"pheasant {name}", description=says, allow_abbrev=False)


def _region(given: argparse.Namespace) -> Region:
    return wire.region(getattr(given, "region", None), getattr(given, "kb", None))


def _full_name(place: Region, values: dict[str, Any], says: str) -> dict[str, Any] | None:
    said = values.get("source_name")
    base = place.knowledge_base or values.get("knowledge_base")
    if not (base and isinstance(said, str) and said and "~" not in said):
        return None
    unknown = (f"Unknown source: {said}", f"There is no source {said}")
    return {**values, "source_name": f"{base}~{said}"} if says in unknown else None


def run_tool(said: str, argv: list[str]) -> int:
    pre = flags.Parser(add_help=False, allow_abbrev=False)
    pre.add_argument("--region")
    pre.add_argument("--kb", "--knowledge-base")
    first, _ = pre.parse_known_args([one for one in argv if one not in {"-h", "--help"}])
    place = _region(first)
    short = SHORT.get(said)
    tool = catalog.find(place, short.tool if short else said, (*SHORT, *OWN))
    places = list(short.places) if short and short.places else None
    if places:
        places = [one for one in places if one in tool.fields]
    parser = flags.parser_for(tool, f"pheasant {said}", places)
    if tool.name in TIMED:
        parser.add_argument(
            "--timings", action="store_true", default=False, help="say where the time went"
        )
    given = parser.parse_args(argv)
    values = flags.values(tool, given, place.knowledge_base)
    try:
        held, others = catalog.call(place, tool, values, given.timeout)
    except Failed as exc:
        full = _full_name(place, values, exc.says)
        if full is None:
            raise
        held, others = catalog.call(place, tool, full, given.timeout)
    if tool.name == "ask_knowledge_base" and "run_id" not in values:
        held = _checked(place, held, values, given.timeout)
    show.show(tool.name, held, others, given)
    if getattr(given, "timings", False) and not given.__dict__.get("json"):
        show.note(show.timings(held))
    return wire.OK


def _checked(place: Region, held: Any, values: dict[str, Any], timeout: float) -> Any:
    late = held.get("late") if isinstance(held, dict) else None
    if not late or late.get("status") != "running":
        return held
    base = held.get("knowledge_base") or values.get("knowledge_base")
    asked = {"action": "answer", "run_id": late["answer"], "wait_seconds": 20}
    try:
        tool = catalog.find(place, "conflicts", (*SHORT, *OWN))
        found, _ = catalog.call(place, tool, {**asked, "knowledge_base": base}, timeout)
    except Failed:
        return held
    if not isinstance(found, dict):
        return held
    more = {"conflicts": found["conflicts"]} if found.get("conflicts") else {}
    return {**held, **more, "late": found}


def list_tools(argv: list[str]) -> int:
    parser = _parser("tools", "every command this pheasant offers you, each with --help")
    parser.add_argument("words", nargs="*", help="only those about these words")
    parser.add_argument("--fresh", action="store_true", help="ask again instead of the held list")
    flags.shared(parser)
    given = parser.parse_args(argv)
    found = catalog.matching(catalog.tools(_region(given), given.fresh), given.words)
    if given.json:
        show.write(
            show.as_json(
                [
                    {
                        "command": one.command,
                        "does": one.first,
                        "changes": not one.reads,
                        "input": one.schema,
                    }
                    for one in found
                ]
            )
        )
        return wire.OK
    wide = max((len(one.command) for one in found), default=0)
    for one in found:
        does = one.first if len(one.first) <= 110 else one.first[:109].rstrip() + "…"
        show.write(f"{one.command:<{wide}}  {does}")
    if not found:
        raise Failed(f"nothing here is about {' '.join(given.words)}")
    return wire.OK


def login(argv: list[str]) -> int:
    parser = _parser("login", "remember a pheasant's address and your key on this computer")
    parser.add_argument("address", nargs="?", default="")
    parser.add_argument("--kb", metavar="NAME", default="", help="the knowledge base to start in")
    parser.add_argument(
        "--key-stdin", action="store_true", help="read the key from what is piped in"
    )
    given = parser.parse_args(argv)
    url = wire.clean_url(given.address or wire.region().url)
    if given.key_stdin:
        key = sys.stdin.readline().strip()
    elif sys.stdin.isatty():
        key = getpass.getpass("Your key (it is not shown; empty for none): ").strip()
    else:
        raise Failed("pipe the key in with --key-stdin, or run this in a terminal", wire.USAGE)
    place = Region(url, key, given.kb, "pheasant login")
    found = len(catalog.tools(place, fresh=True))
    path = wire.save({"url": url, "key": key, "knowledge_base": given.kb})
    show.note(f"{url} answers with {found} commands. Kept in {path}, readable by you alone.")
    return wire.OK


def logout(argv: list[str]) -> int:
    _parser("logout", "forget the address and key kept by login").parse_args(argv)
    show.note("Forgotten." if wire.forget() else "Nothing was kept.")
    return wire.OK


def _files(said: list[str]) -> list[tuple[str, Path]]:
    found: list[tuple[str, Path]] = []
    for one in said:
        path = Path(one)
        if path.is_file():
            found.append((path.name, path))
            continue
        if not path.is_dir():
            raise Failed(f"there is no file or folder at {one}", wire.USAGE)
        root = path.resolve()
        for folder, names, files in os.walk(root):
            names[:] = sorted(
                n for n in names if not n.startswith(".") and n not in SKIPPED_FOLDERS
            )
            for name in sorted(files):
                held = Path(folder) / name
                if name.startswith(".") or held.is_symlink():
                    continue
                found.append((f"{root.name}/{held.relative_to(root).as_posix()}", held))
    if not found:
        raise Failed("those folders hold no files", wire.USAGE)
    return found


def upload(argv: list[str]) -> int:
    parser = _parser(
        "upload", "send files or folders from this computer: documents, pictures, sound or video"
    )
    parser.add_argument("paths", nargs="+", metavar="PATH")
    parser.add_argument("--source", default="uploads", help="the source they go in")
    parser.add_argument(
        "--wait",
        nargs="?",
        const="meaning",
        choices=("words", "meaning", "links"),
        help="wait until they can be found: by their words, by meaning (the default) or with links",
    )
    flags.shared(parser)
    given = parser.parse_args(argv)
    place = _region(given)
    fields = {"source_name": given.source, "background": "false" if given.wait else "true"}
    if place.knowledge_base:
        fields["knowledge_base"] = place.knowledge_base
    files = _files(given.paths)
    form = wire.Form(fields, files)
    show.note(f"Sending {len(files)} file(s), {form.size:,} bytes")
    path = f"{wire.scoped(place.knowledge_base)}/sources/upload"
    sent = wire.send(place, "POST", path, form, headers=form.headers(), timeout=given.timeout)
    with sent as answer:
        held = json.loads(answer.read())
    if given.wait:
        held["visibility"] = _seen(place, held, given)
    show.show("upload", held, [], given)
    return wire.OK


def _seen(place: Region, stored: dict[str, Any], given: argparse.Namespace) -> dict[str, Any]:
    receipt = stored.get("visibility") or {}
    base = place.knowledge_base or stored.get("knowledge_base")
    timeout = given.timeout
    tool = catalog.find(place, "wait_for_visible")
    ends = time.monotonic() + timeout
    while receipt.get("token") and time.monotonic() < ends:
        left = max(1, min(50, int(ends - time.monotonic())))
        wants = {"token": receipt["token"], "timeout_seconds": left, "until": given.wait}
        if base:
            wants["knowledge_base"] = base
        said, _ = catalog.call(place, tool, wants, left + 30)
        if not said.get("timed_out") or said.get("state") in ENDED:
            return said
    if receipt.get("token"):
        raise Failed(
            f"stored, but not searchable after {timeout:.0f} seconds. Look again with: "
            f"pheasant wait-for-visible {receipt['token']}",
            wire.LATER,
        )
    return receipt


def _query(pairs: list[str]) -> str:
    split = []
    for pair in pairs:
        name, mark, said = pair.partition("=")
        if not mark:
            raise Failed(f"--query {pair}: write it as NAME=VALUE", wire.USAGE)
        split.append((name, said))
    return urlencode(split)


def _routes(place: Region, words: list[str]) -> int:
    paths = (wire.ask(place, "GET", "/openapi.json") or {}).get("paths") or {}
    for path, held in sorted(paths.items()):
        for method, about in held.items():
            says = str(about.get("description") or about.get("summary") or "").split("\n")[0]
            line = f"{method.upper():<6} {path}  {says}"
            if all(word.lower() in line.lower() for word in words):
                show.write(line)
    return wire.OK


def api(argv: list[str]) -> int:
    parser = _parser(
        "api", "send any HTTP API request with your address and key: pheasant api GET sources"
    )
    parser.add_argument("method", nargs="?", default="", help="GET, POST, PUT, PATCH or DELETE")
    parser.add_argument("path", nargs="?", default="")
    parser.add_argument("--list", nargs="*", metavar="WORD", help="the routes about these words")
    parser.add_argument("--query", "-q", action="append", default=[], metavar="NAME=VALUE")
    parser.add_argument("--body", metavar="JSON", help="the body, or - to pipe it in")
    flags.shared(parser)
    given = parser.parse_args(argv)
    place = _region(given)
    if given.list is not None:
        return _routes(place, given.list)
    method, path = given.method.upper(), given.path
    if method.startswith("/") and not path:
        method, path = "GET", given.method
    if path and "://" not in path and not path.startswith("/") and path[1:2] != ":":
        path = f"/{path}"
    if method not in {"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD"} or not path.startswith("/"):
        raise Failed("write it as: pheasant api GET sources", wire.USAGE)
    if given.query:
        path += ("&" if "?" in path else "?") + _query(given.query)
    raw = flags._read("-") if given.body == "-" else given.body
    if raw is not None:
        try:
            json.loads(raw)
        except ValueError as exc:
            raise Failed(f"--body is not JSON: {exc}", wire.USAGE) from exc
    more = {"Accept": "*/*"} | ({"Content-Type": "application/json"} if raw is not None else {})
    sent = wire.send(
        place,
        method,
        wire.scoped(place.knowledge_base) + path,
        raw.encode() if raw is not None else None,
        headers=more,
        timeout=given.timeout,
    )
    with sent as answer:
        if given.out and not given.field:
            show.note(f"{given.out}: {wire.keep(answer, given.out):,} bytes")
            return wire.OK
        kind = answer.headers.get_content_type()
        if not (kind.startswith("text/") or "json" in kind or "xml" in kind):
            raise Failed(f"the answer is a file ({kind}): add --out FILE to keep it", wire.USAGE)
        text = answer.read().decode("utf-8", "replace")
    try:
        held = json.loads(text)
    except ValueError:
        show.write(text)
        return wire.OK
    show.show("api", held, [], given)
    return wire.OK


def explicit(argv: list[str]) -> int:
    if not argv or argv[0].startswith("-"):
        raise Failed("write it as: pheasant call search-context ...", wire.USAGE)
    return run_tool(argv[0], argv[1:])


OWN: dict[str, tuple[Callable[[list[str]], int], str]] = {
    "login": (login, "remember a pheasant's address and your key"),
    "logout": (logout, "forget them"),
    "tools": (list_tools, "list every command; add words to narrow it"),
    "upload": (upload, "send files or folders from this computer"),
    "api": (api, "send any HTTP API request"),
    "sets": (sets.main, "steps you keep and run by name"),
    "call": (explicit, "run a command by its full name"),
}


def words() -> str:
    lines = ["ask a running pheasant (any computer, with your key):"]
    lines += [f"  {name:<10} {one.says}" for name, one in SHORT.items()]
    lines += [f"  {name:<10} {says}" for name, (_, says) in OWN.items()]
    lines += [
        "",
        "Everything else pheasant can do is a command too: pheasant tools [words], then",
        "pheasant NAME --help. Answers print as text or JSON (--json), problems on stderr.",
        "Exit codes: 0 done, 1 refused, 2 wrong use, 3 no answer, 4 sign in, 75 try later.",
    ]
    return "\n".join(lines)


def main(argv: list[str]) -> int:
    said, rest = argv[0], argv[1:]
    try:
        return OWN[said][0](rest) if said in OWN else run_tool(said, rest)
    except Failed as exc:
        show.note(exc.says)
        return exc.code
    except BrokenPipeError:
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        return wire.OK
    except KeyboardInterrupt:
        return 130


def takes(argv: list[str], local: Any) -> bool:
    return bool(argv) and not argv[0].startswith("-") and argv[0] not in local
