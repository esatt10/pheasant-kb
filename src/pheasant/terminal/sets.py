from __future__ import annotations

import argparse
import json
import time
from pathlib import Path
from typing import Any
from urllib.parse import quote

from pheasant.terminal import flags, show, wire
from pheasant.terminal.wire import Failed, Region

SAYS = "steps you keep and run by name: list, show, run, save, edit, share, put-away, bring-back"
OVER = frozenset({"done", "stopped", "ended"})
BAD = frozenset({"failed", "unsure", "refused", "unclear"})
MARKS = {
    "done": "ok",
    "following": "..",
    "running": "..",
    "failed": "no",
    "unsure": "??",
    "refused": "no",
    "unclear": "??",
    "undone": "un",
    "skipped": "--",
}
LOOK_SECONDS = 2.0


def _parser() -> flags.Parser:
    parser = flags.Parser(prog="pheasant sets", description=SAYS, allow_abbrev=False)
    does = parser.add_subparsers(dest="do", parser_class=flags.Parser, metavar="WHAT")
    every: dict[str, argparse.ArgumentParser] = {}
    for name, says in (
        ("list", "your sets, those shared with you and the ready ones"),
        ("show", "one set with its steps, its blanks and its versions"),
        ("run", "get a set ready, print its link and wait until it ends"),
        ("save", "keep steps under a name"),
        ("edit", "change a set's name, line or steps"),
        ("share", "let a knowledge base's members run it with their own rights"),
        ("put-away", "put a set away"),
        ("bring-back", "bring one back"),
        ("follow", "wait for steps that run, by the id run printed"),
        ("stop", "stop them before the next step"),
        ("go-on", "go on from the first step not done"),
        ("undo", "take back what can be undone, last step first"),
    ):
        one = does.add_parser(name, help=says, description=says, allow_abbrev=False)
        every[name] = one
        if name != "list":
            one.add_argument("name", metavar="STEPS" if name in LISTS else "SET")
        flags.shared(one)
    every["list"].add_argument("--tab", default="", help="only those of one tab, such as gtm")
    every["list"].add_argument("--away", action="store_true", help="the ones you put away")
    for name in ("run", "go-on"):
        one = every[name]
        one.add_argument("--no-wait", action="store_true", help="print the link and leave")
        one.add_argument(
            "--yes",
            action="store_true",
            help="press the steps you can undo; the others still wait for you, signed in",
        )
    every["run"].add_argument("--page", help="what is open, such as gtm/companies/acme")
    every["run"].epilog = "Any other --NAME VALUE fills a blank: --company acme"
    every["save"].add_argument("--from", dest="from_list", help="steps you ran, by their id")
    every["share"].add_argument("--private", action="store_true", help="keep it to yourself again")
    for name in ("save", "edit"):
        every[name].add_argument("--about", help="one line on what it is for")
        every[name].add_argument("--steps", help="the steps as JSON, or @FILE, or - to pipe them")
    every["edit"].add_argument("--rename", help="the new name")
    return parser


LISTS = frozenset({"follow", "stop", "go-on", "undo"})


def _blanks(left: list[str]) -> dict[str, Any]:
    found: dict[str, list[str]] = {}
    while left:
        name, mark, said = left.pop(0).partition("=")
        if not name.startswith("--") or (not mark and (not left or left[0].startswith("--"))):
            raise Failed(f"{name}: write a blank as --NAME VALUE", wire.USAGE)
        found.setdefault(name[2:].replace("-", "_"), []).append(said if mark else left.pop(0))
    return {name: many[0] if len(many) == 1 else many for name, many in found.items()}


def _steps(said: str | None) -> list[dict[str, Any]] | None:
    if said is None:
        return None
    if said == "-":
        said = flags._read("-")
    elif said.startswith("@"):
        try:
            said = Path(said[1:]).read_text("utf-8")
        except OSError as exc:
            raise Failed(f"{said[1:]} could not be read: {exc}", wire.USAGE) from exc
    try:
        found = json.loads(said)
    except ValueError as exc:
        raise Failed(f"--steps is not JSON: {exc}", wire.USAGE) from exc
    if not isinstance(found, list):
        raise Failed("--steps is a list of steps", wire.USAGE)
    return found


def _line(one: dict[str, Any]) -> str:
    count = len(one["steps"])
    more = [f"{count} step{'' if count == 1 else 's'}", one["origin"]]
    more += [f"needs --{blank['name']}" for blank in one["blanks"] if blank["from"] == "page"]
    more += [f"does not run: {one['problem']}"] if one["problem"] else []
    return f"{one['slug']:<28}  {one['name']} ({', '.join(more)})"


def _told(one: dict[str, Any]) -> str:
    lines = [_line(one)] + ([f"  {one['about']}"] if one["about"] else [])
    for step in one["steps"]:
        said = ", ".join(f"{row['label'].lower()} {row['value']}" for row in step["with"])
        more = [f"after {', '.join(map(str, step['after']))}"] if step["after"] else []
        more += [f"cost: {step['cost']}"] if step["cost"] else []
        more += ["you may not do this"] if not step["allowed"] else []
        lines.append(f"  {step['n']}. {step['does']}: {said}" + "".join(f"; {m}" for m in more))
    return "\n".join(lines)


def _card(steps: list[dict[str, Any]]) -> str:
    lines = []
    for one in steps:
        mark = MARKS.get(one["state"], "  ")
        says = one.get("problem") or one.get("error") or one.get("says") or ""
        lines.append(f"[{mark}] {one['n']}. {one['title']}" + (f": {says}" if says else ""))
        if one["state"] == "ready":
            lines += [f"        {row['label']}: {row['value']}" for row in one["rows"]]
            lines += [f"        {said}" for said in one["warnings"]]
            lines += [f"        Cost: {one['cost']}"] if one.get("cost") else []
    return "\n".join(lines)


def _press(place: Region, list_id: str, held: dict[str, Any]) -> dict[str, Any]:
    plain = [
        one["n"]
        for one in held["steps"]
        if one["press"] == "plain" and one["state"] == "ready" and not one["pressed"]
    ]
    if held["state"] != "waiting" or not plain or not held.get("approval"):
        return held
    body = {"do": "press", "steps": plain, "approval": held["approval"]}
    return wire.ask(place, "POST", f"/agent/lists/{list_id}", body)


def _waited(place: Region, list_id: str, given: argparse.Namespace) -> dict[str, Any]:
    ends = time.monotonic() + given.timeout
    path = f"/agent/lists/{list_id}"
    shown = ""
    while True:
        left = max(0.0, ends - time.monotonic())
        held = wire.ask(place, "GET", f"{path}?wait={min(25.0, left):.0f}", timeout=left + 60)
        if getattr(given, "yes", False):
            held = _press(place, list_id, held)
        if held["state"] in OVER or not left:
            return held
        if held["state"] == "waiting":
            if (link := held.get("link") or "") and link != shown:
                show.note(f"Waits for you: {link}")
                shown = link
            time.sleep(min(LOOK_SECONDS, left))


def _ended(held: dict[str, Any], given: argparse.Namespace) -> int:
    if given.json or given.field or given.out:
        show.show("sets", held, [], given)
    else:
        show.write(_card(held["steps"]))
    if held["state"] == "waiting":
        show.note(f"Still waits for you: {held.get('link')}")
        return wire.LATER
    if held["state"] == "working":
        show.note(f"Still at work. Look again: pheasant sets follow {held['id']}")
        return wire.LATER
    bad = any(one["state"] in BAD for one in held["steps"])
    return wire.REFUSED if bad or held["state"] == "stopped" else wire.OK


def _run(place: Region, given: argparse.Namespace, left: list[str]) -> int:
    body = {
        "values": _blanks(left),
        **({"page": given.page} if given.page else {}),
        **({"knowledge_base": place.knowledge_base} if place.knowledge_base else {}),
    }
    held = wire.ask(place, "POST", f"/agent/sets/{quote(given.name, safe='')}/run", body)
    if not held.get("list"):
        show.write(held["text"])
        return wire.OK if held["state"] == "done" else wire.REFUSED
    if not given.json:
        show.write(_card(held["steps"]))
    show.note(f"Follow it: pheasant sets follow {held['list']}")
    if given.no_wait and not given.yes:
        show.note(f"Waits for you: {held['link']}")
        return wire.LATER
    if given.no_wait:
        now = wire.ask(place, "GET", f"/agent/lists/{held['list']}")
        return _ended(_press(place, held["list"], now), given)
    return _ended(_waited(place, held["list"], given), given)


def _on_list(place: Region, given: argparse.Namespace) -> int:
    path = f"/agent/lists/{quote(given.name, safe='')}"
    if given.do != "follow":
        does = {"stop": "stop", "go-on": "go_on", "undo": "undo"}[given.do]
        held = wire.ask(place, "POST", path, {"do": does})
        if given.do != "go-on" or given.no_wait:
            show.write(_card(held["steps"]))
            return wire.OK
    return _ended(_waited(place, given.name, given), given)


def main(argv: list[str]) -> int:
    parser = _parser()
    given, left = parser.parse_known_args(argv or ["list"])
    if given.do is None:
        raise Failed("write it as: pheasant sets list", wire.USAGE)
    if left and given.do != "run":
        raise Failed(f"unknown: {' '.join(left)}\nSee: pheasant sets --help", wire.USAGE)
    place = wire.region(given.region, given.kb)
    if given.do == "run":
        return _run(place, given, left)
    if given.do in LISTS:
        return _on_list(place, given)
    if given.do == "list":
        query = f"?tab={quote(given.tab)}&away={'true' if given.away else 'false'}"
        held = wire.ask(place, "GET", f"/agent/sets{query}")
        text = "\n".join(_line(one) for one in held["sets"]) or "You have no sets yet."
    elif given.do == "save":
        body = {"name": given.name, "about": given.about or "", "from_list": given.from_list}
        held = wire.ask(place, "POST", "/agent/sets", {**body, "steps": _steps(given.steps) or []})
        text = _told(held)
    else:
        held, text = _on_set(place, given)
    if given.json or given.field or given.out:
        show.show("sets", held, [], given)
    else:
        show.write(text)
    return wire.OK


def _on_set(place: Region, given: argparse.Namespace) -> tuple[dict[str, Any], str]:
    path = f"/agent/sets/{quote(given.name, safe='')}"
    if given.do == "put-away":
        held = wire.ask(place, "DELETE", path)
        return held, f"{held['name']} is put away. Bring it back: pheasant sets bring-back"
    if given.do == "bring-back":
        held = wire.ask(place, "POST", f"{path}/bring-back")
        return held, _told(held)
    if given.do == "share":
        if not given.private and not place.knowledge_base:
            raise Failed("say with whom: --kb NAME, or --private", wire.USAGE)
        base = None if given.private else place.knowledge_base
        held = wire.ask(place, "POST", f"{path}/share", {"knowledge_base": base})
        return held, _told(held)
    held = wire.ask(place, "GET", path)
    if given.do == "edit":
        said = {"name": given.rename, "about": given.about, "steps": _steps(given.steps)}
        body = {key: one for key, one in said.items() if one is not None}
        if not body:
            raise Failed("say what to change: --rename, --about or --steps", wire.USAGE)
        held = wire.ask(place, "PUT", path, {**body, "version": held["version"]})
    return held, _told(held)
