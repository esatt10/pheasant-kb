from __future__ import annotations

import hashlib
import json
import uuid
from collections import defaultdict
from datetime import UTC, datetime

from pheasant.graph.provenance import REFERS_TO
from pheasant.ingestion.content_types import MEMORY_ARTIFACT_TYPE
from pheasant.persistence import fluid as metadata
from pheasant.persistence import fluid_entities as storage
from pheasant.security.authorization import require_permission
from pheasant.security.identity import current_identity
from pheasant.services import kb_scope
from pheasant.services.inventory import ARTIFACT_SCOPE, reader
from pheasant.services.inventory_detail import (
    _has_in_edges,
    _incoming,
    _node_attributes,
    _outgoing,
)

MAX_DOCS = 5000
MAX_MENTIONS = 10000
MAX_RELATED_DOCS = 300


def _json(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"))


def _digest(value):
    return hashlib.sha256(_json(value).encode()).hexdigest()


def _actor():
    from pheasant.security.identity import API_TOKEN, SHARED_TOKEN_PRINCIPAL

    identity = current_identity()
    if identity is None or not identity.principal:
        raise ValueError("verified person required")
    if not identity.is_person and not (
        identity.method == API_TOKEN and identity.principal == SHARED_TOKEN_PRINCIPAL
    ):
        raise ValueError("verified person required")
    owner = {"credential": "shared-token"} if not identity.is_person else identity.principal.lower()
    return _json([identity.tenant_id, owner])


class Entities:
    def __init__(self, context, knowledge_base=None):
        self.context = context
        self.state = context.state
        self.kb = context.knowledge_base(knowledge_base)
        if kb_scope.requested() and self.kb != kb_scope.requested():
            raise ValueError("knowledge base outside request scope")
        self.actor = _actor()
        storage.initialize(self.state)

    def _readable(self, ids):
        clause, params = kb_scope.artifact_clause(self.context, self.kb)
        rows = self.state.rows(
            "SELECT a.id,a.source_id,a.relative_path,a.sha256,a.acl FROM artifacts a "
            f"WHERE {ARTIFACT_SCOPE}{clause} AND a.id = ANY(?::text[])",
            (MEMORY_ARTIFACT_TYPE, *params, sorted(ids)),
        )
        configured = self.context.config.knowledge_base_id
        rows = [r for r in rows if kb_scope.owner_of(str(r["source_id"]), configured) == self.kb]
        admit = reader(self.context, None, None)
        visible = {
            str(r["id"]): {
                "id": str(r["id"]),
                "source": str(r["source_id"]),
                "path": str(r["relative_path"]),
                "sha256": r["sha256"],
            }
            for r in (admit(rows) if admit else rows)
        }
        return {str(r["id"]) for r in rows}, visible

    def _everyone(self):
        if _has_in_edges(self.context.graph):
            return []
        clause, params = kb_scope.artifact_clause(self.context, self.kb)
        rows = self.state.rows(
            f"SELECT a.id FROM artifacts a WHERE {ARTIFACT_SCOPE}{clause}",
            (MEMORY_ARTIFACT_TYPE, *params),
        )
        if len(rows) > MAX_DOCS:
            raise ValueError("entity scope exceeds document limit")
        return [str(r["id"]) for r in rows]

    def _native(self, mentions):
        native = {}
        for source, target, types in _outgoing(self.context.graph, sorted(mentions)):
            if source in mentions and REFERS_TO in types:
                if source in native and native[source] != target:
                    raise ValueError("ambiguous native entity")
                native[source] = target
        return native

    def _overlays(self, conn):
        return {
            str(r[0]): str(r[1])
            for r in conn.execute(
                "SELECT mention_id,target_id FROM pilot_entity_assignments WHERE kb_id=?",
                (self.kb,),
            ).fetchall()
        }

    def _group_of(self, conn, entity):
        attrs = _node_attributes(self.context.graph, [entity]).get(entity) or {}
        if attrs.get("type") != "entity":
            return entity
        found = self._overlays(conn).get(entity) or self._native({entity}).get(entity)
        if not found:
            raise ValueError("entity unavailable")
        return found

    def _catalog(self, conn, entities, extra=()):
        graph = self.context.graph
        if graph is None:
            raise ValueError("entity graph unavailable")
        self.context.knowledge_base(self.kb)
        wanted = {str(entity) for entity in entities if entity}
        overlays = self._overlays(conn)
        everyone = self._everyone()
        seeds = {str(mention) for mention in extra}
        seeds |= {mention for mention, target in overlays.items() if target in wanted}
        referrers = everyone
        if everyone:
            referrers = sorted({t for _s, t, types in _outgoing(graph, everyone) if types})
        for source, _target, types in _incoming(graph, sorted(wanted), everyone=referrers):
            if REFERS_TO in types:
                seeds.add(source)
        if len(seeds) > MAX_MENTIONS:
            raise ValueError("entity scope exceeds mention limit")
        named: defaultdict[str, set[str]] = defaultdict(set)
        for source, target, types in _incoming(graph, sorted(seeds), everyone=everyone):
            if "mentions" in types:
                named[target].add(source)
        docs, visible = self._readable({doc for held in named.values() for doc in held})
        mentions = {key: held & docs for key, held in named.items() if held & docs}
        beside = sorted({doc for held in mentions.values() for doc in held if doc in visible})
        for source, target, types in _outgoing(graph, beside[:MAX_RELATED_DOCS]):
            if "mentions" in types and target not in seeds:
                mentions.setdefault(target, set()).add(source)
        attrs = _node_attributes(graph, sorted(mentions))
        mentions = {
            key: value
            for key, value in mentions.items()
            if (attrs.get(key) or {}).get("type") == "entity"
        }
        return {
            "mentions": mentions,
            "native": self._native(mentions),
            "overlays": overlays,
            "attrs": attrs,
            "visible": visible,
        }

    def _revision(self, conn):
        row = conn.execute(
            "SELECT revision FROM pilot_entity_revisions WHERE kb_id=?", (self.kb,)
        ).fetchone()
        return int(row[0]) if row else 0

    @staticmethod
    def _group(catalog, mention):
        return catalog["overlays"].get(mention, catalog["native"].get(mention))

    def _members(self, catalog, entity):
        return {m for m in catalog["mentions"] if self._group(catalog, m) == entity}

    def _visible_mentions(self, catalog, mentions):
        return {m for m in mentions if catalog["mentions"][m] & catalog["visible"].keys()}

    def _detail(self, catalog, entity):
        members = self._members(catalog, entity)
        visible = self._visible_mentions(catalog, members)
        if not visible:
            raise ValueError("entity unavailable")
        items = []
        for mention in sorted(visible):
            docs = [
                catalog["visible"][d]
                for d in sorted(catalog["mentions"][mention])
                if d in catalog["visible"]
            ]
            items.append(
                {
                    "id": mention,
                    "label": str((catalog["attrs"].get(mention) or {}).get("label") or ""),
                    "citations": docs,
                }
            )
        supporting = {
            doc
            for mention in visible
            for doc in catalog["mentions"][mention]
            if doc in catalog["visible"]
        }
        related = defaultdict(set)
        related_labels = defaultdict(set)
        for mention, docs in catalog["mentions"].items():
            group = self._group(catalog, mention)
            if group and group != entity:
                matched = docs & supporting & catalog["visible"].keys()
                related[group].update(matched)
                label = str((catalog["attrs"].get(mention) or {}).get("label") or "")
                if matched and label:
                    related_labels[group].add(label)
        ranked = [
            {
                "id": group,
                "label": sorted(related_labels[group])[0] if related_labels[group] else group,
                "documents": len(docs),
            }
            for group, docs in related.items()
            if docs
        ]
        ranked.sort(key=lambda r: (-r["documents"], r["id"]))
        return {
            "id": entity,
            "mentions": items,
            "related": ranked[:50],
            "related_truncated": len(ranked) > 50,
        }

    def detail(self, entity):
        if not isinstance(entity, str) or not entity:
            raise ValueError("entity required")
        with self.state.backend.conn as conn:
            entity = self._group_of(conn, entity)
            audited = conn.execute(
                "SELECT affected_json FROM pilot_entity_audit WHERE kb_id=? "
                "ORDER BY revision DESC LIMIT 100",
                (self.kb,),
            ).fetchall()
            catalog = self._catalog(
                conn, [entity], {mention for row in audited for mention in json.loads(row[0])}
            )
            result = self._detail(catalog, entity)
            history = []
            rows = conn.execute(
                "SELECT operation_id,actor,reason,affected_json,revision,action,created_at "
                "FROM pilot_entity_audit WHERE kb_id=? "
                "ORDER BY revision DESC LIMIT 100",
                (self.kb,),
            ).fetchall()
            for row in rows:
                after = json.loads(row[3])
                if entity not in after.values() and not any(
                    self._group(catalog, m) == entity for m in after
                ):
                    continue
                if set(after) <= self._visible_mentions(
                    catalog, set(after) & set(catalog["mentions"])
                ) and all(catalog["mentions"][m] <= catalog["visible"].keys() for m in after):
                    history.append(
                        {
                            "operation_id": row[0],
                            "actor": row[1],
                            "reason": row[2],
                            "revision": row[4],
                            "action": row[5],
                            "created_at": row[6],
                        }
                    )
            return {
                "knowledge_base": self.kb,
                "revision": self._revision(conn),
                "entity": result,
                "history": history,
                "history_limit": 100,
                "limitation": (
                    "Overlay affects this entity detail view only; "
                    "indexed graph and search remain unchanged."
                ),
            }

    def _proposal(self, catalog, request, destination):
        source = request["entity_id"]
        members = self._members(catalog, source)
        visible = self._visible_mentions(catalog, members)
        if not visible:
            raise ValueError("entity unavailable")
        if request["kind"] == "merge":
            if destination == source:
                raise ValueError("entities must differ")
            self._detail(catalog, destination)
            selected = members
        else:
            selected = set(request["mention_ids"])
            if not selected or not selected < members:
                raise ValueError("split requires a proper subset of mentions")
        if not selected <= visible or any(
            not catalog["mentions"][m] <= catalog["visible"].keys() for m in selected
        ):
            raise ValueError("entity inputs unavailable")
        before = {m: catalog["overlays"].get(m) for m in sorted(selected)}
        after = {m: destination for m in sorted(selected)}
        evidence = {
            "source": self._detail(catalog, source),
            "target": self._detail(catalog, destination) if request["kind"] == "merge" else None,
        }
        return before, after, evidence

    def plan(
        self,
        *,
        kind,
        entity_id,
        target_entity_id=None,
        mention_ids=None,
        reason,
        expected_revision,
        idempotency_key,
    ):
        require_permission("sources.manage")
        if kind not in {"merge", "split"} or not isinstance(entity_id, str) or not entity_id:
            raise ValueError("merge or split and source entity are required")
        if not isinstance(reason, str) or not reason.strip() or len(reason) > 1000:
            raise ValueError("a reason of at most 1000 characters is required")
        if (
            not isinstance(idempotency_key, str)
            or not idempotency_key.strip()
            or len(idempotency_key) > 256
        ):
            raise ValueError("idempotency key required")
        if (
            isinstance(expected_revision, bool)
            or not isinstance(expected_revision, int)
            or expected_revision < 0
        ):
            raise ValueError("expected revision required")
        ids = mention_ids or []
        if (
            not isinstance(ids, list)
            or any(not isinstance(i, str) or not i for i in ids)
            or len(set(ids)) != len(ids)
        ):
            raise ValueError("invalid mention IDs")
        if (kind == "merge" and ids) or (kind == "split" and target_entity_id):
            raise ValueError("unexpected operation fields")
        if len(ids) > MAX_MENTIONS:
            raise ValueError("too many mention IDs")
        if kind == "merge" and (not isinstance(target_entity_id, str) or not target_entity_id):
            raise ValueError("target entity required")
        request = {
            "kind": kind,
            "entity_id": entity_id,
            "target_entity_id": target_entity_id,
            "mention_ids": sorted(ids),
            "reason": reason.strip(),
            "expected_revision": expected_revision,
        }
        with self.state.backend.conn as conn:
            metadata.lock(conn, f"entities:{self.kb}")
            previous = conn.execute(
                "SELECT operation_id,request_json,after_json,preview_token,state "
                "FROM pilot_entity_operations WHERE kb_id=? AND actor=? AND idempotency_key=?",
                (self.kb, self.actor, idempotency_key),
            ).fetchone()
            if previous and previous[1] != _json(request):
                raise ValueError("idempotency key reused")
            if previous and previous[4] != "preview":
                raise ValueError("operation already applied")
            if self._revision(conn) != expected_revision:
                raise ValueError("entity revision conflict")
            destination = (
                next(iter(json.loads(previous[2]).values()))
                if previous
                else target_entity_id
                if kind == "merge"
                else "overlay:" + uuid.uuid4().hex
            )
            catalog = self._catalog(conn, [entity_id, destination], ids)
            before, after, evidence = self._proposal(catalog, request, destination)
            token = _digest(
                {
                    "kb": self.kb,
                    "actor": self.actor,
                    "request": request,
                    "before": before,
                    "after": after,
                    "evidence": evidence,
                }
            )
            if previous:
                if previous[3] != token:
                    raise ValueError("entity preview stale")
                operation_id = previous[0]
            else:
                operation_id = uuid.uuid4().hex
                conn.execute(
                    "INSERT INTO pilot_entity_operations(operation_id,kb_id,actor,idempotency_key,"
                    "request_json,before_json,after_json,preview_token,state,reason) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?)",
                    (
                        operation_id,
                        self.kb,
                        self.actor,
                        idempotency_key,
                        _json(request),
                        _json(before),
                        _json(after),
                        token,
                        "preview",
                        request["reason"],
                    ),
                )
            return {
                "operation_id": operation_id,
                "preview_token": token,
                "expected_revision": expected_revision,
                "source": evidence["source"],
                "target": evidence["target"],
                "target_entity_id": destination,
                "mention_ids": sorted(after),
                "reason": request["reason"],
            }

    def apply(self, operation_id, preview_token):
        require_permission("sources.manage")
        with self.state.backend.conn as conn:
            metadata.lock(conn, f"entities:{self.kb}")
            row = conn.execute(
                "SELECT request_json,before_json,after_json,preview_token,state,result_revision "
                "FROM pilot_entity_operations WHERE operation_id=? AND kb_id=? AND actor=?",
                (operation_id, self.kb, self.actor),
            ).fetchone()
            if not row or not preview_token or row[3] != preview_token:
                raise ValueError("entity preview unavailable")
            request, before, after = json.loads(row[0]), json.loads(row[1]), json.loads(row[2])
            catalog = self._catalog(
                conn, [request["entity_id"], *after.values()], [*after, *request["mention_ids"]]
            )
            if row[4] == "applied":
                self._require_readable(catalog, after)
                return {"operation_id": operation_id, "revision": row[5]}
            if row[4] != "preview" or self._revision(conn) != request["expected_revision"]:
                raise ValueError("entity revision conflict")
            destination = next(iter(after.values()))
            new_before, new_after, evidence = self._proposal(catalog, request, destination)
            token = _digest(
                {
                    "kb": self.kb,
                    "actor": self.actor,
                    "request": request,
                    "before": new_before,
                    "after": new_after,
                    "evidence": evidence,
                }
            )
            if token != preview_token or before != new_before or after != new_after:
                raise ValueError("entity preview stale")
            for mention, target in after.items():
                conn.execute(
                    "INSERT INTO pilot_entity_assignments(kb_id,mention_id,target_id) "
                    "VALUES(?,?,?) "
                    "ON CONFLICT(kb_id,mention_id) DO UPDATE SET target_id=excluded.target_id",
                    (self.kb, mention, target),
                )
            revision = request["expected_revision"] + 1
            self._set_revision(conn, revision)
            conn.execute(
                "UPDATE pilot_entity_operations SET state='applied',result_revision=? "
                "WHERE operation_id=?",
                (revision, operation_id),
            )
            self._audit(conn, operation_id, "apply", request["reason"], revision, after)
            return {
                "operation_id": operation_id,
                "revision": revision,
                "target_entity_id": destination,
            }

    def _require_readable(self, catalog, assignments):
        mentions = set(assignments)
        if not mentions <= set(catalog["mentions"]) or not mentions <= self._visible_mentions(
            catalog, mentions
        ):
            raise ValueError("entity inputs unavailable")
        if any(not catalog["mentions"][m] <= catalog["visible"].keys() for m in mentions):
            raise ValueError("entity inputs unavailable")

    def _set_revision(self, conn, revision):
        conn.execute(
            "INSERT INTO pilot_entity_revisions(kb_id,revision) VALUES(?,?) "
            "ON CONFLICT(kb_id) DO UPDATE SET revision=excluded.revision",
            (self.kb, revision),
        )

    def _audit(self, conn, operation_id, action, reason, revision, affected):
        conn.execute(
            "INSERT INTO pilot_entity_audit(audit_id,operation_id,kb_id,actor,action,"
            "reason,revision,affected_json,created_at) "
            "VALUES(?,?,?,?,?,?,?,?,?)",
            (
                uuid.uuid4().hex,
                operation_id,
                self.kb,
                self.actor,
                action,
                reason,
                revision,
                _json(affected),
                datetime.now(UTC).isoformat(),
            ),
        )

    def undo(self, operation_id, *, expected_revision, reason):
        require_permission("sources.manage")
        if (
            isinstance(expected_revision, bool)
            or not isinstance(expected_revision, int)
            or expected_revision < 0
        ):
            raise ValueError("expected revision required")
        if not isinstance(reason, str) or not reason.strip() or len(reason) > 1000:
            raise ValueError("a reason of at most 1000 characters is required")
        with self.state.backend.conn as conn:
            metadata.lock(conn, f"entities:{self.kb}")
            row = conn.execute(
                "SELECT before_json,after_json,state,result_revision FROM pilot_entity_operations "
                "WHERE operation_id=? AND kb_id=? AND actor=?",
                (operation_id, self.kb, self.actor),
            ).fetchone()
            if (
                not row
                or row[2] != "applied"
                or row[3] != expected_revision
                or self._revision(conn) != expected_revision
            ):
                raise ValueError("undo requires the latest operation")
            before, after = json.loads(row[0]), json.loads(row[1])
            catalog = self._catalog(conn, after.values(), after)
            self._require_readable(catalog, after)
            if any(catalog["overlays"].get(m) != target for m, target in after.items()):
                raise ValueError("entity overlay changed")
            for mention, target in before.items():
                if target is None:
                    conn.execute(
                        "DELETE FROM pilot_entity_assignments WHERE kb_id=? AND mention_id=?",
                        (self.kb, mention),
                    )
                else:
                    conn.execute(
                        "UPDATE pilot_entity_assignments SET target_id=? WHERE kb_id=? "
                        "AND mention_id=?",
                        (target, self.kb, mention),
                    )
            revision = expected_revision + 1
            self._set_revision(conn, revision)
            conn.execute(
                "UPDATE pilot_entity_operations SET state='undone' WHERE operation_id=?",
                (operation_id,),
            )
            self._audit(conn, operation_id, "undo", reason.strip(), revision, after)
            return {"operation_id": operation_id, "revision": revision, "status": "undone"}
