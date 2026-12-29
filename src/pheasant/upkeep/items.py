from __future__ import annotations

import logging
import os
import shutil
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from pheasant.persistence import audit_rows
from pheasant.persistence.upkeep_tables import stamp

logger = logging.getLogger(__name__)

HOLD_DIR = ".pheasant-held"
UNUSED = "unused"
MOVING = "moving"
HELD = "held"
RESTORING = "restoring"
RESTORED = "restored"
REMOVING = "removing"
REMOVED = "removed"
OPEN = (UNUSED, MOVING, HELD, RESTORING, REMOVING)
ACTOR = "upkeep"
DELETED = "deleted_by_a_person"


class NewerCopyInPlaceError(ValueError):
    pass


class AlreadyRemovedError(ValueError):
    pass


def receipt(
    state: Any,
    action: str,
    *,
    rule: str,
    count: int,
    size: int,
    reason: str,
    actor: str = ACTOR,
    entity: str | None = None,
    kb_id: str | None = None,
    label: str | None = None,
) -> None:
    details = {"rule": rule, "count": count, "bytes": size, "reason": reason}
    if label:
        details["label"] = label
    audit_rows.append(
        state,
        action=f"upkeep.{action}",
        entity_type="upkeep",
        entity_id=entity or rule,
        knowledge_base=kb_id,
        details=details,
        actor=actor,
        method="local",
        via="internal",
    )


def get(state: Any, item_id: str) -> dict[str, Any] | None:
    rows = state.rows("SELECT * FROM upkeep_items WHERE id=?", (item_id,))
    return dict(rows[0]) if rows else None


def listed(state: Any, states: tuple[str, ...], *, limit: int = 1000) -> list[dict[str, Any]]:
    marks = ",".join("?" for _ in states)
    return [
        dict(row)
        for row in state.rows(
            f"SELECT * FROM upkeep_items WHERE state IN ({marks}) "
            "ORDER BY remove_after NULLS LAST, id LIMIT ?",
            (*states, limit),
        )
    ]


def _set(state: Any, item_id: str, before: str, after: str, **values: Any) -> bool:
    names = ["state", *values]
    done = state.execute_returning(
        f"UPDATE upkeep_items SET {', '.join(f'{name}=?' for name in names)} "
        "WHERE id=? AND state=? RETURNING id",
        (after, *values.values(), item_id, before),
    )
    return bool(done)


def see(
    state: Any,
    rule: str,
    root: Path,
    found: dict[str, tuple[int, str, str | None]],
    reason: str,
    now: datetime,
) -> None:
    held = {
        str(row["path"]): dict(row)
        for row in state.rows(
            "SELECT id, path FROM upkeep_items WHERE rule=? AND root=? AND state=?",
            (rule, str(root), UNUSED),
        )
    }
    chosen = {
        str(row["path"])
        for row in state.rows(
            "SELECT path FROM upkeep_items WHERE rule=? AND state=? AND actor <> ?",
            (rule, RESTORED, ACTOR),
        )
    }
    found = {path: value for path, value in found.items() if path not in chosen}
    moment = stamp(now)
    fresh = [
        (uuid.uuid4().hex, rule, kb, label, path, str(root), size, reason, UNUSED, moment, moment)
        for path, (size, label, kb) in found.items()
        if path not in held
    ]
    gone = [row["id"] for path, row in held.items() if path not in found]
    kept = [row["id"] for path, row in held.items() if path in found]
    for start in range(0, len(fresh), 500):
        state.conn.executemany(
            "INSERT INTO upkeep_items(id, rule, kb_id, label, path, root, bytes, reason, state, "
            "first_seen_at, checked_at) VALUES(?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT DO NOTHING",
            fresh[start : start + 500],
        )
        state.conn.commit()
    if gone:
        state.execute("DELETE FROM upkeep_items WHERE id = ANY(?) AND state='unused'", (gone,))
    if kept:
        state.execute("UPDATE upkeep_items SET checked_at=? WHERE id = ANY(?)", (moment, kept))


def ripe(state: Any, rule: str, before: datetime, limit: int) -> list[dict[str, Any]]:
    return [
        dict(row)
        for row in state.rows(
            "SELECT * FROM upkeep_items WHERE rule=? AND state=? AND first_seen_at <= ? "
            "ORDER BY first_seen_at, id LIMIT ?",
            (rule, UNUSED, stamp(before), limit),
        )
    ]


def inside(root: Path, path: Path) -> bool:
    if path.is_symlink():
        return False
    real_root, real = Path(os.path.realpath(root)), Path(os.path.realpath(path))
    return real != real_root and real_root in real.parents


def _written_after(path: Path, moment: datetime) -> bool:
    limit = moment.timestamp()
    if path.stat().st_mtime > limit:
        return True
    if not path.is_dir():
        return False
    return any(
        os.lstat(os.path.join(folder, name)).st_mtime > limit
        for folder, _dirs, files in os.walk(path)
        for name in files
    )


def hold(state: Any, item: dict[str, Any], days: int, now: datetime) -> bool:
    root, path = Path(item["root"]), Path(item["path"])
    if not path.exists() or not inside(root, path):
        state.execute("DELETE FROM upkeep_items WHERE id=? AND state='unused'", (item["id"],))
        return False
    if _written_after(path, datetime.fromisoformat(item["first_seen_at"])):
        state.execute("DELETE FROM upkeep_items WHERE id=? AND state='unused'", (item["id"],))
        return False
    target = root / HOLD_DIR / item["id"] / path.name
    after = stamp(now + timedelta(days=days))
    if not _set(state, item["id"], UNUSED, MOVING, held_path=str(target), remove_after=after):
        return False
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        os.replace(path, target)
    except OSError:
        logger.warning("Upkeep could not set %s aside", item["label"], exc_info=True)
        _set(state, item["id"], MOVING, UNUSED, held_path=None, remove_after=None)
        return False
    _set(state, item["id"], MOVING, HELD, held_at=stamp(now))
    receipt(
        state,
        "held",
        rule=item["rule"],
        count=1,
        size=int(item["bytes"]),
        reason=item["reason"],
        entity=item["id"],
        kb_id=item["kb_id"],
        label=item["label"],
    )
    return True


def restore(state: Any, item_id: str, actor: str, *, now: datetime | None = None) -> dict[str, Any]:
    item = get(state, item_id)
    if item is None:
        raise KeyError(item_id)
    if item["state"] == RESTORED:
        return item
    if item["state"] in (REMOVED, REMOVING):
        raise AlreadyRemovedError(item["label"])
    if item["state"] not in (HELD, RESTORING):
        raise KeyError(item_id)
    path, held = Path(item["path"]), Path(item["held_path"])
    if path.exists() and held.exists() and not _same(path, held):
        raise NewerCopyInPlaceError(item["label"])
    if item["state"] == HELD and not _set(state, item_id, HELD, RESTORING, actor=actor):
        return restore(state, item_id, actor, now=now)
    _put_back(path, held)
    if _set(state, item_id, RESTORING, RESTORED, finished_at=stamp(now)):
        receipt(
            state,
            "restored",
            rule=item["rule"],
            count=1,
            size=int(item["bytes"]),
            reason="put back where it was",
            actor=actor,
            entity=item_id,
            kb_id=item["kb_id"],
            label=item["label"],
        )
    return get(state, item_id) or item


def _same(path: Path, held: Path) -> bool:
    if path.is_dir() or held.is_dir():
        return False
    return path.stat().st_size == held.stat().st_size and path.read_bytes() == held.read_bytes()


def _put_back(path: Path, held: Path) -> None:
    if held.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        os.replace(held, path)
    _drop_folder(held.parent)


def _drop_folder(folder: Path) -> None:
    try:
        folder.rmdir()
        folder.parent.rmdir()
    except OSError:
        pass


def remove(state: Any, item: dict[str, Any], *, now: datetime | None = None) -> bool:
    if item["state"] == HELD and not _set(state, item["id"], HELD, REMOVING):
        return False
    held = Path(item["held_path"])
    if held.is_dir() and not held.is_symlink():
        shutil.rmtree(held, ignore_errors=True)
    else:
        held.unlink(missing_ok=True)
    if held.exists():
        logger.warning("Upkeep could not finish removing %s; it tries again", item["label"])
        return False
    _drop_folder(held.parent)
    if not _set(state, item["id"], REMOVING, REMOVED, finished_at=stamp(now)):
        return False
    receipt(
        state,
        "removed",
        rule=item["rule"],
        count=1,
        size=int(item["bytes"]),
        reason=item["reason"],
        entity=item["id"],
        kb_id=item["kb_id"],
        label=item["label"],
    )
    return True


def recover(state: Any) -> int:
    fixed = 0
    for item in listed(state, (MOVING, RESTORING, REMOVING)):
        held = Path(item["held_path"]) if item["held_path"] else None
        if item["state"] == MOVING:
            if held is not None and held.exists():
                _set(state, item["id"], MOVING, HELD, held_at=stamp())
            else:
                _set(state, item["id"], MOVING, UNUSED, held_path=None, remove_after=None)
        elif item["state"] == RESTORING:
            restore(state, item["id"], str(item["actor"] or ACTOR))
        else:
            remove(state, item)
        fixed += 1
    return fixed


def set_aside(
    state: Any, *, root: Path, path: Path, label: str, kb_id: str | None, until: str, actor: str
) -> str | None:
    root, path = Path(root), Path(path)
    if not path.exists() or not inside(root, path):
        return None
    item_id, moment = uuid.uuid4().hex, stamp()
    target = root / HOLD_DIR / item_id / path.name
    files = [one for one in path.rglob("*") if one.is_file()] if path.is_dir() else [path]
    size = sum(one.stat().st_size for one in files)
    state.execute(
        "INSERT INTO upkeep_items(id, rule, kb_id, label, path, held_path, root, bytes, reason, "
        "state, first_seen_at, checked_at, remove_after, actor) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            *(item_id, DELETED, kb_id, label, str(path), str(target), str(root), size),
            *("a person deleted it", MOVING, moment, moment, until, actor),
        ),
    )
    target.parent.mkdir(parents=True, exist_ok=True)
    os.replace(path, target)
    _set(state, item_id, MOVING, HELD, held_at=moment)
    return item_id
