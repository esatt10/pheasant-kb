from __future__ import annotations

import logging
import re
import threading
import zipfile
from collections import Counter
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextvars import copy_context
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from xml.etree import ElementTree

from pheasant.ingestion.pipeline import sha256_file
from pheasant.media import captions, kinds, moments, records, speech, sponsors
from pheasant.media import pictures as vectors
from pheasant.media.library import Library
from pheasant.media.opening import Opener
from pheasant.media.trouble import NotConnected, Trouble, Unreadable
from pheasant.media.vision import Seen, seen_from
from pheasant.persistence import media_tables as tables
from pheasant.telemetry import usage as metering

logger = logging.getLogger(__name__)

FEW_WORDS = 4
STILL_PIXELS = 768 * 432
PAGE_PIXELS = 1600 * 1240
LOOK_TOKENS = (1100, 260)
LOOKS_AT_ONCE = 4
MOMENTS_AN_HOUR = 90
STILLS_A_MOMENT = 1.6
PLAIN = re.compile(r"[^\W\d_][\w'’-]{3,}")
SMALL_PICTURE = 90


class Stopped(Exception): ...


@dataclass
class Tools:
    config: Any
    state: Any
    opener: Opener
    library: Library
    eyes: Any
    vectors: Any
    alive: Callable[[], None]
    choices: dict[str, Any]
    settings: Any


@dataclass
class Job:
    row: dict[str, Any]
    tools: Tools

    @property
    def content(self) -> str:
        return self.row["content_id"]

    @property
    def name(self) -> str:
        return Path(self.row["relative_path"]).stem.replace("_", " ").replace("-", " ").strip()

    def part(self, step: str, n: int = 0) -> Any:
        return tables.part(self.tools.state, self.content, step, n)

    def parts(self, step: str) -> dict[int, Any]:
        return tables.parts(self.tools.state, self.content, step)

    def keep(self, step: str, payload: Any, n: int = 0) -> Any:
        tables.keep(self.tools.state, self.content, step, n, payload)
        return payload

    def progress(self, done: int, total: int) -> None:
        self.tools.alive()
        tables.change(
            self.tools.state, self.row["artifact_id"], units_done=int(done), units_total=int(total)
        )

    def spent(self, micros: int) -> None:
        if micros:
            self.tools.state.execute(
                "UPDATE media_jobs SET spent_micros=spent_micros+? WHERE artifact_id=?",
                (int(micros), self.row["artifact_id"]),
            )


def look_micros(tools: Tools) -> int:
    from pheasant.telemetry.spend import GUARD

    model = getattr(tools.eyes, "model", None)
    if tools.eyes is None or model == "stub-vision":
        return 0
    return GUARD.call_micros(model, *LOOK_TOKENS, 0) or 0


def _vector_micros(tools: Tools, pixels: int, many: float) -> float:
    settings = tools.config.ingestion.media.pictures
    if tools.vectors is None or settings.provider == "stub":
        return 0.0
    return vectors.cost(settings, pixels, 200) * many


def estimate(job: Job, measured: dict[str, Any]) -> int:
    tools = job.tools
    look = look_micros(tools)
    if job.row["kind"] in {kinds.VIDEO, kinds.AUDIO}:
        hours = measured["duration_ms"] / 3_600_000
        spoken = 0.0
        heard = job.part("words") is not None
        if (
            not heard
            and measured.get("audio")
            and not measured.get("captions")
            and not job.row.get("sidecar")
        ):
            held = tools.config.ingestion.media.speech
            if held.provider == "mai":
                rate = held.dollars_per_hour
                if tools.settings.speech_service == "scribe":
                    rate = held.fallback_dollars_per_hour
                spoken = hours * rate * 1e6
        if not measured.get("video") or job.row["mode"] != "words_and_picture":
            return round(spoken)
        stills = max(1.0, hours * MOMENTS_AN_HOUR * STILLS_A_MOMENT)
        stills = max(0.0, stills - len(job.parts("seen")))
        return round(spoken + stills * (look + _vector_micros(tools, STILL_PIXELS, 1)))
    many = int(measured.get("pages") or 1)
    looked = int(measured.get("to_read", many))
    if measured.get("slides"):
        return round(looked * look + _vector_micros(tools, STILL_PIXELS * 2, many))
    pixels = int(measured.get("pixels") or many * PAGE_PIXELS)
    return round(looked * look + _vector_micros(tools, pixels, 1))


def measure(job: Job, path: Path, work: Path) -> dict[str, Any]:
    held = job.part("measure")
    opener, kind = job.tools.opener, job.row["kind"]
    if held is None:
        if kind in {kinds.VIDEO, kinds.AUDIO}:
            held = opener.ask("probe", path, work)
            held.pop("ok", None)
        elif kind == kinds.PAGES:
            counted = opener.ask("count", path, work)
            held = {"pages": counted["total"], "words": counted["words"]}
        elif kind == kinds.SLIDES:
            found = slide_pictures(path)
            held = {"pages": len(found), "slides": True}
        else:
            made = opener.ask("picture", path, work)
            held = {
                "pages": min(made["total"], len(made["pages"]) or 1),
                "format": made["format"],
                "moving": made["moving"],
                "pixels": sum(_pixels(page, PAGE_PIXELS) for page in made["pages"]),
            }
        job.keep("measure", held)
    settings = job.tools.config.ingestion.media
    if (held.get("duration_ms") or 0) > settings.most_minutes * 60_000:
        raise Unreadable(f"it is longer than {settings.most_minutes // 60} hours", "too_long")
    if (held.get("pages") or 0) > settings.most_pages:
        raise Unreadable(f"it has more than {settings.most_pages} pages", "too_long")
    if kind == kinds.PAGES:
        every = job.row["mode"] == "every"
        authored = bool(job.row.get("sidecar"))
        scanned = 0 if authored else sum(1 for words in held["words"] if words < FEW_WORDS)
        held = {**held, "to_read": len(held["words"]) if every and not authored else scanned}
    elif job.row.get("sidecar") and kind == kinds.PICTURE:
        held = {**held, "to_read": 0}
    return held


def _look(job: Job, step: str, n: int, still: Path, words: str, about: str) -> Seen:
    held = job.part(step, n)
    if held is not None:
        return seen_from(held)
    seen, micros = _seen(job.tools, still, words, about)
    job.keep(step, seen.as_dict(), n)
    job.spent(micros)
    return seen


def _seen(tools: Tools, still: Path, words: str, about: str) -> tuple[Seen, int]:
    with metering.tally() as cost:
        seen = tools.eyes.look(still, words=words, about=about)
    return seen, cost.micros or look_micros(tools)


def _look_ahead(job: Job, step: str, rows: Sequence[tuple[int, str, str, str]]) -> None:
    if job.tools.eyes is None:
        return
    held = job.parts(step)
    left = {}
    for n, name, words, about in rows:
        still = job.tools.library.find(job.content, name) if n not in held else None
        if still is not None:
            left[n] = (still, words, about)
    if len(left) < 2:
        return
    stop = threading.Event()

    def one(row: tuple[Path, str, str]) -> tuple[Seen, int] | None:
        return None if stop.is_set() else _seen(job.tools, *row)

    trouble: Exception | None = None
    with ThreadPoolExecutor(LOOKS_AT_ONCE, "media-look") as pool:
        asked = {pool.submit(copy_context().run, one, row): n for n, row in left.items()}
        try:
            for done in as_completed(asked):
                try:
                    found = done.result()
                except Exception as exc:
                    trouble = trouble or exc
                    stop.set()
                    continue
                if found is not None:
                    job.keep(step, found[0].as_dict(), asked[done])
                    job.spent(found[1])
                    job.tools.alive()
        finally:
            stop.set()
    if trouble is not None:
        raise trouble


def _pixels(size: dict[str, Any] | None, usual: int) -> int:
    return int(size["width"]) * int(size["height"]) if size else usual


def _draw_vectors(job: Job, rows: list[tuple[str, int, str]]) -> None:
    if job.tools.vectors is None or not rows:
        return
    done = {row["still"] for row in job.parts("vector").values()}
    left = [row for row in rows if row[0] not in done]
    first = len(done)
    for at in range(0, len(left), vectors.MOST_AT_ONCE):
        some = left[at : at + vectors.MOST_AT_ONCE]
        job.tools.alive()
        found = [job.tools.library.find(job.content, still) for still, _, _ in some]
        ready = [
            (path, pixels, text)
            for path, (_, pixels, text) in zip(found, some, strict=True)
            if path
        ]
        names = [still for path, (still, _, _) in zip(found, some, strict=True) if path]
        try:
            made, micros = job.tools.vectors.pictures(ready)
        except NotConnected:
            return
        for number, (still, vector) in enumerate(zip(names, made, strict=True)):
            job.keep("vector", {"still": still, "v": vectors.pack(vector)}, first + at + number)
        job.spent(micros)


def _keep_still(job: Job, name: str, made: Path) -> str:
    job.tools.library.keep(job.content, name, made)
    return name


def read_picture(job: Job, path: Path, work: Path) -> dict[str, Any]:
    made = job.part("drawn")
    if made is None:
        reply = job.tools.opener.ask("picture", path, work)
        made = {"pages": [], "total": reply["total"], "format": reply["format"]}
        for page in reply["pages"]:
            name = _keep_still(job, f"page-{page['page']:05d}", work / page["file"])
            made["pages"].append(
                {
                    "page": page["page"],
                    "still": name,
                    "width": page["width"],
                    "height": page["height"],
                }
            )
        job.keep("drawn", made)
    units, total = [], len(made["pages"])
    if not job.row.get("sidecar"):
        _look_ahead(job, "seen", [(p["page"], p["still"], "", job.name) for p in made["pages"]])
    for page in made["pages"]:
        still = job.tools.library.find(job.content, page["still"])
        unit = {"page": page["page"], "still": page["still"]}
        if still is not None and job.tools.eyes is not None and not job.row.get("sidecar"):
            seen = _look(job, "seen", page["page"], still, "", job.name)
            unit.update(shown=seen.text, seen=seen.description, regions=list(seen.regions))
        units.append(unit)
        job.progress(len(units), total)
    _draw_vectors(
        job,
        [
            (u["still"], _pixels(p, PAGE_PIXELS), f"{job.name}. {u.get('seen') or ''}"[:400])
            for u, p in zip(units, made["pages"], strict=True)
        ],
    )
    return {"kind": kinds.PICTURE, "units": units, "notes": _eyes_note(job)}


def _eyes_note(job: Job) -> list[str]:
    return ["no_vision"] if job.tools.eyes is None else []


def _draw_pages(job: Job, path: Path, work: Path, total: int, step: str, prefix: str) -> list[dict]:
    drawn = job.parts(step)
    for first in range(1, total + 1, 8):
        batch = range(first, min(total, first + 7) + 1)
        if all(page in drawn for page in batch):
            continue
        job.tools.alive()
        reply = job.tools.opener.ask("pages", path, work, first=batch[0], last=batch[-1])
        for page in reply["pages"]:
            name = _keep_still(job, f"{prefix}-{page['page']:05d}", work / page["file"])
            row = {
                "page": page["page"],
                "still": name,
                "width": page["width"],
                "height": page["height"],
                "lines": page["lines"],
            }
            drawn[page["page"]] = job.keep(step, row, page["page"])
    return [drawn[page] for page in sorted(drawn)]


def read_pages(job: Job, path: Path, work: Path) -> dict[str, Any]:
    measured = job.part("measure")
    drawn = _draw_pages(job, path, work, measured["pages"], "page", "page")
    every = job.row["mode"] == "every"
    units = []
    if not job.row.get("sidecar"):
        few = [p for p in drawn if every or measured["words"][p["page"] - 1] < FEW_WORDS]
        _look_ahead(job, "seen", [(p["page"], p["still"], "", job.name) for p in few])
    for page in drawn:
        words = measured["words"][page["page"] - 1]
        unit = {"page": page["page"], "still": page["still"]}
        wanted = (every or words < FEW_WORDS) and not job.row.get("sidecar")
        still = job.tools.library.find(job.content, page["still"]) if wanted else None
        if still is not None and job.tools.eyes is not None:
            seen = _look(job, "seen", page["page"], still, "", job.name)
            shown = seen.text if words < FEW_WORDS else ""
            unit.update(shown=shown, seen=seen.description, regions=list(seen.regions))
        units.append(unit)
        job.progress(len(units), len(drawn))
    _draw_vectors(
        job, [(p["still"], _pixels(p, PAGE_PIXELS), f"{job.name}, page {p['page']}") for p in drawn]
    )
    needed = any(words < FEW_WORDS for words in measured["words"])
    return {"kind": kinds.PAGES, "units": units, "notes": _eyes_note(job) if needed else []}


def slide_pictures(path: Path) -> list[tuple[int, int, str]]:
    found: list[tuple[int, int, str]] = []
    spot = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
    try:
        with zipfile.ZipFile(path) as deck:
            names = set(deck.namelist())
            order = [
                (int(m.group(1)), name)
                for name in names
                if (m := re.fullmatch(r"ppt/slides/slide(\d+)\.xml", name))
            ]
            for number, name in sorted(order):
                links = f"ppt/slides/_rels/slide{number}.xml.rels"
                if links not in names or deck.getinfo(links).file_size > 4 << 20:
                    continue
                targets = {
                    link.get("Id"): "ppt/" + str(link.get("Target")).replace("../", "")
                    for link in ElementTree.fromstring(deck.read(links))
                    if str(link.get("Type")).endswith("/image")
                }
                if deck.getinfo(name).file_size > 32 << 20:
                    continue
                used = [
                    node.get(f"{spot}embed")
                    for node in ElementTree.fromstring(deck.read(name)).iter()
                    if node.tag.endswith("}blip")
                ]
                held = [targets[u] for u in dict.fromkeys(used) if targets.get(u) in names]
                found += [(number, slot, member) for slot, member in enumerate(held, start=1)]
            most = max(2, len(order) // 2)
            often = Counter(member for _, _, member in found)
            return [
                row
                for row in found
                if (often[row[2]] <= most or len(order) < 4)
                and kinds.suffix_of(row[2]) in kinds.PICTURES
                and deck.getinfo(row[2]).file_size <= 64 << 20
            ]
    except (zipfile.BadZipFile, ElementTree.ParseError, KeyError, OSError) as exc:
        raise Unreadable(f"the presentation is damaged: {exc}", "damaged") from exc


def read_slides(job: Job, path: Path, work: Path) -> dict[str, Any]:
    wanted = slide_pictures(path)
    whole: dict[int, dict[str, Any]] = {}
    copy = job.row.get("file_path") and Path(job.row["file_path"]).with_suffix(".pdf")
    if copy and copy.is_file():
        held = work / "copy.pdf"
        held.write_bytes(copy.read_bytes())
        held.chmod(0o644)
        total = job.tools.opener.ask("count", held, work)["total"]
        whole = {p["page"]: p for p in _draw_pages(job, held, work, total, "slide", "slide")}
    units, by_member = [], {}
    drawn = job.parts("drawn")
    for number, (slide, slot, member) in enumerate(wanted):
        if member not in by_member:
            row = drawn.get(number)
            if row is None:
                held = work / f"member{kinds.suffix_of(member)}"
                with zipfile.ZipFile(path) as deck:
                    held.write_bytes(deck.read(member))
                held.chmod(0o644)
                try:
                    page = job.tools.opener.ask("picture", held, work, last=1)["pages"][0]
                except Unreadable as exc:
                    row = {"skipped": exc.reason}
                else:
                    if min(page["width"], page["height"]) < SMALL_PICTURE:
                        row = {"skipped": "small"}
                    else:
                        name = _keep_still(job, f"picture-{number:05d}", work / page["file"])
                        row = {"still": name, "width": page["width"], "height": page["height"]}
                job.keep("drawn", row, number)
            by_member[member] = (number, row)
        at, row = by_member[member]
        if "still" not in row:
            continue
        unit = {"page": slide, "slot": slot, "still": row["still"]}
        still = job.tools.library.find(job.content, row["still"])
        if still is not None and job.tools.eyes is not None:
            seen = _look(job, "seen", at, still, "", f"{job.name}, slide {slide}")
            unit.update(shown=seen.text, seen=seen.description, regions=list(seen.regions))
        if slide in whole:
            unit["slide_still"] = whole[slide]["still"]
        units.append(unit)
        job.progress(number + 1, len(wanted))
    for slide, page in whole.items():
        text = "\n".join(line["text"] for line in page["lines"])
        units.append(
            {
                "page": slide,
                "still": page["still"],
                "slide_still": page["still"],
                "shown": text or f"{job.name}, slide {slide}",
                "seen": "",
                "regions": page["lines"][:40],
            }
        )
    rows = {
        u["still"]: (u["still"], STILL_PIXELS * 2, f"{job.name}, slide {u['page']}") for u in units
    }
    _draw_vectors(job, list(rows.values()))
    return {"kind": kinds.SLIDES, "units": units, "notes": _eyes_note(job) if wanted else []}


def hints(texts: list[str], name: str) -> tuple[str, ...]:
    counted: Counter[str] = Counter()
    for text in [name, *texts]:
        for line in text.splitlines():
            for word in re.findall(r"[\w'’.&/-]+(?: [A-Z][\w'’&-]+)*", line):
                word = word.strip(".-/'’ ")
                odd = any(c.isupper() for c in word) or any(c.isdigit() for c in word)
                if 3 <= len(word) <= 50 and odd and len(word.split()) <= 5 and not word.isdigit():
                    counted[word] += 1
    return tuple(word for word, _ in counted.most_common(speech.MOST_HINTS))


def _stills(job: Job, path: Path, work: Path, times: list[int]) -> dict[int, dict[str, Any]]:
    held = {int(k): v for k, v in job.parts("still").items()}
    left = [at for at in times if at not in held]
    for at in range(0, len(left), 12):
        some = left[at : at + 12]
        job.tools.alive()
        reply = job.tools.opener.ask("stills", path, work, at_ms=some)
        for asked, made in zip(some, reply["stills"], strict=True):
            row: dict[str, Any] = {"still": None}
            if made["file"]:
                row = {"still": _keep_still(job, f"at-{asked}", work / made["file"])}
            held[asked] = job.keep("still", row, asked)
    return held


def _own_words(job: Job, path: Path, work: Path, measured: dict[str, Any]) -> list | None:
    authored = job.row.get("sidecar")
    if authored:
        name, _, text = authored.partition("\n")
        rows = captions.parse(name, text, measured["duration_ms"])
        if rows:
            return rows
    for track in measured.get("captions") or ():
        made = job.tools.opener.ask("captions", path, work, index=track["index"])
        rows = captions.cues((work / made["file"]).read_text("utf-8", "replace"))
        if rows:
            return rows
    return None


def _listen(job: Job, path: Path, work: Path, measured: dict, shown: list[str]) -> dict[str, Any]:
    held = job.part("words")
    if held is not None:
        return held
    if not measured.get("audio"):
        return job.keep("words", {"rows": [], "notes": ["no_sound"], "service": None})
    authored = _own_words(job, path, work, measured)
    if authored is not None:
        rows = [row.as_dict() for row in authored]
        return job.keep(
            "words", {"rows": rows, "notes": ["captions"], "service": "its own captions"}
        )
    settings = job.tools.config.ingestion.media.speech
    pauses = job.part("pauses") or []

    def cut(start: int, end: int) -> Path:
        job.tools.alive()
        whole = start == 0 and end >= measured["duration_ms"]
        args = {} if whole else {"start_ms": start, "end_ms": end}
        made = job.tools.opener.ask("sound", path, work, out=f"part-{start}.ogg", **args)
        return work / made["file"]

    def keep(number: int, payload: dict[str, Any]) -> None:
        job.keep("heard", payload, number)
        job.spent(payload["micros"])

    try:
        heard = speech.listen(
            settings,
            speech.Listening(
                measured["duration_ms"],
                [(int(a), int(b)) for a, b in pauses],
                hints(shown, job.name),
                bool(job.tools.choices.get("needs_speakers")),
                job.tools.settings.speech_service,
                tables.seconds_since(job.row.get("down_since")),
                job.parts("heard"),
            ),
            cut,
            keep,
        )
    except NotConnected as exc:
        logger.warning("%s: the sound was not read: %s", job.row["relative_path"], exc.reason)
        return {"rows": [], "notes": ["no_speech_service"], "service": None}
    return job.keep(
        "words",
        {
            "rows": [row.as_dict() for row in heard.rows],
            "notes": list(heard.notes),
            "service": heard.service,
            "language": heard.language,
        },
    )


def seeks_sponsors(settings: Any, chosen: dict[str, Any], origin: str) -> bool:
    choice = chosen.get("sponsors") or "auto"
    return settings.sponsors != "keep" and (
        choice == "on" or (choice == "auto" and origin == "online")
    )


def _sponsors(job: Job, rows: list, shown: list[tuple[int, str]]) -> list[sponsors.Segment]:
    held = job.part("sponsors")
    if held is None:
        seeks = seeks_sponsors(job.tools.settings, job.tools.choices, job.row["origin"])
        if not seeks or not rows or job.tools.eyes is None:
            return []
        found = sponsors.find(rows, shown, job.tools.eyes.write)
        held = job.keep("sponsors", [segment.as_dict() for segment in found])
    return [
        sponsors.Segment(s["start_ms"], s["end_ms"], s["sponsor"], s["certainty"]) for s in held
    ]


def read_recording(job: Job, path: Path, work: Path) -> dict[str, Any]:
    measured = job.part("measure")
    duration = measured["duration_ms"]
    video = (measured.get("video") or [None])[0]
    picture = bool(video) and job.row["mode"] == "words_and_picture"
    notes: list[str] = []
    changes: list[int] = []
    if picture:
        held = job.part("changes")
        if held is None:
            job.tools.alive()
            held = job.tools.opener.ask(
                "scenes",
                path,
                work,
                width=video["width"],
                height=video["height"],
                duration_ms=duration,
            )["changes"]
            job.keep("changes", held)
        changes = held
    if measured.get("audio") and job.part("pauses") is None:
        job.tools.alive()
        made = job.tools.opener.ask("sound", path, work, out="listen.ogg")
        job.keep("pauses", made["pauses"])
        (work / made["file"]).unlink(missing_ok=True)
    pauses = [(int(a), int(b)) for a, b in job.part("pauses") or []]
    middles = [(a + b) // 2 for a, b in pauses]
    quiet = not measured.get("audio")
    cuts = moments.cut(duration, changes, middles, quiet=quiet)
    stills: dict[int, dict[str, Any]] = {}
    shown_first: dict[int, Seen] = {}
    if picture:
        times = sorted({t for m in cuts for t in moments.still_times(m, changes)})
        stills = _stills(job, path, work, times)
    about = f"a video called {job.name}"
    if picture and job.tools.eyes is not None:
        early = [m for m in cuts if stills.get(moments.still_times(m, changes)[0], {}).get("still")]
        for moment in early[:: max(1, len(early) // 6)][:6]:
            at = moments.still_times(moment, changes)[0]
            still = job.tools.library.find(job.content, stills[at]["still"])
            if still is not None:
                shown_first[at] = _look(job, "seen", at, still, "", about)
    words = _listen(job, path, work, measured, [seen.text for seen in shown_first.values()])
    rows = records.rows_from(words["rows"])
    notes += words["notes"]
    on_screen = sorted((at, seen.text) for at, seen in shown_first.items() if seen.text)
    segments = _sponsors(job, rows, on_screen)
    if segments:
        edges = [edge for s in segments for edge in (s.start_ms, s.end_ms)]
        cuts = moments.cut(duration, changes, middles, edges, quiet=quiet)
        if picture:
            times = sorted({t for m in cuts for t in moments.still_times(m, changes)})
            stills = _stills(job, path, work, times)
    units, asked = [], []
    divided = list(zip(cuts, records.divide(rows, cuts), strict=True))
    if picture:
        ahead = [
            (at, name, " ".join(row.text for row in said), about)
            for moment, said in divided
            for at in moments.still_times(moment, changes)
            if (name := (stills.get(at) or {}).get("still"))
        ]
        _look_ahead(job, "seen", ahead)
    for number, (moment, said) in enumerate(divided):
        unit: dict[str, Any] = {
            "n": number,
            "start_ms": moment.start_ms,
            "end_ms": moment.end_ms,
            "said": records.said_rows(said),
        }
        texts, seens = [], []
        for at in moments.still_times(moment, changes) if picture else []:
            still = (stills.get(at) or {}).get("still")
            held = job.tools.library.find(job.content, still) if still else None
            if held is None:
                continue
            if "still" not in unit:
                unit["still"] = still
            if job.tools.eyes is not None:
                spoken = " ".join(row.text for row in said)
                seen = _look(job, "seen", at, held, spoken, about)
                if seen.text and seen.text not in texts:
                    texts.append(seen.text)
                if seen.description and seen.description not in seens:
                    seens.append(seen.description)
                unit.setdefault("regions", list(seen.regions))
            asked.append(
                (still, STILL_PIXELS, f"{job.name}. {' '.join(r.text for r in said)}"[:400])
            )
            unit.setdefault("stills", []).append(still)
        unit["shown"], unit["seen"] = "\n".join(texts), " ".join(seens)
        found = sponsors.mark_for(segments, moment.start_ms, moment.end_ms)
        if found is not None:
            unit["sponsor"] = found.as_dict()
        units.append(unit)
        job.progress(number + 1, len(cuts))
    _draw_vectors(job, asked)
    if (
        segments
        and sponsors.share([s for s in segments if s.mark == "sure"], duration) > sponsors.ASK_SHARE
    ):
        notes.append("ask_sponsors")
    if picture and job.tools.eyes is None:
        notes.append("no_vision")
    _playable(job, path, work, measured)
    return {
        "kind": job.row["kind"],
        "duration_ms": duration,
        "title": measured.get("title") or job.name,
        "units": units,
        "service": words.get("service"),
        "language": words.get("language"),
        "speakers": len({row.speaker for row in rows if row.speaker}),
        "notes": list(dict.fromkeys(notes)),
    }


def _playable(job: Job, path: Path, work: Path, measured: dict[str, Any]) -> None:
    if job.part("playable") is not None:
        return
    suffix = path.suffix.lower()
    video = (measured.get("video") or [{}])[0].get("codec")
    audio = (measured.get("audio") or [{}])[0].get("codec")
    plays = suffix in kinds.PLAYED_AS_IS and (video in {None, "h264", "vp8", "vp9", "av1"})
    if plays and job.row["origin"] == "own" and job.row.get("file_path") and not _is_pending(job):
        job.keep("playable", {"original": True})
        return
    if _is_pending(job) and job.row["origin"] == "online":
        job.keep("playable", {"original": False, "file": None})
        return
    job.tools.alive()
    try:
        made = job.tools.opener.ask("playable", path, work, video=video, audio=audio)
    except Unreadable as exc:
        job.keep("playable", {"original": plays, "file": None, "reason": exc.reason})
        return
    ending = Path(made["file"]).suffix
    job.tools.library.keep(job.content, "playable", work / made["file"], ending)
    job.keep("playable", {"original": False, "file": f"playable{ending}", "mime": made["mime"]})


def _is_pending(job: Job) -> bool:
    return "media-pending" in str(job.row.get("file_path") or "")


READERS = {
    kinds.PICTURE: read_picture,
    kinds.PAGES: read_pages,
    kinds.SLIDES: read_slides,
    kinds.VIDEO: read_recording,
    kinds.AUDIO: read_recording,
}


def _opened(job: Job) -> Path:
    path = Path(str(job.row.get("file_path") or ""))
    if not job.row.get("file_path") or not path.is_file():
        raise Unreadable("the file is no longer there; sync the source again", "gone")
    limit = job.tools.config.ingestion.media.most_file_gigabytes
    if path.stat().st_size > limit * (1 << 30):
        raise Unreadable(f"it is larger than {limit:g} GB", "too_large")
    return path


def measure_job(job: Job) -> dict[str, Any]:
    path = _opened(job)
    with job.tools.opener.desk(path) as (held, work):
        measured = measure(job, held, work)
    return {
        "duration_ms": measured.get("duration_ms"),
        "pages": measured.get("pages"),
        "estimate_micros": estimate(job, measured),
    }


def read_job(job: Job) -> dict[str, Any]:
    path = _opened(job)
    with job.tools.opener.desk(path) as (held, work):
        if sha256_file(held) != job.row["sha256"]:
            raise Unreadable("the file changed while it waited; sync the source again", "changed")
        if job.part("measure") is None:
            measure(job, held, work)
        record = READERS[job.row["kind"]](job, held, work)
    job.keep("record", {**record, "mode": job.row["mode"]})
    if _is_pending(job):
        path.unlink(missing_ok=True)
    return record


def finished(state: Any, content: str, mode: str) -> dict[str, Any] | None:
    record = tables.part(state, content, "record")
    return record if record is not None and record.get("mode") == mode else None


def describe_trouble(exc: BaseException) -> tuple[str, str]:
    if isinstance(exc, Trouble):
        return exc.reason[:500], exc.code
    return f"{type(exc).__name__}: {exc}"[:500], "failed"
