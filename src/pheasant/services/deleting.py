from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Any

from pheasant.assistant import manage_words as words
from pheasant.persistence import approvals as store
from pheasant.registry.kb_names import local_name
from pheasant.security.authorization import PermissionDenied, require_permission
from pheasant.services import ServiceContext, agent_settings, holding, kb_scope, knowledge_bases
from pheasant.services.errors import InvalidRequest, ServiceError

DOES = frozenset({words.REMOVE, words.REMOVE_SOURCE, words.REMOVE_DOCUMENT, words.DELETE_MANY})
FIELDS = ("what", "knowledge_base", "source", "names", "contains", "folder", "ending", "unused")
DOCUMENTS, SOURCES, SAVED, BASES = "documents", "sources", "saved", "knowledge_bases"
WHAT = (DOCUMENTS, SOURCES, SAVED, BASES)
KIND = {
    DOCUMENTS: holding.DOCUMENT,
    SOURCES: holding.SOURCE,
    SAVED: holding.SAVED,
    BASES: holding.BASE,
}
ONE = {
    holding.DOCUMENT: "document",
    holding.SOURCE: "source",
    holding.SAVED: "saved item",
    holding.BASE: "knowledge base",
    holding.LEAVING: "knowledge base",
}
LEAVING_SAID = "(being removed)"
MOST = 10_000
SLICE = 100
SHOWN = 50
UNUSED_DAYS = 90


@dataclass(frozen=True)
class Item:
    kind: str
    target: str
    label: str
    version: str
    kb_id: str | None

    def row(self) -> dict[str, Any]:
        return self.__dict__


def _digest(*said: Any) -> str:
    return hashlib.sha256(json.dumps(said, sort_keys=True, default=str).encode()).hexdigest()[:20]


def settled(values: dict[str, Any]) -> dict[str, Any]:
    kept = {key: values[key] for key in FIELDS if values.get(key) not in (None, "", [], False)}
    what = str(kept.get("what") or DOCUMENTS)
    if what not in WHAT:
        raise InvalidRequest(f"I can delete several {', '.join(WHAT)} at once.")
    if isinstance(kept.get("names"), str):
        kept["names"] = [kept["names"]]
    if "unused" in kept:
        kept["unused"] = True
    if what in (SOURCES, BASES) and not {"names", "contains", "unused"} & set(kept):
        raise InvalidRequest(f"Say which {what.replace('_', ' ')}: a name, a word or unused.")
    return {**kept, "what": what}


def _named(kept: dict[str, Any], *names: str) -> bool:
    lowered = [name.lower() for name in names if name]
    if wanted := {str(one).lower() for one in kept.get("names") or ()}:
        if not wanted & {*lowered, *(PurePosixPath(name).name for name in lowered)}:
            return False
    word = str(kept.get("contains") or "").lower()
    return not word or any(word in name for name in lowered)


def _documents(context: ServiceContext, kept: dict[str, Any]) -> list[Item]:
    from pheasant.services.inventory import reader

    kb_id = str(kept["knowledge_base"])
    sources = [kept["source"]] if kept.get("source") else _sources_in(context, kb_id)
    rows = context.state.rows(
        "SELECT id, source_id, relative_path, sha256, acl FROM artifacts "
        "WHERE source_id = ANY(?) ORDER BY source_id, relative_path",
        (list(sources),),
    )
    admit = reader(context, None, None)
    folder = str(kept.get("folder") or "").strip("/")
    ending = str(kept.get("ending") or "").lower().lstrip(".")
    used = _used_paths(context, kb_id, sources) if kept.get("unused") else frozenset()
    found = []
    for row in admit(rows) if admit is not None else rows:
        source, path = str(row["source_id"]), str(row["relative_path"])
        inside = path if path.startswith(f"{folder}/") else f"{local_name(source)}/{path}"
        if folder and not inside.startswith(f"{folder}/"):
            continue
        if ending and not path.lower().endswith(f".{ending}"):
            continue
        if (source, path) in used or not _named(kept, path, f"{local_name(source)}/{path}"):
            continue
        found.append(document_item(row, kb_id))
    return found


def document_item(row: Any, kb_id: str) -> Item:
    label = f"{local_name(str(row['source_id']))}/{row['relative_path']}"
    return Item(holding.DOCUMENT, str(row["id"]), label, str(row["sha256"] or ""), kb_id)


def _sources_in(context: ServiceContext, kb_id: str) -> list[str]:
    held = kb_scope.sources_of(context.state, kb_id, context.config.knowledge_base_id)
    return [name for name in held if not name.startswith("__")]


def _used_paths(context: ServiceContext, kb_id: str, sources: list[str]) -> frozenset:
    from pheasant.services import document_uses

    query = document_uses.UseQuery(knowledge_base=kb_id, days=UNUSED_DAYS)
    since = document_uses.usage(context, query)["since"]
    rows = context.state.rows(
        "SELECT DISTINCT source_id, relative_path FROM document_use_daily "
        "WHERE kb_id=? AND day>=? AND source_id = ANY(?) AND (cited > 0 OR opened > 0)",
        (kb_id, since, list(sources)),
    )
    return frozenset((str(row["source_id"]), str(row["relative_path"])) for row in rows)


def source_item(context: ServiceContext, name: str) -> Item:
    row = context.state.get_source(name)
    home = context.knowledge_base(kb_scope.owner_of(name, context.config.knowledge_base_id))
    version = _digest(json.loads(row["config_json"] or "{}")) if row is not None else ""
    return Item(holding.SOURCE, name, local_name(name), version, home)


def _sources(context: ServiceContext, kept: dict[str, Any]) -> list[Item]:
    kb_id = str(kept["knowledge_base"])
    names = [n for n in _sources_in(context, kb_id) if _named(kept, n, local_name(n))]
    if kept.get("unused"):
        used = {source for source, _ in _used_paths(context, kb_id, names)}
        names = [name for name in names if name not in used]
    return [source_item(context, name) for name in names]


def _saved(context: ServiceContext, kept: dict[str, Any]) -> list[Item]:
    from pheasant.services import artifact_lifecycle, artifacts

    kb_id = str(kept["knowledge_base"])
    with kb_scope.bound(kb_id):
        chosen = artifact_lifecycle.select(
            context,
            artifact_lifecycle.Selection(before="9999", archived=False),
            unpublished_only=False,
            most=MOST,
        )
        mine = [one for one in chosen if _named(kept, str(one["title"] or ""), str(one["id"]))]
        for one in mine:
            artifacts._load(context, one["id"], None)
    return [
        Item(
            holding.SAVED,
            str(one["id"]),
            str(one["title"] or one["id"]),
            artifact_lifecycle.version_of(one),
            kb_id,
        )
        for one in mine
    ]


def base_item(context: ServiceContext, kb: dict[str, Any]) -> Item:
    keys = ("lifecycle", "visibility", "owner", "source_count", "revision")
    version = _digest({key: kb.get(key) for key in keys})
    kind = holding.LEAVING if kb.get("lifecycle") == "purge_scheduled" else holding.BASE
    return Item(kind, str(kb["id"]), str(kb["name"]), version, str(kb["id"]))


def _bases(context: ServiceContext, kept: dict[str, Any]) -> list[Item]:
    from pheasant.services import manage_hear

    found = []
    for kb in manage_hear._bases(context):
        said = [kb["id"], kb["name"]]
        if kb["lifecycle"] == "purge_scheduled":
            said.append(f"{kb['name']} {LEAVING_SAID}")
        if kb["id"] == context.config.knowledge_base_id or not _named(kept, *said):
            continue
        if kept.get("unused") and _used_paths(context, kb["id"], _sources_in(context, kb["id"])):
            continue
        found.append(base_item(context, kb))
    return [one for one in found if one.kind == holding.BASE] or found


_FIND = {DOCUMENTS: _documents, SOURCES: _sources, SAVED: _saved, BASES: _bases}


def items_of(context: ServiceContext, action: dict[str, Any]) -> list[Item]:
    do = action["do"]
    if do == words.DELETE_MANY:
        found = _FIND[action["what"]](context, action)
        if not found:
            raise InvalidRequest("I found nothing that matches, so there is nothing to delete.")
        if len(found) > MOST:
            raise InvalidRequest(f"That is {len(found):,} items; at most {MOST:,} at once.")
        return found
    if do == words.REMOVE_SOURCE:
        return [source_item(context, str(action["source"]))]
    if do == words.REMOVE:
        from pheasant.services import manage_hear

        wanted = str(action["knowledge_base"])
        held = next((kb for kb in manage_hear._bases(context) if kb["id"] == wanted), None)
        if held is None:
            raise InvalidRequest(f"There is no knowledge base {wanted}")
        return [base_item(context, held)]
    kb_id, found = str(action["knowledge_base"]), []
    for name in action["documents"]:
        source, _, path = str(name).partition("/")
        found += context.state.rows(
            "SELECT id, source_id, relative_path, sha256 FROM artifacts "
            "WHERE source_id=? AND relative_path=?",
            (source, path),
        )
    return [document_item(row, kb_id) for row in found]


def counted(items: list[Item]) -> str:
    kind = ONE[items[0].kind]
    return f"1 {kind}" if len(items) == 1 else f"{len(items):,} {kind}s"


def after(context: ServiceContext) -> str:
    days = int(holding.days(context))
    return f"Kept for {days} days, then deleted for good. You can bring it back until then."


def final_card(context: ServiceContext, items: list[Item]) -> dict[str, Any]:
    require_permission("security.manage")
    rows = [("After", "Deleted for good now, without the rest of the wait.")]
    warnings = ["This cannot be undone. Everything in it is deleted."]
    if len(items) > 1:
        warnings = ["This cannot be undone. Everything in them is deleted."]
    used = [
        one.label
        for one in items
        if knowledge_bases.removal_impact(context, one.target)["has_dependents"]
    ]
    if used:
        warnings.append(f"Others build on {', '.join(used[:5])} and lose it too.")
    return {
        "title": f"Delete {items[0].label if len(items) == 1 else counted(items)} for good",
        "confirm": "Delete for good",
        "rows": rows,
        "warnings": warnings,
        "state": _digest([one.row() for one in items]),
    }


def card_of(context: ServiceContext, action: dict[str, Any], items: list[Item]) -> dict[str, Any]:
    if items[0].kind == holding.LEAVING:
        return final_card(context, items)
    require_permission("artifacts.manage" if action["what"] == SAVED else "sources.manage")
    most = int(agent_settings.rules(context).delete_batch)
    rows = [("After", after(context))]
    if action.get("knowledge_base"):
        rows.insert(0, ("In", str(action["knowledge_base"])))
    if len(items) > most:
        batches = -(-len(items) // most)
        rows.append(("In parts", f"{batches} parts of up to {most}. You press once for each."))
    warnings = ["They leave search and answers now."]
    if action["what"] == BASES:
        warnings = [
            "Everything in them stops being searchable now, for everyone who can open them."
        ]
    return {
        "title": f"Delete {counted(items)}",
        "confirm": f"Delete {min(len(items), most):,}",
        "rows": rows,
        "warnings": warnings,
        "state": _digest([one.row() for one in items]),
    }


def listed(items: list[Item]) -> list[dict[str, Any]]:
    return [{"address": one.label, "kind": ONE[one.kind]} for one in items[:SHOWN]]


def _now_at(context: ServiceContext, kind: str, rows: list[dict[str, Any]]) -> dict[str, str]:
    targets = [str(row["target"]) for row in rows]
    if kind == holding.DOCUMENT:
        found = context.state.rows("SELECT id, sha256 FROM artifacts WHERE id = ANY(?)", (targets,))
        return {str(row["id"]): str(row["sha256"] or "") for row in found}
    if kind == holding.SOURCE:
        return {
            name: source_item(context, name).version
            for name in targets
            if context.state.get_source(name) is not None and not context.state.source_removed(name)
        }
    if kind == holding.SAVED:
        from pheasant.services import artifact_lifecycle

        chosen = artifact_lifecycle.select(
            context, artifact_lifecycle.Selection(ids=targets, archived=False)
        )
        return {str(one["id"]): artifact_lifecycle.version_of(one) for one in chosen}
    from pheasant.services import manage_hear

    wanted = set(targets)
    held = [kb for kb in manage_hear._bases(context) if kb["id"] in wanted]
    return {
        str(kb["id"]): base_item(context, kb).version
        for kb in held
        if (kb["lifecycle"] == "purge_scheduled") == (kind == holding.LEAVING)
    }


def _take(
    context: ServiceContext, kind: str, rows: list[dict[str, Any]], approval: str, who: str
) -> None:
    if kind == holding.DOCUMENT:
        from pheasant.services import archive

        archive.archive_documents(
            context,
            archive.ArchiveRequest(
                artifact_ids=tuple(str(row["target"]) for row in rows),
                knowledge_base=rows[0]["kb_id"],
                actor=who,
                approval=approval,
            ),
        )
        return
    if kind == holding.SAVED:
        from pheasant.services import artifact_lifecycle

        ids = [str(row["target"]) for row in rows]
        for row in rows:
            holding.keep(
                context,
                kind,
                str(row["target"]),
                str(row["label"]),
                kb_id=row["kb_id"],
                approval=approval,
            )
        artifact_lifecycle.archive(context, artifact_lifecycle.Selection(ids=ids))
        return
    for row in rows:
        target = str(row["target"])
        if kind == holding.SOURCE:
            knowledge_bases.require_writable(context, str(row["kb_id"]), target)
            holding.remove_source(context, target, approval)
            continue
        if kind == holding.LEAVING:
            holding.remove_base_for_good(context, target)
            continue
        kb = knowledge_bases.schedule_purge(context, target, True)
        if kb.get("purge_after"):
            holding.keep(context, kind, target, str(row["label"]), kb_id=target, approval=approval)


def _slice(context: ServiceContext, held: dict[str, Any], left: int) -> list[dict[str, Any]]:
    waiting = store.items(context.state, held["id"], only=store.WAITING, limit=min(SLICE, left))
    if not waiting:
        return []
    first = waiting[0]
    alone = first["kind"] in (holding.SOURCE, holding.BASE, holding.LEAVING)
    same = [
        one for one in waiting if (one["kind"], one["kb_id"]) == (first["kind"], first["kb_id"])
    ]
    return same[:1] if alone else same


def _taken(context: ServiceContext, approval: str) -> frozenset[str]:
    return frozenset(
        str((one["data"] or {}).get("artifact_id") or one["target"])
        for one in store.holds(context.state, approval=approval, limit=MOST)
    )


def run(context: ServiceContext, held: dict[str, Any], who: str) -> dict[str, Any]:
    left = int(agent_settings.rules(context).delete_batch)
    while left > 0 and (rows := _slice(context, held, left)):
        kind, left = rows[0]["kind"], left - len(rows)
        with kb_scope.bound(rows[0]["kb_id"]):
            at = _now_at(context, kind, rows)
            fits = [one for one in rows if at.get(str(one["target"])) == one["version"]]
            missing = [one for one in rows if str(one["target"]) not in at]
            taken = _taken(context, held["id"]) if missing else frozenset()
            ours = [one["n"] for one in missing if str(one["target"]) in taken]
            gone = [one["n"] for one in missing if one["n"] not in ours]
            store.settle(context.state, held["id"], ours, store.HELD)
            changed = [one["n"] for one in rows if one not in fits and one not in missing]
            store.settle(context.state, held["id"], gone, store.LEFT_OUT, "Not there any more")
            store.settle(
                context.state, held["id"], changed, store.LEFT_OUT, "Changed since the card"
            )
            if fits:
                numbers = [one["n"] for one in fits]
                try:
                    _take(context, kind, fits, held["id"], who)
                except (ServiceError, PermissionDenied) as exc:
                    store.settle(context.state, held["id"], numbers, store.LEFT_OUT, str(exc)[:200])
                else:
                    to = store.GONE if kind == holding.LEAVING else store.HELD
                    store.settle(context.state, held["id"], numbers, to)
        store.beat(context.state, held["id"])
    return told(context, held["id"])


def told(context: ServiceContext, approval: str) -> dict[str, Any]:
    counts = store.counts(context.state, approval)
    held, left = counts.get(store.HELD, 0), counts.get(store.WAITING, 0)
    out = store.items(context.state, approval, only=store.LEFT_OUT, limit=20)
    many = held != 1
    says = f"{held:,} {'items are' if many else 'item is'} deleted. {after(context)}"
    if final := counts.get(store.GONE, 0):
        what = "1 knowledge base is" if final == 1 else f"{final:,} knowledge bases are"
        says = f"{what} deleted for good. A large one can take a few minutes to leave the list."
    elif not held:
        says = "Nothing was deleted."
    if out:
        named = "; ".join(f"{one['label']} ({one['note'].lower()})" for one in out[:5])
        more = counts.get(store.LEFT_OUT, 0) - min(len(out), 5)
        says += f" Left alone: {named}{f' and {more} more' if more > 0 else ''}."
    if left:
        says += f" {left:,} are left. Press again for the next part."
    return {
        "says": says,
        "deleted": held + final,
        "kept": held,
        "left_out": counts.get(store.LEFT_OUT, 0),
        "left": left,
    }


def bring_back(context: ServiceContext, approval: str) -> dict[str, Any]:
    back, later = 0, []
    for held in store.holds(context.state, approval=approval, limit=MOST):
        try:
            holding.bring_back(context, held["id"])
        except (ServiceError, PermissionDenied) as exc:
            later.append(f"{held['label']}: {exc}")
        else:
            back += 1
    if not back:
        raise InvalidRequest(later[0] if later else "Nothing of this is held any more.")
    says = f"{back:,} {'item is' if back == 1 else 'items are'} back and being read again."
    if later:
        says += f" Not back yet: {'; '.join(later[:5])}"
    return {"says": says, "back": back, "waiting": len(later)}
