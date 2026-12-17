"""Private, metadata-only compositions over authorized knowledge bases.

Adapters must provide an authoritative KB authorization callback and an
ACL-filtered document enumerator. Returned identities are an allowlist, never
a source-only search scope. This module does not activate retrieval.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from copy import deepcopy

from pheasant.persistence import fluid as storage

MAX_DEPTH = 8
MAX_ORIGINS = 50
MAX_SOURCES = 256
MAX_FILES = 1000
MAX_GROUPS = 100
MAX_GROUP_MEMBERS = 1000


def _json(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"))


def _hash(value):
    return hashlib.sha256(_json(value).encode()).hexdigest()


def _unique_groups(groups):
    return list({_json(group): group for group in groups}.values())


def _path(value):
    if not isinstance(value, str) or not value or value.startswith("/") or "\\" in value:
        raise ValueError("path must be a nonempty relative POSIX path")
    parts = value.split("/")
    if any(p in ("", ".", "..") for p in parts):
        raise ValueError("invalid path component")
    return value


def split_expression(original, source, folder, *, move=False):
    """Snapshot an expression into a folder selection and optional remainder."""
    folder = _path(folder)
    if not source:
        raise ValueError("source is required")
    selection = {
        "type": "filter",
        "input": deepcopy(original),
        "source": source,
        "folder": folder,
        "include": True,
    }
    remainder = (
        {
            "type": "filter",
            "input": deepcopy(original),
            "source": source,
            "folder": folder,
            "include": False,
        }
        if move
        else deepcopy(original)
    )
    return remainder, selection


class Fluid:
    def __init__(self, state, authorize_kb, documents, authorize_retention=None, taxonomy=None):
        self.state = state
        self.authorize_kb = authorize_kb
        self.documents = documents
        self.authorize_retention = authorize_retention
        self.taxonomy = taxonomy
        storage.initialize(state)

    @staticmethod
    def _actor(actor):
        if not isinstance(actor, str) or not actor.strip():
            raise ValueError("authenticated actor required")
        return actor

    def _heads(self, conn, actor):
        rows = conn.execute(
            "SELECT id, revision, expression FROM fluid_heads WHERE owner=?", (actor,)
        ).fetchall()
        return {r[0]: (int(r[1]), json.loads(r[2])) for r in rows}

    def _resolve(self, actor, heads, changes, bounds, *, committing=False):
        # Bounds are explicit sets of stable (origin KB, document ID) pairs.
        if bounds is not None:
            bounds = {tuple(v) for v in bounds}
        origins, sources, revisions = set(), set(), {}
        taxonomy_cache = {}
        leaves = {}

        def visit(expr, depth, stack):
            if depth > MAX_DEPTH or not isinstance(expr, dict):
                raise ValueError("invalid expression or maximum depth exceeded")
            kind = expr.get("type")
            if kind == "empty":
                return {}
            if kind == "leaf":
                kb = expr.get("kb")
                if not isinstance(kb, str) or not kb or not self.authorize_kb(actor, kb):
                    raise ValueError("origin unavailable")
                if committing and kb not in origins and hasattr(self, "context"):
                    state = self.state.rows(
                        "SELECT status FROM knowledge_base_lifecycle WHERE kb_id=?", (kb,)
                    )
                    if state and state[0]["status"] in {"purge_scheduled", "purged"}:
                        raise ValueError("origin scheduled for removal")
                origins.add(kb)
                if len(origins) > MAX_ORIGINS:
                    raise ValueError("too many origins")
                if kb in leaves:
                    return leaves[kb]
                result = {}
                for doc in self.documents(actor, kb):
                    if not all(
                        isinstance(doc.get(k), str) and doc[k] for k in ("id", "source", "path")
                    ):
                        raise ValueError("document lacks identity, source or path")
                    _path(doc["path"])
                    sources.add((kb, doc["source"]))
                    if len(sources) > MAX_SOURCES:
                        raise ValueError("too many sources")
                    identity = (kb, doc["id"])
                    if bounds is None or identity in bounds:
                        result[(kb, doc["id"], doc["source"], doc["path"])] = {
                            "origin": kb,
                            "id": doc["id"],
                            "source": doc["source"],
                            "path": doc["path"],
                            "sha256": doc.get("sha256"),
                        }
                leaves[kb] = result
                return result
            if kind == "ref":
                ref = expr.get("id")
                if ref in stack or not isinstance(ref, str):
                    raise ValueError("composition cycle")
                if ref in changes:
                    return visit(changes[ref], depth + 1, stack | {ref})
                if ref not in heads:
                    raise ValueError("composition unavailable")
                revision, child = heads[ref]
                revisions[ref] = revision
                return visit(child, depth + 1, stack | {ref})
            if kind == "union":
                items = expr.get("items")
                if not isinstance(items, list) or not items:
                    raise ValueError("union requires items")
                result = {}
                for child in items:
                    for key, doc in visit(child, depth + 1, stack).items():
                        if key in result:
                            previous = result[key]
                            if previous["sha256"] != doc["sha256"]:
                                raise ValueError("inconsistent revision for one document")
                            groups = previous.get("groups", []) + doc.get("groups", [])
                            result[key] = (
                                {**previous, "groups": _unique_groups(groups)}
                                if groups
                                else previous
                            )
                        else:
                            result[key] = doc
                groups = expr.get("groups", [])
                if not isinstance(groups, list) or len(groups) > MAX_GROUPS:
                    raise ValueError("invalid composition groups")
                total = 0
                for group in groups:
                    if (
                        not isinstance(group, dict)
                        or set(group) != {"uid", "name", "kind", "query", "scope", "members"}
                        or any(
                            not isinstance(group[k], str) or len(group[k]) > 2048
                            for k in ("uid", "name", "kind", "query", "scope")
                        )
                        or not group["uid"]
                        or not group["name"]
                        or group["kind"] not in {"drawn", "manual", "shallow", "deep", "parent"}
                        or not isinstance(group["members"], list)
                    ):
                        raise ValueError("invalid composition group")
                    total += len(group["members"])
                    if total > MAX_GROUP_MEMBERS:
                        raise ValueError("too many composition group members")
                    label = {k: group[k] for k in ("uid", "name", "kind", "query", "scope")}
                    for member in group["members"]:
                        if (
                            not isinstance(member, dict)
                            or set(member) != {"origin", "id", "source", "path"}
                            or any(
                                not isinstance(member[k], str)
                                or not member[k]
                                or len(member[k]) > 2048
                                for k in member
                            )
                        ):
                            raise ValueError("invalid composition group member")
                        key = (
                            member["origin"],
                            member["id"],
                            member["source"],
                            _path(member["path"]),
                        )
                        if key in result:
                            doc = result[key]
                            result[key] = {
                                **doc,
                                "groups": _unique_groups(doc.get("groups", []) + [label]),
                            }
                return result
            if kind == "rules":
                rules = expr.get("rules")
                if (
                    set(expr) != {"type", "rules"}
                    or not isinstance(rules, list)
                    or not 1 <= len(rules) <= 100
                ):
                    raise ValueError("invalid selection rules")
                result = {}
                for rule in rules:
                    if (
                        not isinstance(rule, dict)
                        or set(rule) != {"include", "selector"}
                        or type(rule["include"]) is not bool
                        or not isinstance(rule["selector"], dict)
                        or rule["selector"].get("type")
                        not in {"leaf", "files", "source", "folder", "taxonomy"}
                    ):
                        raise ValueError("invalid selection rule")
                    selected = visit(rule["selector"], depth + 1, stack)
                    if rule["include"]:
                        for key, doc in selected.items():
                            if key in result and result[key]["sha256"] != doc["sha256"]:
                                raise ValueError("inconsistent revision for one document")
                            result[key] = doc
                    else:
                        for key in selected:
                            result.pop(key, None)
                return result
            if kind == "difference":
                if set(expr) != {"type", "input", "exclude"}:
                    raise ValueError("invalid difference")
                included = visit(expr["input"], depth + 1, stack)
                excluded = visit(expr["exclude"], depth + 1, stack)
                return {key: doc for key, doc in included.items() if key not in excluded}
            if kind in {"source", "folder", "taxonomy"}:
                child = expr.get("input")
                fields = {"type", "input", "path" if kind == "taxonomy" else "source"}
                if kind == "folder":
                    fields.add("folder")
                if (
                    set(expr) != fields
                    or not isinstance(child, dict)
                    or set(child) != {"type", "kb"}
                    or child.get("type") != "leaf"
                ):
                    raise ValueError("invalid live selection")
                if kind != "taxonomy":
                    source = expr.get("source")
                    if not isinstance(source, str) or not source or len(source) > 2048:
                        raise ValueError("invalid source selection")
                    folder = _path(expr.get("folder")) if kind == "folder" else None
                else:
                    path = expr.get("path")
                    if (
                        not isinstance(path, list)
                        or not 1 <= len(path) <= 64
                        or any(not isinstance(p, str) or not p or len(p) > 2048 for p in path)
                    ):
                        raise ValueError("invalid taxonomy selection")
                docs = visit(child, depth + 1, stack)
                if kind == "taxonomy":
                    kb = child["kb"]
                    if kb not in taxonomy_cache:
                        callback = getattr(self, "taxonomy", None)
                        taxonomy_cache[kb] = (
                            callback(actor, kb, list(docs.values())) if callback else {}
                        )
                    paths = taxonomy_cache[kb]

                    def matches(doc):
                        choices = paths.get((doc["source"], doc["path"]))
                        if not choices:
                            choices = [[doc["source"], *doc["path"].split("/")[:-1]]]
                        return any(p[: len(path)] == path for p in choices)

                    return {key: doc for key, doc in docs.items() if matches(doc)}
                return {
                    key: doc
                    for key, doc in docs.items()
                    if doc["source"] == source
                    and (folder is None or doc["path"].startswith(folder + "/"))
                }
            if kind == "files":
                # Evaluate the leaf afresh so access revocation and document moves
                # cannot turn a saved selection into an authorization grant.
                child, files = expr.get("input"), expr.get("files")
                if (
                    set(expr) != {"type", "input", "files"}
                    or not isinstance(child, dict)
                    or set(child) != {"type", "kb"}
                    or child.get("type") != "leaf"
                    or not isinstance(files, list)
                    or not 1 <= len(files) <= MAX_FILES
                ):
                    raise ValueError("invalid exact file selection")
                selected = set()
                for file in files:
                    if (
                        not isinstance(file, dict)
                        or set(file) != {"id", "source", "path"}
                        or any(not isinstance(file[k], str) or not file[k] for k in file)
                    ):
                        raise ValueError("invalid exact file identity")
                    identity = (file["id"], file["source"], _path(file["path"]))
                    if identity in selected:
                        raise ValueError("duplicate exact file identity")
                    selected.add(identity)
                docs = visit(child, depth + 1, stack)
                return {
                    k: d for k, d in docs.items() if (d["id"], d["source"], d["path"]) in selected
                }
            if kind == "filter":
                folder = _path(expr.get("folder"))
                source = expr.get("source")
                include = expr.get("include")
                if not isinstance(source, str) or not source or not isinstance(include, bool):
                    raise ValueError("invalid folder filter")
                docs = visit(expr.get("input"), depth + 1, stack)
                return {
                    k: d
                    for k, d in docs.items()
                    if (
                        (
                            d["source"] == source
                            and (d["path"] == folder or d["path"].startswith(folder + "/"))
                        )
                        == include
                    )
                }
            raise ValueError("unknown expression")

        result = {}
        for name, expr in changes.items():
            if not isinstance(name, str) or not name:
                raise ValueError("composition id required")
            grouped = {}
            for doc in visit(expr, 1, {name}).values():
                identity = (doc["origin"], doc["id"])
                path = {"source": doc["source"], "path": doc["path"], "sha256": doc["sha256"]}
                if identity not in grouped:
                    grouped[identity] = {**doc, "permitted_paths": []}
                elif grouped[identity]["sha256"] != doc["sha256"]:
                    raise ValueError("inconsistent revision for one document")
                if doc.get("groups"):
                    grouped[identity]["groups"] = _unique_groups(
                        grouped[identity].get("groups", []) + doc["groups"]
                    )
                grouped[identity]["permitted_paths"].append(path)
            for doc in grouped.values():
                doc["permitted_paths"].sort(key=lambda p: (p["source"], p["path"]))
                first = doc["permitted_paths"][0]
                doc.update(first)
            result[name] = [grouped[key] for key in sorted(grouped)]
        return {"documents": result, "revisions": revisions}

    def plan(self, actor, changes, expected, key, bounds=None):
        actor = self._actor(actor)
        if not key or not isinstance(changes, dict) or not changes or set(changes) != set(expected):
            raise ValueError("key, changes and matching expected revisions required")
        request = {
            "changes": changes,
            "bounds": sorted(map(list, bounds)) if bounds is not None else None,
        }
        with self.state.backend.conn as conn:
            storage.lock(conn)
            old = conn.execute(
                "SELECT id, request, expected FROM fluid_operations WHERE owner=? AND idem=?",
                (actor, key),
            ).fetchone()
            if old:
                if old[1] != _json(request) or old[2] != _json(expected):
                    raise ValueError("idempotency key reused with different request")
                return old[0]
            heads = self._heads(conn, actor)
            for name, revision in expected.items():
                if (heads[name][0] if name in heads else 0) != revision:
                    raise ValueError("revision conflict")
            if all(name in heads and heads[name][1] == expr for name, expr in changes.items()):
                raise ValueError("plan has no changes")
            self._resolve(actor, heads, changes, request["bounds"])
            before = {name: heads[name][1] if name in heads else None for name in changes}
            operation = uuid.uuid4().hex
            conn.execute(
                "INSERT INTO fluid_operations(id,owner,idem,request,expected,before_json) "
                "VALUES(?,?,?,?,?,?)",
                (operation, actor, key, _json(request), _json(expected), _json(before)),
            )
            return operation

    def list(self, actor):
        """List only this actor's composition IDs and revisions."""
        actor = self._actor(actor)
        with self.state.backend.conn as conn:
            heads = self._heads(conn, actor)
            return [{"id": key, "revision": value[0]} for key, value in sorted(heads.items())]

    def plan_union(self, actor, composition_id, origins, expected, key, bounds=None):
        if not isinstance(origins, list) or not origins:
            raise ValueError("at least one origin required")
        expr = {"type": "union", "items": [{"type": "leaf", "kb": kb} for kb in origins]}
        return self.plan(actor, {composition_id: expr}, {composition_id: expected}, key, bounds)

    def plan_split(
        self,
        actor,
        composition_id,
        target_id,
        source,
        folder,
        move,
        expected,
        target_expected,
        key,
        bounds=None,
    ):
        actor = self._actor(actor)
        if composition_id == target_id:
            raise ValueError("split target must differ")
        with self.state.backend.conn as conn:
            storage.lock(conn)
            prior = conn.execute(
                "SELECT request FROM fluid_operations WHERE owner=? AND idem=?", (actor, key)
            ).fetchone()
            if prior:
                changes = json.loads(prior[0])["changes"]
                try:
                    original = changes[target_id]["input"]
                except (KeyError, TypeError):
                    raise ValueError("idempotency key reused with different request") from None
            else:
                heads = self._heads(conn, actor)
                if composition_id not in heads or heads[composition_id][0] != expected:
                    raise ValueError("revision conflict")
                original = heads[composition_id][1]
            remainder, selection = split_expression(original, source, folder, move=move)
        return self.plan(
            actor,
            {composition_id: remainder, target_id: selection},
            {composition_id: expected, target_id: target_expected},
            key,
            bounds,
        )

    def plan_body(self, actor, operation):
        """Return the exact request body required to apply an actor-owned plan."""
        actor = self._actor(actor)
        with self.state.backend.conn as conn:
            row = conn.execute(
                "SELECT idem,request,expected FROM fluid_operations WHERE id=? AND owner=?",
                (operation, actor),
            ).fetchone()
            if not row:
                raise ValueError("operation unavailable")
            request = json.loads(row[1])
            return {
                "idempotency_key": row[0],
                "changes": request["changes"],
                "bounds": request["bounds"],
                "expected": json.loads(row[2]),
            }

    def _operation(self, conn, actor, operation):
        row = conn.execute(
            "SELECT request,expected,before_json,preview,applied FROM fluid_operations "
            "WHERE id=? AND owner=?",
            (operation, actor),
        ).fetchone()
        if not row:
            raise ValueError("operation unavailable")
        return json.loads(row[0]), json.loads(row[1]), json.loads(row[2]), row[3], bool(row[4])

    def _preview(self, conn, actor, operation, *, committing=False):
        request, expected, _, _, applied = self._operation(conn, actor, operation)
        heads = self._heads(conn, actor)
        if applied or any((heads[n][0] if n in heads else 0) != rev for n, rev in expected.items()):
            raise ValueError("operation applied or revision conflict")
        result = self._resolve(
            actor, heads, request["changes"], request["bounds"], committing=committing
        )
        token = _hash(
            {"operation": operation, "request": request, "expected": expected, "result": result}
        )
        return result, token

    def preview(self, actor, plan_id):
        actor = self._actor(actor)
        with self.state.backend.conn as conn:
            storage.lock(conn)
            result, token = self._preview(conn, actor, plan_id)
            conn.execute(
                "UPDATE fluid_operations SET preview=? WHERE id=? AND owner=?",
                (token, plan_id, actor),
            )
            return {**result, "token": token}

    def apply(self, actor, plan_id, preview_token):
        actor = self._actor(actor)
        with self.state.backend.conn as conn:
            storage.lock(conn)
            request, expected, _, prior, applied = self._operation(conn, actor, plan_id)
            if applied:
                if prior != preview_token:
                    raise ValueError("preview mismatch")
                return {
                    "operation_id": plan_id,
                    "revisions": {n: r + 1 for n, r in expected.items()},
                }
            _, token = self._preview(conn, actor, plan_id, committing=True)
            if not prior or token != prior or preview_token != prior:
                raise ValueError("stale preview")
            for name, expr in request["changes"].items():
                conn.execute(
                    "INSERT INTO fluid_heads(owner,id,revision,expression) VALUES(?,?,?,?) "
                    "ON CONFLICT(owner,id) DO UPDATE SET revision=excluded.revision, "
                    "expression=excluded.expression",
                    (actor, name, expected[name] + 1, _json(expr)),
                )
            conn.execute("UPDATE fluid_operations SET applied=1 WHERE id=?", (plan_id,))
            return {"operation_id": plan_id, "revisions": {n: r + 1 for n, r in expected.items()}}

    def explain(self, actor, composition_id, bounds=None):
        actor = self._actor(actor)
        with self.state.backend.conn as conn:
            storage.lock(conn)
            heads = self._heads(conn, actor)
            if composition_id not in heads:
                raise ValueError("composition unavailable")
            result = self._resolve(actor, heads, {composition_id: heads[composition_id][1]}, bounds)
            return {"revision": heads[composition_id][0], **result}

    def undo(self, actor, operation_id, key, bounds=None):
        """Restore captured expressions, evaluated over current eligible documents."""
        actor = self._actor(actor)
        with self.state.backend.conn as conn:
            storage.lock(conn)
            request, expected, before, _, applied = self._operation(conn, actor, operation_id)
            if not applied:
                raise ValueError("operation has not been applied")
            changes = {
                name: expr if expr is not None else {"type": "empty"}
                for name, expr in before.items()
            }
            revisions = {name: revision + 1 for name, revision in expected.items()}
            # Undo cannot discard the original caller's transport restriction.
            original_bounds = request["bounds"]
            if original_bounds is not None:
                original = {tuple(x) for x in original_bounds}
                bounds = original if bounds is None else original.intersection(map(tuple, bounds))
        undo_id = self.plan(actor, changes, revisions, key, bounds)
        with self.state.backend.conn as conn:
            _, _, _, token, applied = self._operation(conn, actor, undo_id)
        if applied:
            return self.apply(actor, undo_id, token)
        preview = self.preview(actor, undo_id)
        return self.apply(actor, undo_id, preview["token"])


def shared_builder_identity():
    from pheasant.security.identity import API_TOKEN, SHARED_TOKEN_PRINCIPAL, current_identity

    identity = current_identity()
    return bool(
        identity and identity.method == API_TOKEN and identity.principal == SHARED_TOKEN_PRINCIPAL
    )


def builder_context(context):
    """Keep token-owned builds separate from all personal compositions and boards."""
    if shared_builder_identity():
        return _bind_context(context, None, shared=True)
    return from_context(context)


def from_context(context, workspace=None):
    """Bind a private pilot to the verified person and request workspace.

    Refuses shared tokens and asserted headers, which do not identify a person.
    The caller must intersect the resulting identities with its transport scope.
    """
    return _bind_context(context, workspace, shared=False)


def _taxonomy_paths(graph, docs):
    """Read the same per-source heading trees used by the Builder catalog."""
    if graph is None:
        raise ValueError("taxonomy unavailable")
    result = {}
    for source in {d["source"] for d in docs}:
        remote = getattr(graph, "remote_taxonomy", None)
        if callable(remote):
            outline = remote(source=source, max_nodes=20000)
            if outline.get("truncated"):
                continue  # The catalog falls back to physical folders for this source.

            def walk(nodes, parents):
                for node in nodes:
                    path = [*parents, node["title"]]
                    if node.get("children"):
                        yield from walk(node["children"], path)
                    else:
                        yield path

            for document in outline.get("documents", []):
                paths = list(walk(document.get("tree", []), []))
                if paths:
                    result[(source, document["relative_path"])] = paths
            continue
        grouped = {}
        with graph.reading():
            filtered = getattr(graph, "filtered_nodes", None)
            nodes = (
                filtered(node_type="heading", source_id=source, limit=20001)
                if callable(filtered)
                else graph.iter_nodes()
            )
            count = 0
            for _, data in nodes:
                if data.get("type") != "heading" or data.get("source_id") != source:
                    continue
                count += 1
                if count > 20000:
                    break
                grouped.setdefault(str(data.get("relative_path") or ""), []).append(data)
        if count > 20000:
            continue
        for relative, headings in grouped.items():
            stack = []
            paths = []
            for heading in sorted(headings, key=lambda h: int(h.get("start_line") or 0)):
                level = int(heading.get("level") or 1)
                while stack and stack[-1][0] >= level:
                    stack.pop()
                stack.append((level, str(heading.get("title") or "")))
                paths.append([title for _, title in stack])
            if paths:
                result[(source, relative)] = paths
    return result


def _bind_context(context, workspace, *, shared):
    from pheasant.ingestion.content_types import MEMORY_ARTIFACT_TYPE
    from pheasant.security.identity import current_identity
    from pheasant.services import inventory, kb_scope

    identity = current_identity()
    if (
        identity is None
        or not identity.principal
        or not (identity.is_person or (shared and shared_builder_identity()))
    ):
        raise ValueError("verified person required")
    workspace = context.knowledge_base(workspace)
    transport = kb_scope.across()
    if transport is None and kb_scope.requested():
        transport = (workspace,)
    # A structured owner cannot collide with a person named "shared-token".
    owner = {"credential": "shared-token"} if shared else identity.principal.lower()
    actor = _json([identity.tenant_id, owner, workspace, transport])

    def authorize(request_actor, kb):
        if request_actor != actor or (transport is not None and kb not in transport):
            return False
        try:
            # Re-read membership and lifecycle rather than trust a cached grant.
            kb_scope.invalidate()
            return context.knowledge_base(kb) == kb
        except Exception:
            return False

    def documents(request_actor, kb):
        if not authorize(request_actor, kb):
            raise ValueError("origin unavailable")
        owned, params = kb_scope.artifact_clause(context, kb)
        rows = context.state.rows(
            "SELECT a.id,a.source_id,a.relative_path,a.sha256,a.acl FROM artifacts a "
            f"WHERE {inventory.ARTIFACT_SCOPE}{owned}",
            (MEMORY_ARTIFACT_TYPE, *params),
        )
        admit = inventory.reader(context, identity.principal, None)
        if admit is not None:
            rows = admit(rows)
        return [
            {
                "id": row["id"],
                "source": row["source_id"],
                "path": row["relative_path"],
                "sha256": row["sha256"],
            }
            for row in rows
        ]

    def retain(request_actor, kb, source, document_id, path, text):
        # Retention is an explicit additional source-level permission. A
        # missing, wildcard, disabled or unreadable policy always denies it.
        import os

        from pheasant.security import content_guard as guard
        from pheasant.services import content_guard

        allowed_sources = {
            part.strip()
            for part in os.environ.get("PHEASANT_FLUID_HISTORY_SOURCES", "").split(",")
            if part.strip()
        }
        if not allowed_sources or "*" in allowed_sources or source not in allowed_sources:
            return False
        if not authorize(request_actor, kb):
            return False
        try:
            kb_scope.require_source(context, kb, source)
            row = context.state.get_source(source)
            if not row or not row.get("enabled") or context.state.source_removed(source):
                return False
            matches = [
                d
                for d in documents(request_actor, kb)
                if d["id"] == document_id and d["source"] == source and d["path"] == path
            ]
            if not matches:
                return False
            masked = context.state.rows(
                "SELECT 1 FROM guard_findings WHERE artifact_id=? "
                "AND action IN ('mask','hold','block') LIMIT 1",
                (document_id,),
            )
            if masked:
                return False
            policy = content_guard.policy_for(context, kb)
            if not policy.enabled:
                return False
            scanner = guard.Scanner(policy, salt="fluid-history")
            _, masked, actions = scanner._scan_text(text, None, {})
            return not masked and not actions.intersection({"hold", "block", "mask"})
        except Exception:  # policy or authorization uncertainty is never permission
            return False

    instance = Fluid(
        context.state,
        authorize,
        documents,
        retain,
        lambda request_actor, kb, docs: _taxonomy_paths(context.graph, docs),
    )
    instance.context = context
    return instance, actor
