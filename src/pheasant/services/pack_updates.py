from __future__ import annotations

import json
import logging
import shutil
import threading
import time
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from pheasant.packs import EXTENSION, container, fetch, keys, records, versions
from pheasant.packs.connector import load, opened_folder, stored_file
from pheasant.packs.faults import KeyWithdrawn, PackFault, Unreachable, Unverified
from pheasant.security.authorization import require_permission
from pheasant.services import ServiceContext, audit, kb_scope, pack_follow, pack_open
from pheasant.services.errors import InvalidRequest, PackSignerUnknown
from pheasant.services.pack_errors import (
    NotSubscribed,
    SubscriptionEnded,
    UnknownPack,
)
from pheasant.services.packs import now, root

logger = logging.getLogger(__name__)

KIND = "pack_update"
KEPT = 3
MAX_CHAIN = 8
CHECK_SECONDS = {"region": 300, "https": 3600}
WAIT_SECONDS = 6 * 3600
RETRY_SECONDS = 15 * 60
MAX_QUESTIONS = 50
download: Callable[..., None] = fetch.download


def feed_for(context: ServiceContext, series: str, url: str | None) -> dict[str, Any]:
    if url:
        try:
            return {"kind": "https", "url": fetch.check_address(url)}
        except ValueError as exc:
            raise InvalidRequest(str(exc)) from None
    if context.state.rows("SELECT 1 FROM pack_series WHERE series=?", (series,)):
        return {"kind": "region"}
    return {"kind": "file"}


def _record(context: ServiceContext, detail: dict[str, Any]) -> tuple[dict[str, Any], keys.Signer]:
    feed = detail.get("feed") or {}
    if feed.get("kind") == "region":
        from pheasant.services import pack_publish

        try:
            raw = pack_publish.latest_record(context, str(detail["series"]))
        except UnknownPack:
            raise Unreachable("it is no longer published in this region") from None
    else:
        target = root(context) / pack_open.INBOX / f"{uuid.uuid4().hex}.latest"
        target.parent.mkdir(parents=True, exist_ok=True)
        try:
            download(str(feed["url"]), target, records.MAX_RECORD_BYTES)
            raw = target.read_bytes()
        finally:
            target.unlink(missing_ok=True)
    return records.read_latest(raw)


def _accept_signer(
    context: ServiceContext, row: dict[str, Any], detail: dict[str, Any], body: dict, signer: Any
) -> None:
    known = str(detail.get("signer") or "")
    withdrawn = [str(k) for k in body.get("withdrawn_keys") or []]
    if known != signer.fingerprint and signer.fingerprint not in withdrawn:
        if pack_open._trusted(context, str(row["workspace_id"]), signer) is not None:
            return
    if records.successor(
        known,
        signer.fingerprint,
        body.get("handovers") or [],
        withdrawn,
        detail.get("recovery_key"),
    ):
        return
    if known in withdrawn:
        raise KeyWithdrawn(records.WITHDRAWN)
    raise PackSignerUnknown(signer.publisher, signer.fingerprint)


def check(context: ServiceContext, kb_id: str) -> dict[str, Any]:
    require_permission("sources.manage")
    return _check(context, kb_id)


def _check(context: ServiceContext, kb_id: str) -> dict[str, Any]:
    row, detail = pack_follow.held(context, kb_id)
    if (detail.get("feed") or {}).get("kind") not in CHECK_SECONDS:
        return detail
    signer = None
    try:
        body, signer = _record(context, detail)
        if body.get("series") != detail.get("series"):
            raise Unverified(records.LATEST, "it is about another pack")
        _accept_signer(context, row, detail, body, signer)
    except (PackFault, PackSignerUnknown) as fault:
        gone = getattr(fault, "code", "") == "PACK_KEY_WITHDRAWN"
        return pack_follow.save(
            context,
            kb_id,
            tried_at=now(),
            problem={"code": getattr(fault, "code", None), "reason": str(fault)[:300]},
            withdrawn_key=True if gone else detail.get("withdrawn_key"),
            offered_signer=vars(signer)
            if signer is not None and signer.fingerprint != detail.get("signer")
            else None,
        )
    seen = max(
        int(detail.get("version") or 0), int((detail.get("latest") or {}).get("version") or 0)
    )
    late = records.expired(body)
    changes: dict[str, Any] = {
        "tried_at": now(),
        "latest_expired": True if late else None,
        "problem": None,
        "withdrawn_key": None,
        "offered_signer": None,
        "signer": signer.fingerprint,
    }
    if not late:
        changes["checked_at"] = now()
    if int(body["version"]) >= seen:
        changes["latest"] = {
            key: body.get(key) for key in ("version", "digest", "full", "deltas", "issued")
        }
        changes["terms"] = {
            **(detail.get("terms") or {}),
            "ends_at": body.get("ends_at"),
            "at_end": body.get("at_end"),
        }
    detail = pack_follow.save(context, kb_id, **changes)
    from pheasant.services import pack_redact

    pack_redact.receive(context, kb_id, body.get("redactions") or [])
    return pack_follow.held(context, kb_id)[1]


def update(
    context: ServiceContext,
    jobs: Any,
    kb_id: str,
    *,
    pack: str | None = None,
    accept_worse: bool = False,
) -> dict[str, Any]:
    require_permission("sources.manage")
    row, detail = pack_follow.held(context, kb_id)
    if pack_follow.over(detail):
        raise SubscriptionEnded(kb_id, str(detail["terms"]["ends_at"]))
    if pack:
        head = pack_open._find(context, pack)
        detail = _from_file(context, kb_id, row, detail, head)
    else:
        detail = _check(context, kb_id)
        problem = detail.get("problem") or {}
        if problem and int((detail.get("latest") or {}).get("version") or 0) <= int(
            detail.get("version") or 0
        ):
            raise NotSubscribed(kb_id, str(problem.get("reason")))
    latest = detail.get("latest") or {}
    if latest.get("digest") in (None, row["digest"]) or int(latest.get("version") or 0) <= int(
        detail.get("version") or 0
    ):
        return {"knowledge_base": kb_id, "status": "current", "version": detail.get("version")}
    return _start(context, jobs, kb_id, accept_worse)


def _from_file(
    context: ServiceContext, kb_id: str, row: dict, detail: dict, head: pack_open.Head
) -> dict[str, Any]:
    series = head.manifest.get("series") or {}
    if not series or series.get("id") != detail.get("series"):
        raise InvalidRequest("that pack is not a version of the one this knowledge base follows")
    if head.signer.fingerprint != detail.get("signer"):
        if pack_open._trusted(context, str(row["workspace_id"]), head.signer) is None:
            raise PackSignerUnknown(head.signer.publisher, head.signer.fingerprint)
    entry = {"file": head.digest, "bytes": head.path.stat().st_size}
    version = int(series.get("version") or 0)
    if version <= int(detail.get("version") or 0):
        raise InvalidRequest(
            f"that is version {version} and this knowledge base has {detail.get('version')}; "
            "to go back, use rollback"
        )
    change = head.manifest.get("update")
    if change:
        if change.get("base") != row["digest"]:
            raise InvalidRequest(
                "that update starts from another version than the one here; send the updates in "
                "order, or the whole pack"
            )
        digest = str(change["digest"])
        latest = {
            "version": version,
            "digest": digest,
            "full": None,
            "deltas": [{**entry, "base": change["base"], "digest": digest, "version": version}],
        }
    else:
        latest = {"version": version, "digest": head.digest, "full": entry, "deltas": []}
    return pack_follow.save(context, kb_id, latest=latest, signer=head.signer.fingerprint)


def _start(
    context: ServiceContext, jobs: Any, kb_id: str, accept_worse: bool = False
) -> dict[str, Any]:
    return _run(
        context,
        jobs,
        kb_id,
        f"Updating {kb_id}",
        lambda work, tell: bring(context, kb_id, work, tell, accept_worse),
    )


def plan(current: str, latest: dict[str, Any]) -> list[dict[str, Any]]:
    by_base = {str(entry["base"]): entry for entry in latest.get("deltas") or []}
    chain: list[dict[str, Any]] = []
    at = current
    while at != latest["digest"] and at in by_base and len(chain) < MAX_CHAIN:
        chain.append(by_base[at])
        at = str(by_base[at]["digest"])
    full = latest.get("full")
    reached = at == latest["digest"]
    if reached and (not full or sum(int(e["bytes"]) for e in chain) < int(full["bytes"])):
        return chain
    if full:
        return [{**full, "digest": latest["digest"], "version": latest["version"]}]
    raise Unreachable("the updates in between are no longer available, so send the whole pack")


def _obtain(
    context: ServiceContext, detail: dict[str, Any], entry: dict[str, Any], tell: Callable
) -> Path:
    digest = str(entry["file"])
    if len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest):
        raise Unverified(records.LATEST, "it names a file that is not a digest")
    held = root(context) / pack_open.INBOX / f"{digest}{EXTENSION}"
    own = root(context) / f"{digest}{EXTENSION}"
    if held.is_file():
        return held
    if (detail.get("feed") or {}).get("kind") == "region" and own.is_file():
        return own
    url = (detail.get("feed") or {}).get("url")
    if not url:
        raise Unreachable("that version's file is not here; send it with inspect, then update")
    pack_open._require_free(int(entry["bytes"]), held.parent)
    partial = held.with_suffix(".partial")
    download(fetch.relative(url, held.name), partial, int(entry["bytes"]), tell)
    partial.replace(held)
    return held


def _staged(
    context: ServiceContext,
    workspace: str,
    base: str,
    entry: dict[str, Any],
    path: Path,
    work: Path,
) -> Path:
    file = stored_file(workspace, str(entry["digest"]))
    final = opened_folder(context.config, file)
    if final.is_dir():
        return final
    head = pack_open._head(context, path)
    if head.digest != entry["file"]:
        raise Unverified(container.MANIFEST, "it is not the file the publisher's record names")
    change = head.manifest.get("update")
    if not change:
        pack_open._require_free(2 * container.total_bytes(head.manifest), root(context))
        return pack_open._stage(context, head, workspace)[0]
    delta, made = work / f"delta-{entry['version']}", work / f"made-{entry['version']}"
    delta.mkdir()
    made.mkdir()
    with pack_open._stream(context, path) as stream:
        container.unpack(stream, delta)
    before = opened_folder(context.config, base)
    held = container.parse_manifest((before / container.MANIFEST).read_bytes())
    manifest = versions.apply_delta(before, held, delta, made)
    raw = (made / container.MANIFEST).read_bytes()
    if container.digest_of(raw) != entry["digest"]:
        raise Unverified("the update", "it leads to another version than its record names")
    if keys.verify(raw, (made / container.SIGNATURE).read_bytes()) != head.signer:
        raise Unverified("the update", "the version it leads to is signed by someone else")
    return _settle(context, final, made, manifest, before)


def _settle(
    context: ServiceContext, final: Path, made: Path, manifest: dict[str, Any], before: Path
) -> Path:
    versions.check_content(made, manifest)
    final.parent.mkdir(parents=True, exist_ok=True)
    made.rename(final)
    return final


def bring(
    context: ServiceContext, kb_id: str, work: Path, tell: Callable, accept_worse: bool
) -> dict[str, Any]:
    row, detail = pack_follow.held(context, kb_id)
    latest = detail["latest"]
    workspace = str(row["workspace_id"])
    steps = plan(str(row["digest"]), latest)
    total = sum(int(step["bytes"]) for step in steps)
    done = 0
    at = str(row["file"])
    for step in steps:

        def moved(size: int, so_far: int = done, version: Any = step.get("version")) -> None:
            tell("downloading", so_far + size, total, f"version {version}")

        path = _obtain(context, detail, step, moved)
        done += int(step["bytes"])
        tell("checking", done, total, f"version {step.get('version')}")
        _staged(context, workspace, at, step, path, work)
        at = stored_file(workspace, str(step["digest"]))
    _own_vectors(context, detail, latest, at, work, tell)
    tell("switching", done, total, "the version you have keeps answering until this is done")
    return switch(context, kb_id, str(latest["digest"]), at, accept_worse)


def _own_vectors(
    context: ServiceContext,
    detail: dict[str, Any],
    latest: dict[str, Any],
    file: str,
    work: Path,
    tell: Callable,
) -> None:
    if detail.get("index") != "pack":
        return
    folder = opened_folder(context.config, file)
    manifest = container.parse_manifest((folder / container.MANIFEST).read_bytes())
    if versions.spaces_of(folder, manifest) or not manifest.get("spaces"):
        return
    if not latest.get("full"):
        return
    full = {**latest["full"], "digest": latest["digest"], "version": latest["version"]}
    path = _obtain(context, detail, full, lambda size: tell("downloading", size, full["bytes"]))
    whole = work / "whole"
    whole.mkdir()
    with pack_open._stream(context, path) as stream:
        container.unpack(stream, whole)
    if container.digest_of((whole / container.MANIFEST).read_bytes()) != latest["digest"]:
        raise Unverified(container.MANIFEST, "it is not the version the record names")
    shutil.rmtree(folder)
    whole.rename(folder)


def switch(
    context: ServiceContext, kb_id: str, digest: str, file: str, accept_worse: bool = False
) -> dict[str, Any]:
    from pheasant.services import pack_index

    row, detail = pack_follow.held(context, kb_id)
    folder = opened_folder(context.config, file)
    manifest = load(folder, digest)
    gone = versions.withdrawn(manifest, detail.get("redacted") or [])
    if gone:
        versions.redact(folder, manifest, str(detail["series"]), gone)
    current = load(opened_folder(context.config, str(row["file"])), str(row["digest"]))
    payloads = _payloads(context, kb_id, manifest, digest, file, detail)
    series = manifest.get("series") or {}
    changes = {
        "version": int(series.get("version") or 0),
        "partial": bool(manifest.get("partial")),
        "terms": {**(manifest.get("terms") or {}), **_end_of(detail)},
        "recovery_key": manifest.get("recovery_key") or detail.get("recovery_key"),
        **pack_index.choice(
            context,
            manifest,
            folder,
            digest,
            str(detail.get("wanted_index") or "region"),
            bool(detail.get("mine")),
        )[0],
        "closed": False,
    }
    pack_follow.save(
        context,
        kb_id,
        pending={
            "digest": digest,
            "file": file,
            "payloads": payloads,
            "unchanged": _same_sections(current, manifest, payloads, detail),
            "detail": changes,
            "accept_worse": accept_worse,
        },
        questions=_questions(context, kb_id, detail) or None,
        failed=None,
        held_back=None,
    )
    _nudge(context, kb_id)
    result = _wait(context, kb_id, digest)
    _forget_old(context, kb_id)
    return result


def _end_of(detail: dict[str, Any]) -> dict[str, Any]:
    terms = detail.get("terms") or {}
    return {k: terms[k] for k in ("ends_at", "at_end") if k in terms}


def _nudge(context: ServiceContext, kb_id: str) -> None:
    _row, detail = pack_follow.held(context, kb_id)
    names = list(detail.get("sources") or [])
    if not names and detail.get("pending"):
        from pheasant.registry.source_registry import SourceRegistry

        first = detail["pending"]["payloads"][0]
        SourceRegistry(context.config, context.state).install(first)
        names = [first["name"]]
    if not names:
        return
    try:
        context.indexing.start_sync(names[0])
    except Exception:  # noqa: BLE001 - what happened is recorded on the pack, and tried again
        logger.warning("%s: the switch did not finish", kb_id, exc_info=True)


def _wait(context: ServiceContext, kb_id: str, digest: str) -> dict[str, Any]:
    deadline = time.monotonic() + WAIT_SECONDS
    while time.monotonic() < deadline:
        row, detail = pack_follow.held(context, kb_id)
        if row["digest"] == digest and not detail.get("pending"):
            audit.record(
                context.state,
                "pack.version_changed",
                "knowledge_base",
                kb_id,
                knowledge_base=kb_id,
                details={"version": detail.get("version"), "digest": digest},
            )
            return pack_open.state(context, kb_id) or {}
        if detail.get("held_back"):
            return {**(pack_open.state(context, kb_id) or {}), "held_back": detail["held_back"]}
        if detail.get("failed"):
            raise RuntimeError(
                f"the update did not finish ({detail['failed']['error']}). The version you had "
                "keeps answering, and it is tried again in a few minutes"
            )
        time.sleep(0.5)
    raise RuntimeError("the update is still waiting for the indexer; it continues by itself")


def _payloads(
    context: ServiceContext,
    kb_id: str,
    manifest: dict[str, Any],
    digest: str,
    file: str,
    detail: dict[str, Any],
) -> list[dict[str, Any]]:
    known: dict[str, dict[str, Any]] = {}
    for name in detail.get("sources") or []:
        held = context.state.get_source(name)
        if held:
            config = json.loads(held["config_json"] or "{}")
            known[str((config.get("pack") or {}).get("key"))] = config
    made = pack_open.source_payloads(
        context,
        kb_id,
        manifest,
        digest,
        file,
        bool(detail.get("mine")),
        list(detail.get("sources") or []),
    )
    return [
        {**known[p["pack"]["key"]], "pack": p["pack"]} if p["pack"]["key"] in known else p
        for p in made
    ]


def _same_sections(
    before: dict[str, Any], after: dict[str, Any], payloads: list[dict], detail: dict[str, Any]
) -> list[str]:
    def contents(manifest: dict[str, Any]) -> dict[str, Any]:
        return {str(s["key"]): s.get("content") for s in manifest.get("sources") or []}

    had, now_held = contents(before), contents(after)
    known = set(detail.get("sources") or [])
    if detail.get("redacted"):
        return []
    return [
        p["name"]
        for p in payloads
        if p["name"] in known
        and now_held.get(p["pack"]["key"])
        and had.get(p["pack"]["key"]) == now_held[p["pack"]["key"]]
    ]


def _questions(context: ServiceContext, kb_id: str, detail: dict) -> list[dict[str, Any]]:
    kept = [q for q in detail.get("questions") or [] if not q.get("from")]
    ours = set(detail.get("sources") or [])
    for row in context.state.rows(
        "SELECT id, title, payload_json FROM saved_artifacts WHERE kb_id=? AND kind='question' "
        "ORDER BY updated_at DESC LIMIT ?",
        (kb_id, MAX_QUESTIONS),
    ):
        payload = json.loads(row["payload_json"] or "{}")
        cited = [
            str(c.get("path"))
            for c in payload.get("citations") or []
            if c.get("source") in ours and c.get("path")
        ]
        asked = str(payload.get("question") or row["title"] or "")
        if cited and asked:
            kept.append({"question": asked, "expect": cited, "from": str(row["id"])})
    return kept[:MAX_QUESTIONS]


def rollback(
    context: ServiceContext, jobs: Any, kb_id: str, version: int | None = None
) -> dict[str, Any]:
    require_permission("sources.manage")
    row, detail = pack_follow.held(context, kb_id)
    current = int(detail.get("version") or 0)
    found = [
        dict(held)
        for held in context.state.rows(
            "SELECT * FROM pack_held WHERE kb_id=? AND digest<>? ORDER BY version DESC",
            (kb_id, row["digest"]),
        )
        if (int(held["version"]) == version if version is not None else held["version"] < current)
    ]
    if not found:
        raise NotSubscribed(kb_id, "that version is not kept here")
    digest = str(found[0]["digest"])
    file = stored_file(str(row["workspace_id"]), digest)
    if detail.get("pending"):
        raise NotSubscribed(kb_id, "an update is being switched to; try again when it is done")
    pack_follow.save(
        context, kb_id, skipped=int((detail.get("latest") or {}).get("version") or current)
    )

    def act(_work: Path, tell: Callable) -> dict[str, Any]:
        tell("switching", 0, 1, f"version {found[0]['version']}")
        return switch(context, kb_id, digest, file, accept_worse=True)

    started = _run(context, jobs, kb_id, f"Rolling back {kb_id}", act)
    return {**started, "version": int(found[0]["version"])}


def settings(
    context: ServiceContext,
    kb_id: str,
    *,
    updates: str | None = None,
    feed: str | None = None,
    questions: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    require_permission("sources.manage")
    row, detail = pack_follow.held(context, kb_id)
    changes: dict[str, Any] = {}
    if updates is not None:
        if updates not in ("auto", "manual"):
            raise InvalidRequest("updates is auto or manual")
        changes["updates"] = updates
    if feed is not None:
        changes["feed"] = feed_for(context, str(detail.get("series")), feed or None)
    if questions is not None:
        changes["questions"] = [
            {
                "question": str(q.get("question") or "")[:500],
                "expect": [str(p)[:500] for p in q.get("expect") or []][:20],
            }
            for q in questions[:MAX_QUESTIONS]
            if q.get("question") and q.get("expect")
        ]
    if changes:
        pack_follow.save(context, kb_id, **changes)
        if row["mode"] == pack_follow.MOUNT and ("updates" in changes or "feed" in changes):
            context.state.execute(
                "UPDATE opened_packs SET mode='subscribe' WHERE kb_id=?", (kb_id,)
            )
            pack_follow.save(context, kb_id)
        audit.record(
            context.state,
            "pack.settings_changed",
            "knowledge_base",
            kb_id,
            knowledge_base=kb_id,
            details={"changed": sorted(changes)},
        )
    return pack_open.state(context, kb_id) or {}


def _forget_old(context: ServiceContext, kb_id: str) -> None:
    row, _detail = pack_follow.held(context, kb_id)
    kept = 0
    for held in context.state.rows(
        "SELECT * FROM pack_held WHERE kb_id=? ORDER BY version DESC", (kb_id,)
    ):
        if held["digest"] == row["digest"]:
            continue
        kept += 1
        if kept > KEPT:
            drop_version(context, kb_id, str(row["workspace_id"]), str(held["digest"]))


def drop_version(context: ServiceContext, kb_id: str, workspace: str, digest: str) -> None:
    context.state.execute("DELETE FROM pack_held WHERE kb_id=? AND digest=?", (kb_id, digest))
    pack_open.drop_folder(context, workspace, stored_file(workspace, digest))


def close(context: ServiceContext, kb_id: str) -> None:
    row, _detail = pack_follow.held(context, kb_id)
    pack_follow.save(
        context,
        kb_id,
        pending={
            "digest": row["digest"],
            "file": row["file"],
            "payloads": [],
            "unchanged": [],
            "detail": {"closed": True},
            "accept_worse": True,
            "quiet": True,
        },
    )
    _nudge(context, kb_id)
    audit.record(
        context.state, "pack.closed", "knowledge_base", kb_id, knowledge_base=kb_id, details={}
    )


def _again(context: ServiceContext, jobs: Any, kb_id: str) -> None:
    row, _detail = pack_follow.held(context, kb_id)
    _run(
        context,
        jobs,
        kb_id,
        f"Opening {kb_id} again",
        lambda _work, _tell: switch(context, kb_id, str(row["digest"]), str(row["file"]), True),
    )


def _run(
    context: ServiceContext, jobs: Any, kb_id: str, label: str, act: Callable[..., dict[str, Any]]
) -> dict[str, Any]:
    from pheasant.security.authorization import background_target
    from pheasant.services import pack_publish

    target = f"pack-update:{kb_id}"
    running = jobs.active_snapshot_for(target)
    if running:
        return {**running, "job_id": running["id"], "reused": "running"}
    job = jobs.create(KIND, label, [target])
    threading.Thread(
        target=background_target(lambda: pack_publish.in_job(context, jobs, job.id, act)),
        name=f"pheasant-{KIND}-{job.id}",
        daemon=True,
    ).start()
    return {**job.as_dict(), "job_id": job.id, "knowledge_base": kb_id}


def _due(moment: Any, seconds: int) -> bool:
    try:
        return datetime.fromisoformat(str(moment)) < datetime.now(UTC) - timedelta(seconds=seconds)
    except (TypeError, ValueError):
        return True


def beat(context: ServiceContext, jobs: Any) -> None:
    from pheasant.persistence import pack_tables

    for kb_id, row in pack_tables.followed(context.state).items():
        try:
            _tend(context, jobs, kb_id, row["detail"])
        except Exception:  # noqa: BLE001 - one subscription never stops the others
            logger.warning("the pack in %s could not be checked", kb_id, exc_info=True)


def _tend(context: ServiceContext, jobs: Any, kb_id: str, detail: dict[str, Any]) -> None:
    from pheasant.services import pack_redact

    every = CHECK_SECONDS.get(str((detail.get("feed") or {}).get("kind")))
    if every is not None and _due(detail.get("tried_at"), every):
        detail = _check(context, kb_id)
    pack_redact.finish(context, kb_id)
    if (kb_scope.lifecycle_row(context.state, kb_id) or {}).get("status") != "active":
        return
    if detail.get("pending"):
        failed = detail.get("failed")
        if failed is None or _due(failed.get("at"), RETRY_SECONDS):
            pack_follow.save(context, kb_id, failed=None)
            _nudge(context, kb_id)
        return
    if pack_follow.over(detail):
        if (detail.get("terms") or {}).get("at_end") == "lock" and not detail.get("closed"):
            close(context, kb_id)
        return
    if detail.get("closed"):
        _again(context, jobs, kb_id)
        return
    latest = int((detail.get("latest") or {}).get("version") or 0)
    if (
        detail.get("updates") == "auto"
        and latest > int(detail.get("version") or 0)
        and detail.get("skipped") != latest
        and (detail.get("held_back") or {}).get("version") != latest
    ):
        _start(context, jobs, kb_id)
