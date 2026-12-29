from __future__ import annotations

import json
import logging
import os
import re
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from pheasant.persistence.upkeep_tables import stamp
from pheasant.registry.kb_names import owner_of
from pheasant.upkeep import items, registry

logger = logging.getLogger(__name__)

Found = dict[str, tuple[int, str, str | None]]
SHA = re.compile(r"[0-9a-f]{64}")
PARTIAL_DAYS = 1
MAX_BATCH = 2000


class RefusedError(ValueError):
    pass


@dataclass
class Env:
    config: Any
    state: Any
    now: datetime
    skipped: dict[str, str] = field(default_factory=dict)

    @property
    def settings(self) -> Any:
        return self.config.upkeep


@dataclass(frozen=True)
class Tidy:
    id: str
    label: str
    reason: str
    count: Callable[[Env], tuple[int, int]]
    step: Callable[[Env, int], tuple[int, int]]
    names: Callable[[Env], list[str]] | None = None


@dataclass(frozen=True)
class Hold:
    id: str
    label: str
    reason: str
    roots: Callable[[Env], list[Path]]
    unused: Callable[[Env, Path, dict[str, str]], Found]


def words_days(env: Env) -> int:
    from pheasant.persistence import run_store

    held = run_store.switch(env.state, env.config.knowledge_base_id).get("settings") or {}
    return int(held.get("session_words_days") or env.config.agents.session_words_days)


def delete_rows(state: Any, table: str, where: str, params: tuple[Any, ...], limit: int) -> int:
    if not registry.may_delete(table):
        raise RefusedError(f"{table} is not Upkeep's to clear")
    return len(
        state.execute_returning(
            f"DELETE FROM {table} WHERE ctid = ANY(ARRAY(SELECT ctid FROM {table} "
            f"WHERE {where} LIMIT ?)) RETURNING 1",
            (*params, limit),
        )
    )


def aged(rule: registry.AgedRows) -> Tidy:
    def count(env: Env) -> tuple[int, int]:
        if not registry.may_delete(rule.table):
            raise RefusedError(f"{rule.table} is not Upkeep's to clear")
        rows = env.state.rows(
            f"SELECT COUNT(*) AS n, COALESCE(SUM(pg_column_size(t.*)),0) AS b "
            f"FROM {rule.table} t WHERE {rule.where}",
            rule.params(env),
        )
        return int(rows[0]["n"]), int(rows[0]["b"])

    def step(env: Env, limit: int) -> tuple[int, int]:
        done = delete_rows(env.state, rule.table, rule.where, rule.params(env), limit)
        return done, 0

    return Tidy(rule.id, rule.label, rule.reason, count, step)


def ago(env: Env, **span: float) -> str:
    return (env.now - timedelta(**span)).isoformat()


_KEPT_EVENTS = (
    "finished_at IS NOT NULL AND finished_at < ? AND id NOT IN ("
    "SELECT DISTINCT ON (source_id) id FROM sync_events WHERE finished_at IS NOT NULL "
    "ORDER BY source_id, finished_at DESC, id DESC) "
    "AND (finished_at < ? OR NOT EXISTS (SELECT 1 FROM change_cursors c WHERE NOT EXISTS ("
    "SELECT 1 FROM change_acks a WHERE a.consumer = c.consumer AND a.event_id = sync_events.id "
    "AND a.state <> 'retry')))"
)


def _event_params(env: Env) -> tuple[Any, ...]:
    days = max(1, int(env.settings.sync_event_days))
    cutoff = stamp(env.now - timedelta(days=days))
    return cutoff, stamp(env.now - timedelta(days=days * 3))


def _count_events(env: Env) -> tuple[int, int]:
    row = env.state.rows(
        "SELECT COUNT(*) AS n, COALESCE(SUM(pg_column_size(sync_events.*)),0) AS b "
        f"FROM sync_events WHERE {_KEPT_EVENTS}",
        _event_params(env),
    )[0]
    return int(row["n"]), int(row["b"])


def _clear_events(env: Env, limit: int) -> tuple[int, int]:
    rows = env.state.execute_returning(
        "WITH gone AS (DELETE FROM sync_events WHERE id = ANY(ARRAY(SELECT id FROM sync_events "
        f"WHERE {_KEPT_EVENTS} ORDER BY finished_at LIMIT ?)) "
        "RETURNING left(finished_at, 10) AS day, COALESCE(source_id,'') AS source_id, status), "
        "kept AS (INSERT INTO sync_event_days(day, source_id, status, runs) "
        "SELECT day, source_id, status, COUNT(*) FROM gone GROUP BY day, source_id, status "
        "ON CONFLICT(day, source_id, status) DO UPDATE SET "
        "runs = sync_event_days.runs + excluded.runs RETURNING 1) "
        "SELECT (SELECT COUNT(*) FROM gone) AS n, (SELECT COUNT(*) FROM kept) AS days",
        (*_event_params(env), limit),
    )
    return int(rows[0]["n"]), 0


def folder_size(path: Path) -> int:
    if not path.is_dir():
        try:
            return os.lstat(path).st_size
        except OSError:
            return 0
    total = 0
    for folder, _dirs, files in os.walk(path):
        for name in files:
            try:
                total += os.lstat(os.path.join(folder, name)).st_size
            except OSError:
                continue
    return total


def _partials(env: Env) -> Iterator[Path]:
    state = Path(env.config.pheasant.state_path)
    exports = Path(env.config.pheasant.exports_path)
    before = (env.now - timedelta(days=PARTIAL_DAYS)).timestamp()
    for base in (state / "media", state / "graphs", state / "cache", exports):
        if not base.is_dir():
            continue
        for folder, dirs, files in os.walk(base):
            dirs[:] = [name for name in dirs if name != items.HOLD_DIR]
            for name in files:
                if not name.endswith((".partial", ".tmp")):
                    continue
                path = Path(folder) / name
                try:
                    if path.stat().st_mtime < before:
                        yield path
                except OSError:
                    continue


def history_copies(env: Env) -> list[Path]:
    from pheasant.persistence.graph_store import SNAPSHOT_PATTERN, GraphStore
    from pheasant.persistence.paths import StatePaths

    root = StatePaths.from_config(env.config).graphs
    if not root.is_dir():
        return []
    store = GraphStore(root)
    extra: list[Path] = []
    for folder in sorted(p for p in root.iterdir() if p.is_dir()):
        copies = store.list_snapshots(folder.name)
        kept = keep_copies(
            [(p, SNAPSHOT_PATTERN.match(p.name).group("ts")) for p in copies],
            daily=int(env.settings.history_daily),
            weekly=int(env.settings.history_weekly),
        )
        extra += [path for path in copies if path not in kept]
    return extra


def keep_copies(copies: list[tuple[Path, str]], *, daily: int, weekly: int) -> set[Path]:
    if not copies:
        return set()
    ordered = sorted(copies, key=lambda pair: pair[1], reverse=True)
    kept = {ordered[0][0]}
    days: dict[str, Path] = {}
    for path, moment in ordered[1:]:
        days.setdefault(moment[:10], path)
    by_day = list(days.items())
    kept.update(path for _day, path in by_day[:daily])
    weeks: dict[tuple[int, int], Path] = {}
    for day, path in by_day[daily:]:
        weeks.setdefault(datetime.fromisoformat(day).isocalendar()[:2], path)
    kept.update(list(weeks.values())[:weekly])
    return kept


def _files(paths: Callable[[Env], Any]) -> tuple[Any, Any, Any]:
    def count(env: Env) -> tuple[int, int]:
        found = list(paths(env))
        return len(found), sum(folder_size(p) for p in found)

    def step(env: Env, limit: int) -> tuple[int, int]:
        done = size = 0
        for path in list(paths(env))[: max(1, min(limit, 50))]:
            amount = folder_size(path)
            try:
                path.unlink()
            except OSError:
                logger.warning("Upkeep could not remove %s", path.name, exc_info=True)
                continue
            done, size = done + 1, size + amount
        return done, size

    return count, step, lambda env: [p.name for p in paths(env)]


def tidies(extra: list[Tidy]) -> list[Tidy]:
    history = _files(history_copies)
    partial = _files(_partials)
    return [
        Tidy(
            "history",
            "Older copies of the links history",
            "past the newest, daily and weekly copies that are kept",
            *history,
        ),
        Tidy(
            "partial_files",
            "Unfinished temporary files",
            "left by work that stopped more than a day ago",
            *partial,
        ),
        Tidy(
            "sync_events",
            "Sync events",
            "older than the days kept in detail; counted per day first",
            _count_events,
            _clear_events,
        ),
        aged(
            registry.AgedRows(
                "link_repairs",
                "Finished link repairs",
                "done more than 7 days ago",
                "reconcile_outbox",
                "done_at IS NOT NULL AND done_at < ?",
                lambda env: (ago(env, days=env.settings.link_repair_days),),
            )
        ),
        aged(
            registry.AgedRows(
                "change_events",
                "Announced changes",
                "older than the sync history's days",
                "change_events",
                "recorded_at < ?",
                lambda env: (ago(env, days=max(1, int(env.settings.sync_event_days))),),
            )
        ),
        aged(
            registry.AgedRows(
                "change_acks",
                "What readers did with changes that are gone",
                "older than three times the sync history's days",
                "change_acks",
                "acked_at < ?",
                lambda env: (ago(env, days=3 * max(1, int(env.settings.sync_event_days)) + 1),),
            )
        ),
        aged(
            registry.AgedRows(
                "run_jobs",
                "Finished agent jobs",
                "finished more than 30 days ago",
                "run_jobs",
                "state NOT IN ('waiting','running') AND created_at < ?",
                lambda env: (ago(env, days=30),),
            )
        ),
        aged(
            registry.AgedRows(
                "agent_jobs",
                "Closed job spaces",
                "closed more than 30 days ago; findings left in them stay",
                "agent_jobs",
                "closed_at IS NOT NULL AND closed_at < ?",
                lambda env: (ago(env, days=30),),
            )
        ),
        aged(
            registry.AgedRows(
                "reliance",
                "Which pages an agent's brief cited",
                "a brief not asked for again in 28 days; what saved work cites stays",
                "reliance",
                "kind='brief' AND updated_at < ?",
                lambda env: (ago(env, days=28),),
            )
        ),
        aged(
            registry.AgedRows(
                "prepared_items",
                "Work prepared for people",
                "28 days after it was used, dismissed or lapsed",
                "prepared_items",
                "state<>'open' AND finished_at < ?",
                lambda env: (ago(env, days=28),),
            )
        ),
        aged(
            registry.AgedRows(
                "prepared_outcomes",
                "What became of prepared work",
                "180 days",
                "prepared_outcomes",
                "at < ?",
                lambda env: (ago(env, days=180),),
            )
        ),
        aged(
            registry.AgedRows(
                "speech_clips",
                "Speech already made",
                "7 days (assistant.speech.keep_days)",
                "speech_clips",
                "created_at < ?",
                lambda env: (ago(env, days=env.config.assistant.speech.keep_days),),
            )
        ),
        aged(
            registry.AgedRows(
                "agent_runs",
                "Finished requests to an agent",
                "older than agents.session_words_days (90)",
                "agent_runs",
                "updated_at < ?",
                lambda env: (ago(env, days=words_days(env)),),
            )
        ),
        aged(
            registry.AgedRows(
                "agent_words",
                "Words of agent sessions",
                "older than agents.session_words_days (90); what was done stays",
                "agent_words",
                "created_at < ?",
                lambda env: (ago(env, days=words_days(env)),),
            )
        ),
        aged(
            registry.AgedRows(
                "schedule_runs",
                "Results of scheduled tasks",
                "90 days after the run",
                "schedule_runs",
                "state NOT IN ('waiting','running') AND finished_at < ?",
                lambda env: (ago(env, days=90),),
            )
        ),
        aged(
            registry.AgedRows(
                "run_keys",
                "Which changes agents have answered",
                "answered more than 30 days ago; older changes only reach the digest",
                "run_keys",
                "created_at < ?",
                lambda env: (ago(env, days=30),),
            )
        ),
        aged(
            registry.AgedRows(
                "run_digest",
                "Digest lines",
                "older than 30 days",
                "run_digest",
                "updated_at < ?",
                lambda env: (ago(env, days=30),),
            )
        ),
        aged(
            registry.AgedRows(
                "run_sends",
                "Approved sends",
                "sent or refused more than 90 days ago; the audit log keeps them",
                "run_sends",
                "state <> 'sending' AND updated_at < ?",
                lambda env: (ago(env, days=90),),
            )
        ),
        aged(
            registry.AgedRows(
                "spend_reservations",
                "Settled model calls",
                "settled more than 90 days ago; the usage totals stay",
                "spend_reservations",
                "state <> 'held' AND created_at < ?",
                lambda env: (ago(env, days=90),),
            )
        ),
        aged(
            registry.AgedRows(
                "spend_buckets",
                "Ended spending limits",
                "for days, weeks, months and jobs that ended more than 90 days ago",
                "spend_buckets",
                "updated_at < ?",
                lambda env: (ago(env, days=90),),
            )
        ),
        aged(
            registry.AgedRows(
                "upkeep_history",
                "Upkeep's own finished entries",
                "restored or removed more than 90 days ago; the receipt stays in the audit log",
                "upkeep_items",
                "state IN ('restored','removed') AND finished_at < ?",
                lambda env: (stamp(env.now - timedelta(days=90)),),
            )
        ),
        aged(
            registry.AgedRows(
                "upkeep_requests",
                "Upkeep's own finished requests",
                "finished more than 7 days ago",
                "upkeep_requests",
                "state IN ('done','refused') AND finished_at < ?",
                lambda env: (stamp(env.now - timedelta(days=7)),),
            )
        ),
        *extra,
    ]


def _knowledge_base(env: Env, name: str) -> str:
    return owner_of(name, env.config.knowledge_base_id)


def _source_texts(env: Env) -> list[str]:
    texts = [
        str(row["config_json"] or "") for row in env.state.rows("SELECT config_json FROM sources")
    ]
    texts += [
        json.dumps(source.model_dump(mode="json"), default=str) for source in env.config.sources
    ]
    return [text.replace("\\\\", "/").replace("\\", "/") for text in texts]


def _source_folders(env: Env) -> list[str]:
    rows = env.state.rows("SELECT path FROM sources")
    paths = [str(row["path"] or "") for row in rows] + [str(s.path) for s in env.config.sources]
    return [path.replace("\\", "/").rstrip("/") for path in paths if path]


def _covered(folder: Path, bases: list[str]) -> bool:
    place = str(folder).replace("\\", "/")
    return any(
        place == base or place.startswith(f"{base}/") or base.startswith(f"{place}/")
        for base in bases
    )


def _mentions(texts: list[str], path: str) -> bool:
    needle = path.replace("\\", "/")
    return any(f'{needle}"' in text or f"{needle}/" in text for text in texts)


def _clone_roots(env: Env) -> list[Path]:
    return [
        Path(env.config.pheasant.state_path) / "sources",
        Path(env.config.pheasant.workspace_root) / "sources",
    ]


def unused_clones(env: Env, root: Path, asked: dict[str, str]) -> Found:
    texts = _source_texts(env)
    if not texts:
        return {}
    names = {
        str(row["id"])
        for row in env.state.rows("SELECT id FROM sources UNION SELECT name AS id FROM sources")
    } | {source.name for source in env.config.sources}
    if asked:
        folders = [Path(path) for path in asked]
    else:
        folders = [p for p in root.iterdir() if p.is_dir() and (p / ".git").exists()]
    bases = _source_folders(env)
    found: Found = {}
    for folder in folders:
        if folder.name.startswith(".") or folder.is_symlink() or folder.name in names:
            continue
        if _mentions(texts, str(folder)) or _covered(folder, bases):
            continue
        size = 0 if asked else folder_size(folder)
        found[str(folder)] = (size, f"Copy of {folder.name}", _knowledge_base(env, folder.name))
    return found


def _media_in_use(env: Env) -> set[str] | None:
    used = {
        str(row["sha256"])
        for row in env.state.rows(
            "SELECT sha256 FROM artifacts WHERE sha256 IS NOT NULL "
            "UNION SELECT sha256 FROM document_versions WHERE sha256 IS NOT NULL"
        )
    }
    if not used:
        return None
    for name, declared in registry.extension_upkeep().items():
        if declared.media_in_use is None:
            continue
        try:
            used |= declared.media_in_use(env.state)
        except Exception as exc:  # noqa: BLE001 - an unknown reference keeps every file
            env.skipped["media"] = f"{name} could not say which files it uses: {exc}"
            logger.warning("Upkeep: %s could not name its files", name, exc_info=True)
            return None
    return used


def unused_media(env: Env, root: Path, asked: dict[str, str]) -> Found:
    used = _media_in_use(env)
    if used is None:
        return {}
    if asked:
        files = [Path(path) for path in asked]
    else:
        files = [
            path
            for folder in root.iterdir()
            if folder.is_dir() and len(folder.name) == 2
            for path in folder.iterdir()
            if path.is_file() and not path.name.startswith(".")
        ]
    found: Found = {}
    for path in files:
        digest = path.name.partition(".")[0]
        if not SHA.fullmatch(digest) or digest in used:
            continue
        kind = "Page" if path.suffix == ".html" else "Table" if path.suffix == ".csv" else "Image"
        size = 0 if asked else path.stat().st_size
        found[str(path)] = (size, f"{kind} {digest[:10]}{path.suffix}", None)
    return found


def _record_roots(env: Env) -> list[Path]:
    from pheasant.artifacts.store import memory_source, record_owners

    found = [memory_source(env.config, env.state)] + [
        memory_source(env.config, env.state, owner)
        for owner in record_owners(env.config, env.state)
        if owner != env.config.knowledge_base_id
    ]
    return [Path(source.path) for source in found if source is not None]


def archived_notes(env: Env, root: Path, asked: dict[str, str]) -> Found:
    if asked:
        return {path: (0, label, env.config.knowledge_base_id) for path, label in asked.items()}
    return {
        str(path): (
            path.stat().st_size,
            f"Archived note {path.name.removesuffix('.md.archived')}",
            env.config.knowledge_base_id,
        )
        for path in root.rglob("*.md.archived")
        if items.HOLD_DIR not in path.parts and path.is_file()
    }


PACK_TABLES = ("pack_versions", "opened_packs", "pack_series", "pack_releases", "pack_held")


def unused_packs(env: Env, root: Path, asked: dict[str, str]) -> Found:
    from pheasant.packs import EXTENSION

    if asked:
        entries = [Path(path) for path in asked]
    else:
        entries = [p for p in root.iterdir() if p.is_file() and p.name.endswith(EXTENSION)]
        opened = root / "open"
        if opened.is_dir():
            entries += [p for p in opened.iterdir() if p.is_dir() and SHA.fullmatch(p.name)]
    texts = [
        str(row["body"])
        for table in PACK_TABLES
        for row in env.state.rows(f"SELECT t::text AS body FROM {table} t")
    ] + _source_texts(env)
    found: Found = {}
    for path in entries:
        name = path.name.removesuffix(EXTENSION)
        if any(name in text for text in texts):
            continue
        found[str(path)] = (0 if asked else folder_size(path), f"Pack file {name[:16]}", None)
    return found


HOLDS: tuple[Hold, ...] = (
    Hold(
        "clones",
        "Copies of removed repositories",
        "its source was removed, and nothing else reads this folder",
        _clone_roots,
        unused_clones,
    ),
    Hold(
        "media",
        "Images and pages no document uses",
        "no document, past version or extension refers to it",
        lambda env: [Path(env.config.pheasant.state_path) / "media"],
        unused_media,
    ),
    Hold(
        "archived_notes",
        "Notes that consolidation archived",
        "a newer note replaced it, or its time was over",
        _record_roots,
        archived_notes,
    ),
    Hold(
        "packs",
        "Pack files nothing refers to",
        "no pack, publication or knowledge base names it",
        lambda env: [Path(env.config.pheasant.exports_path) / "packs"],
        unused_packs,
    ),
)


def roots_of(env: Env, rule: Hold) -> list[Path]:
    return [root for root in rule.roots(env) if root.is_dir()]


def look(env: Env, rule: Hold) -> None:
    for root in roots_of(env, rule):
        items.see(env.state, rule.id, root, rule.unused(env, root, {}), rule.reason, env.now)


def still_unused(env: Env, rule: Hold, item: dict[str, Any]) -> bool:
    asked = {str(item["path"]): str(item["label"])}
    return str(item["path"]) in rule.unused(env, Path(item["root"]), asked)


def ripe(env: Env, rule: Hold, limit: int = 500) -> list[dict[str, Any]]:
    before = env.now - timedelta(hours=float(env.settings.unused_hours))
    return items.ripe(env.state, rule.id, before, limit)


class Batches:
    def __init__(self, target_ms: float) -> None:
        self.target = target_ms / 1000.0
        self.size = 200
        self.longest = 0.0

    def run(self, work: Callable[[int], tuple[int, int]]) -> tuple[int, int, float]:
        asked = self.size
        started = time.monotonic()
        done, size = work(asked)
        spent = time.monotonic() - started
        self.longest = max(self.longest, spent)
        if spent > self.target * 0.6:
            self.size = max(10, asked // 2)
        elif spent < self.target * 0.2 and done >= asked:
            self.size = min(MAX_BATCH, asked * 2)
        return done, size, spent
