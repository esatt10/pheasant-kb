"""Private immutable board revisions and bounded task workspaces."""

from __future__ import annotations

import hashlib
import json
import math
import uuid
from copy import deepcopy
from datetime import UTC, datetime, timedelta

from pheasant.persistence import fluid as metadata
from pheasant.persistence import fluid_canvas as storage
from pheasant.persistence import fluid_evidence as evidence_storage
from pheasant.services import fluid_ask, fluid_canvas_extras, fluid_evidence, fluid_search

MAX_CARDS = 200
MAX_EDGES = 400
MAX_TTL = 900


def _json(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"))


def _name(value):
    if not isinstance(value, str) or not value.strip() or len(value) > 128:
        raise ValueError("invalid identifier")
    return value


def _clock():
    return datetime.now(UTC)


def _ttl(value):
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= MAX_TTL:
        raise ValueError("ttl_seconds must be between 1 and 900")
    return value


class Canvas:
    def __init__(self, fluid, actor):
        self.fluid = fluid
        self.actor = fluid._actor(actor)
        self.state = fluid.state
        storage.initialize(self.state)
        evidence_storage.initialize(self.state)

    def _check(self, conn, board):
        heads = self.fluid._heads(conn, self.actor)
        for card in board["cards"]:
            if "evidence" in card or "assertion" in card:
                continue
            if card.get("knowledge_base"):
                if not self.fluid.authorize_kb(self.actor, card["knowledge_base"]):
                    raise ValueError("board input unavailable")
            else:
                cid = card["composition_id"]
                if cid not in heads:
                    raise ValueError("board input unavailable")
                self.fluid._resolve(self.actor, heads, {cid: heads[cid][1]}, None)

    def _evidence(self, conn, reference):
        keys = (
            "task_id",
            "run_id",
            "origin",
            "document_id",
            "chunk_id",
            "source",
            "path",
            "sha256",
            "chunk_sha256",
        )
        if not isinstance(reference, dict) or any(
            not isinstance(reference.get(k), str) or not reference[k] for k in keys
        ):
            raise ValueError("invalid evidence reference")
        generation = reference.get("generation")
        _required_generation(generation)
        row = conn.execute(
            "SELECT id,composition_id,generation,status,created_at,expires_at,"
            "scope_json,spec_json "
            "FROM fluid_tasks WHERE owner=? AND id=?",
            (self.actor, reference["task_id"]),
        ).fetchone()
        task = _live(dict(row) if row else None, generation)
        current = _scope(
            self.fluid, self.actor, conn, task["composition_id"], task.get("spec_json")
        )
        if current != json.loads(task["scope_json"]):
            raise ValueError("task snapshot unavailable or changed")
        owner = _json([self.actor, "task", reference["task_id"], generation])
        receipt = conn.execute(
            "SELECT receipt_json FROM fluid_evidence_receipts WHERE owner=? AND run_id=?",
            (owner, reference["run_id"]),
        ).fetchone()
        if not receipt:
            raise ValueError("evidence unavailable")
        content = json.loads(receipt[0])
        occurrence = next(
            (
                item
                for item in content["occurrences"]
                if all(item.get(k) == reference[k] for k in keys[2:])
            ),
            None,
        )
        if occurrence is None:
            raise ValueError("evidence unavailable")
        rows = conn.execute(
            "SELECT f.text FROM chunks_fts f JOIN artifacts a ON a.id=f.artifact_id "
            "WHERE f.chunk_id=? AND f.artifact_id=? AND f.source_id=? "
            "AND a.relative_path=? AND a.sha256=?",
            (
                reference["chunk_id"],
                reference["document_id"],
                reference["source"],
                reference["path"],
                reference["sha256"],
            ),
        ).fetchall()
        if (
            not rows
            or hashlib.sha256(rows[0]["text"].encode()).hexdigest() != reference["chunk_sha256"]
        ):
            raise ValueError("evidence unavailable")

    def _visible(self, conn, board):
        visible = deepcopy(board)
        cards = []
        for card in visible["cards"]:
            if "evidence" in card:
                try:
                    self._evidence(conn, card["evidence"])
                except ValueError:
                    continue
            cards.append(card)
        visible["cards"] = cards
        ids = {card["id"] for card in cards}
        visible["selected"] = [ident for ident in visible["selected"] if ident in ids]
        visible["edges"] = [
            edge for edge in visible["edges"] if edge["from_id"] in ids and edge["to_id"] in ids
        ]
        return visible

    def _board(self, conn, board_id):
        row = conn.execute(
            "SELECT revision,snapshot FROM fluid_boards WHERE owner=? AND id=?",
            (self.actor, board_id),
        ).fetchone()
        if not row:
            raise ValueError("board unavailable")
        board = json.loads(row[1])
        board["revision"] = row[0]
        self._check(conn, board)
        return board

    def create_board(self, board_id):
        board_id = _name(board_id)
        board = {"id": board_id, "revision": 0, "cards": [], "edges": [], "selected": []}
        with self.state.backend.conn as conn:
            metadata.lock(conn)
            if conn.execute(
                "SELECT 1 FROM fluid_boards WHERE owner=? AND id=?", (self.actor, board_id)
            ).fetchone():
                raise ValueError("board already exists")
            conn.execute(
                "INSERT INTO fluid_boards(owner,id,revision,snapshot) VALUES(?,?,?,?)",
                (self.actor, board_id, 0, _json(board)),
            )
            conn.execute(
                "INSERT INTO fluid_board_revisions(owner,board_id,revision,snapshot) "
                "VALUES(?,?,?,?)",
                (self.actor, board_id, 0, _json(board)),
            )
        return board

    def list_boards(self):
        with self.state.backend.conn as conn:
            metadata.lock(conn)
            rows = conn.execute(
                "SELECT id FROM fluid_boards WHERE owner=? ORDER BY id", (self.actor,)
            ).fetchall()
            return {"boards": [self._visible(conn, self._board(conn, row[0])) for row in rows]}

    def get_board(self, board_id):
        with self.state.backend.conn as conn:
            metadata.lock(conn)
            board = self._visible(conn, self._board(conn, _name(board_id)))
            undo_stack, redo_stack = fluid_canvas_extras.load_cursor(conn, self.actor, board["id"])
            board["can_undo"] = bool(undo_stack)
            board["can_redo"] = bool(redo_stack)
            board["undo_operation_id"] = undo_stack[-1] if undo_stack else None
            board["redo_operation_id"] = redo_stack[-1] if redo_stack else None
            return board

    def list_proposals(self, board_id):
        with self.state.backend.conn as conn:
            metadata.lock(conn)
            self._board(conn, _name(board_id))
            return {"proposals": fluid_canvas_extras.list_proposals(conn, self.actor, board_id)}

    def propose(self, board_id, proposer, summary, actions):
        with self.state.backend.conn as conn:
            metadata.lock(conn)
            self._board(conn, _name(board_id))
            return fluid_canvas_extras.create_proposal(
                conn, self.actor, board_id, str(proposer or "agent"), summary, actions
            )

    def resolve_proposal(self, board_id, proposal_id, accept):
        with self.state.backend.conn as conn:
            metadata.lock(conn)
            board = self._board(conn, _name(board_id))
            row = conn.execute(
                "SELECT actions_json, status FROM fluid_board_proposals "
                "WHERE owner=? AND board_id=? AND proposal_id=?",
                (self.actor, board_id, _name(proposal_id)),
            ).fetchone()
            if not row or row[1] != "pending":
                raise ValueError("proposal unavailable or already resolved")
            if not accept:
                conn.execute(
                    "UPDATE fluid_board_proposals SET status='dismissed' "
                    "WHERE owner=? AND board_id=? AND proposal_id=?",
                    (self.actor, board_id, proposal_id),
                )
                return {
                    "proposal_id": proposal_id,
                    "status": "dismissed",
                    "board": self._visible(conn, board),
                }
            actions = json.loads(row[0])
            for action in actions:
                self._change(conn, board, action)
            self._check(conn, board)
            board["revision"] += 1
            op_id = f"proposal-{proposal_id}"
            before = self._board(conn, board_id)
            conn.execute(
                "UPDATE fluid_boards SET revision=?,snapshot=? WHERE owner=? AND id=?",
                (board["revision"], _json(board), self.actor, board_id),
            )
            conn.execute(
                "INSERT INTO fluid_board_revisions(owner,board_id,revision,snapshot) "
                "VALUES(?,?,?,?)",
                (self.actor, board_id, board["revision"], _json(board)),
            )
            conn.execute(
                "INSERT INTO fluid_board_operations(owner,board_id,operation_id,request,"
                "before_snapshot,result_revision) VALUES(?,?,?,?,?,?)",
                (
                    self.actor,
                    board_id,
                    op_id,
                    _json({"proposal_id": proposal_id}),
                    _json(before),
                    board["revision"],
                ),
            )
            fluid_canvas_extras.record_operation(conn, self.actor, board_id, op_id, "proposal")
            conn.execute(
                "UPDATE fluid_board_proposals SET status='accepted' "
                "WHERE owner=? AND board_id=? AND proposal_id=?",
                (self.actor, board_id, proposal_id),
            )
            return {
                "proposal_id": proposal_id,
                "status": "accepted",
                "board": self._visible(conn, board),
            }

    def operate(self, board_id, expected_revision, operation_id, action):
        _name(board_id)
        _name(operation_id)
        if isinstance(expected_revision, bool) or not isinstance(expected_revision, int):
            raise ValueError("expected revision required")
        if not isinstance(action, dict):
            raise ValueError("action required")
        request = _json({"expected_revision": expected_revision, "action": action})
        with self.state.backend.conn as conn:
            metadata.lock(conn)
            board = self._board(conn, board_id)
            old = conn.execute(
                "SELECT request,result_revision FROM fluid_board_operations WHERE "
                "owner=? AND board_id=? AND operation_id=?",
                (self.actor, board_id, operation_id),
            ).fetchone()
            if old:
                if old[0] != request:
                    raise ValueError("operation id reused")
                row = conn.execute(
                    "SELECT snapshot FROM fluid_board_revisions WHERE owner=? "
                    "AND board_id=? AND revision=?",
                    (self.actor, board_id, old[1]),
                ).fetchone()
                result = json.loads(row[0])
                self._check(conn, result)
                return {**self._visible(conn, result), "operation_id": operation_id}
            if board["revision"] != expected_revision:
                raise ValueError("revision conflict")
            before = deepcopy(board)
            self._change(conn, board, action)
            self._check(conn, board)
            if board == before:
                raise ValueError("operation has no changes")
            board["revision"] += 1
            conn.execute(
                "UPDATE fluid_boards SET revision=?,snapshot=? WHERE owner=? AND id=?",
                (board["revision"], _json(board), self.actor, board_id),
            )
            conn.execute(
                "INSERT INTO fluid_board_revisions(owner,board_id,revision,snapshot) "
                "VALUES(?,?,?,?)",
                (self.actor, board_id, board["revision"], _json(board)),
            )
            conn.execute(
                "INSERT INTO fluid_board_operations(owner,board_id,operation_id,request,"
                "before_snapshot,result_revision) "
                "VALUES(?,?,?,?,?,?)",
                (self.actor, board_id, operation_id, request, _json(before), board["revision"]),
            )
            kind = action.get("type")
            if kind == "undo":
                fluid_canvas_extras.record_undo_cursor(
                    conn, self.actor, board_id, str(action.get("target_operation_id") or "")
                )
            elif kind != "redo":
                fluid_canvas_extras.record_operation(
                    conn, self.actor, board_id, operation_id, str(kind or "")
                )
            out = {**self._visible(conn, board), "operation_id": operation_id}
            undo_stack, redo_stack = fluid_canvas_extras.load_cursor(conn, self.actor, board_id)
            out["can_undo"] = bool(undo_stack)
            out["can_redo"] = bool(redo_stack)
            out["undo_operation_id"] = undo_stack[-1] if undo_stack else None
            out["redo_operation_id"] = redo_stack[-1] if redo_stack else None
            return out

    def _change(self, conn, board, action):
        kind = action.get("type")
        cards = {c["id"]: c for c in board["cards"]}
        edges = {e["id"]: e for e in board["edges"]}
        if kind == "redo":
            fluid_canvas_extras.apply_redo(
                conn, self.actor, board, action.get("target_operation_id")
            )
            return
        if kind == "undo":
            undo_stack, _ = fluid_canvas_extras.load_cursor(conn, self.actor, board["id"])
            target = _name(
                action.get("target_operation_id") or (undo_stack[-1] if undo_stack else None)
            )
            row = conn.execute(
                "SELECT before_snapshot,result_revision FROM fluid_board_operations "
                "WHERE owner=? AND board_id=? AND operation_id=?",
                (self.actor, board["id"], target),
            ).fetchone()
            if not row:
                raise ValueError("undo operation unavailable")
            saved = json.loads(row[0])
            board.update({k: saved[k] for k in ("cards", "edges", "selected")})
            return
        if kind == "select":
            ids = action.get("ids")
            if (
                not isinstance(ids, list)
                or any(not isinstance(i, str) for i in ids)
                or len(ids) != len(set(ids))
                or any(i not in cards for i in ids)
            ):
                raise ValueError("invalid selection")
            board["selected"] = ids
            return
        ident = _name(action.get("id"))
        if kind == "add_card":
            if ident in cards or len(cards) >= MAX_CARDS:
                raise ValueError("card unavailable or limit reached")
            comp, kb, evidence, assertion = (
                action.get("composition_id"),
                action.get("knowledge_base"),
                action.get("evidence"),
                action.get("assertion"),
            )
            if sum(bool(v) for v in (comp, kb, evidence, assertion)) != 1:
                raise ValueError("card needs exactly one input")
            x, y = _position(action)
            card = {"id": ident, "x": x, "y": y}
            if evidence:
                self._evidence(conn, evidence)
                card["evidence"] = deepcopy(evidence)
            elif assertion:
                card["assertion"] = fluid_canvas_extras.build_assertion(action)
            else:
                card["composition_id" if comp else "knowledge_base"] = _name(comp or kb)
            board["cards"].append(card)
        elif kind == "move_card":
            if ident not in cards:
                raise ValueError("card unavailable")
            cards[ident]["x"], cards[ident]["y"] = _position(action)
        elif kind == "remove_card":
            if ident not in cards:
                raise ValueError("card unavailable")
            board["cards"] = [c for c in board["cards"] if c["id"] != ident]
            board["edges"] = [e for e in board["edges"] if ident not in (e["from_id"], e["to_id"])]
            board["selected"] = [i for i in board["selected"] if i != ident]
        elif kind == "add_edge":
            a, b, label = action.get("from_id"), action.get("to_id"), action.get("label", "")
            relation = str(action.get("relation") or "relates_to").strip().lower()
            if relation not in fluid_canvas_extras.EDGE_RELATIONS:
                relation = "relates_to"
            if (
                ident in edges
                or len(edges) >= MAX_EDGES
                or a not in cards
                or b not in cards
                or a == b
            ):
                raise ValueError("edge unavailable or invalid")
            if not isinstance(label, str) or len(label) > 256:
                raise ValueError("invalid edge label")
            board["edges"].append(
                {
                    "id": ident,
                    "from_id": a,
                    "to_id": b,
                    "label": label or relation,
                    "relation": relation,
                    "attributed_to": self.actor,
                }
            )
        elif kind == "remove_edge":
            if ident not in edges:
                raise ValueError("edge unavailable")
            board["edges"] = [e for e in board["edges"] if e["id"] != ident]
        else:
            raise ValueError("unknown action")


def _position(action):
    x, y = action.get("x"), action.get("y")
    if any(
        isinstance(v, bool)
        or not isinstance(v, (int, float))
        or not math.isfinite(v)
        or abs(v) > 100000
        for v in (x, y)
    ):
        raise ValueError("invalid position")
    return x, y


def _scope(fluid, actor, conn, composition_id, spec_json=None):
    heads = fluid._heads(conn, actor)
    if spec_json:
        expression = json.loads(spec_json)["expression"]
        return {"revision": 1, **fluid._resolve(actor, heads, {composition_id: expression}, None)}
    if composition_id not in heads:
        raise ValueError("composition unavailable")
    return {
        "revision": heads[composition_id][0],
        **fluid._resolve(actor, heads, {composition_id: heads[composition_id][1]}, None),
    }


def _items(composition_ids, knowledge_bases):
    if not isinstance(composition_ids, list) or not isinstance(knowledge_bases, list):
        raise ValueError("task inputs must be lists")
    items = [{"type": "ref", "id": _name(value)} for value in composition_ids] + [
        {"type": "leaf", "kb": _name(value)} for value in knowledge_bases
    ]
    if not items or len(items) > 50:
        raise ValueError("task requires between 1 and 50 inputs")
    if len({_json(item) for item in items}) != len(items):
        raise ValueError("duplicate task input")
    return items


def _task_spec(row):
    if row.get("spec_json"):
        return json.loads(row["spec_json"])["expression"]
    return {"type": "ref", "id": row["composition_id"]}


def _task_size(scope, key):
    if len(scope["documents"][key]) > 5000 or len(_json(scope).encode()) > 8000000:
        raise ValueError("task snapshot exceeds limit")


def _task_public(row):
    return {
        "id": row["id"],
        "composition_id": row["composition_id"],
        "generation": row["generation"],
        "status": row["status"],
        "created_at": row["created_at"],
        "expires_at": row["expires_at"],
        "server_now": _clock().isoformat(),
    }


def _live(row, generation=None):
    if (
        not row
        or row["status"] != "active"
        or datetime.fromisoformat(row["expires_at"]) <= _clock()
    ):
        raise ValueError("task unavailable or expired")
    if generation is not None and (
        isinstance(generation, bool)
        or not isinstance(generation, int)
        or row["generation"] != generation
    ):
        raise ValueError("task generation conflict")
    return row


def _required_generation(value):
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError("task generation required")


class Tasks:
    def __init__(self, fluid, actor):
        self.fluid, self.actor, self.state = fluid, fluid._actor(actor), fluid.state
        storage.initialize(self.state)
        evidence_storage.initialize(self.state)

    def _row(self, conn, task_id, generation=None):
        row = conn.execute(
            "SELECT id,composition_id,generation,status,created_at,expires_at,"
            "scope_json,spec_json "
            "FROM fluid_tasks WHERE owner=? AND id=?",
            (self.actor, task_id),
        ).fetchone()
        row = _live(dict(row) if row else None, generation)
        if _scope(
            self.fluid, self.actor, conn, row["composition_id"], row.get("spec_json")
        ) != json.loads(row["scope_json"]):
            raise ValueError("task snapshot unavailable or changed")
        return row

    def create(
        self,
        task_id,
        composition_id=None,
        ttl_seconds=120,
        composition_ids=None,
        knowledge_bases=None,
    ):
        _name(task_id)
        ttl_seconds = _ttl(ttl_seconds)
        compositions = list(composition_ids or [])
        if composition_id:
            compositions.insert(0, _name(composition_id))
        items = _items(compositions, list(knowledge_bases or []))
        single = len(items) == 1 and items[0]["type"] == "ref"
        key = items[0]["id"] if single else "task:" + task_id
        spec_json = None if single else _json({"expression": {"type": "union", "items": items}})
        with self.state.backend.conn as conn:
            metadata.lock(conn)
            if conn.execute(
                "SELECT 1 FROM fluid_tasks WHERE owner=? AND id=?", (self.actor, task_id)
            ).fetchone():
                raise ValueError("task id already exists")
            scope = _scope(self.fluid, self.actor, conn, key, spec_json)
            _task_size(scope, key)
            now = _clock()
            row = {
                "id": task_id,
                "composition_id": key,
                "generation": 1,
                "status": "active",
                "created_at": now.isoformat(),
                "expires_at": (now + timedelta(seconds=ttl_seconds)).isoformat(),
                "scope_json": _json(scope),
                "spec_json": spec_json,
            }
            conn.execute(
                "INSERT INTO fluid_tasks(owner,id,composition_id,generation,status,"
                "created_at,expires_at,scope_json,spec_json) "
                "VALUES(?,?,?,?,?,?,?,?,?)",
                (
                    self.actor,
                    row["id"],
                    row["composition_id"],
                    row["generation"],
                    row["status"],
                    row["created_at"],
                    row["expires_at"],
                    row["scope_json"],
                    row["spec_json"],
                ),
            )
            return _task_public(row)

    def get(self, task_id, generation=None):
        with self.state.backend.conn as conn:
            metadata.lock(conn)
            return _task_public(self._row(conn, _name(task_id), generation))

    def extend(
        self,
        task_id,
        expected_generation,
        ttl_seconds,
        add_composition_ids=None,
        add_knowledge_bases=None,
    ):
        _required_generation(expected_generation)
        ttl_seconds = _ttl(ttl_seconds)
        additions = []
        if add_composition_ids or add_knowledge_bases:
            additions = _items(list(add_composition_ids or []), list(add_knowledge_bases or []))
        with self.state.backend.conn as conn:
            metadata.lock(conn)
            row = self._row(conn, _name(task_id), expected_generation)
            if additions:
                previous = _task_spec(row)
                items = list(previous["items"]) if previous.get("type") == "union" else [previous]
                items += additions
                if len(items) > 50 or len({_json(item) for item in items}) != len(items):
                    raise ValueError("duplicate input or task input limit reached")
                row["composition_id"] = "task:" + task_id
                row["spec_json"] = _json({"expression": {"type": "union", "items": items}})
                scope = _scope(
                    self.fluid, self.actor, conn, row["composition_id"], row["spec_json"]
                )
                _task_size(scope, row["composition_id"])
                row["scope_json"] = _json(scope)
            old_subject = _json([self.actor, "task", task_id, row["generation"]])
            conn.execute("DELETE FROM fluid_evidence_versions WHERE owner=?", (old_subject,))
            conn.execute("DELETE FROM fluid_evidence_receipts WHERE owner=?", (old_subject,))
            conn.execute(
                "DELETE FROM fluid_task_promotions WHERE owner=? AND task_id=?",
                (self.actor, task_id),
            )
            row["generation"] += 1
            row["expires_at"] = (_clock() + timedelta(seconds=ttl_seconds)).isoformat()
            conn.execute(
                "UPDATE fluid_tasks SET composition_id=?,generation=?,expires_at=?,"
                "scope_json=?,spec_json=? "
                "WHERE owner=? AND id=?",
                (
                    row["composition_id"],
                    row["generation"],
                    row["expires_at"],
                    row["scope_json"],
                    row.get("spec_json"),
                    self.actor,
                    task_id,
                ),
            )
            return _task_public(row)

    def end(self, task_id, expected_generation):
        _required_generation(expected_generation)
        with self.state.backend.conn as conn:
            metadata.lock(conn)
            # Ending remains possible after access to an input was revoked.
            found = conn.execute(
                "SELECT id,composition_id,generation,status,created_at,expires_at,"
                "scope_json,spec_json "
                "FROM fluid_tasks WHERE owner=? AND id=?",
                (self.actor, _name(task_id)),
            ).fetchone()
            row = _live(dict(found) if found else None, expected_generation)
            old_subject = _json([self.actor, "task", task_id, row["generation"]])
            conn.execute("DELETE FROM fluid_evidence_versions WHERE owner=?", (old_subject,))
            conn.execute("DELETE FROM fluid_evidence_receipts WHERE owner=?", (old_subject,))
            conn.execute(
                "DELETE FROM fluid_task_promotions WHERE owner=? AND task_id=?",
                (self.actor, task_id),
            )
            row["status"] = "ended"
            row["generation"] += 1
            conn.execute(
                "UPDATE fluid_tasks SET generation=?,status='ended',scope_json='{}',spec_json=NULL "
                "WHERE owner=? AND id=?",
                (row["generation"], self.actor, task_id),
            )
            return _task_public(row)

    def _view(self, task_id, generation):
        _required_generation(generation)
        task = self.get(task_id, generation)
        return TaskView(self, task_id, generation, task["composition_id"])

    def search(self, task_id, generation, query, limit=10, idempotency_key=None):
        view = self._view(task_id, generation)
        result = fluid_search.search(
            view, view.subject, view.composition_id, query, limit, idempotency_key=idempotency_key
        )
        self.get(task_id, generation)
        return {**result, "task_id": task_id, "generation": generation}

    def ask(self, task_id, generation, question, limit=3, idempotency_key=None):
        view = self._view(task_id, generation)
        result = fluid_ask.ask(
            view,
            view.subject,
            view.composition_id,
            question,
            limit,
            idempotency_key=idempotency_key,
        )
        self.get(task_id, generation)
        return {**result, "task_id": task_id, "generation": generation}

    def preview_promotion(self, task_id, generation, promotion_id, target_id):
        """Review creation of a new private composition from a live task."""
        _required_generation(generation)
        _name(promotion_id)
        _name(target_id)
        with self.state.backend.conn as conn:
            metadata.lock(conn)
            task = self._row(conn, _name(task_id), generation)
            heads = self.fluid._heads(conn, self.actor)
            previous = conn.execute(
                "SELECT generation,target_id,expression,preview_token,operation_id,applied "
                "FROM fluid_task_promotions WHERE owner=? AND task_id=? AND promotion_id=?",
                (self.actor, task_id, promotion_id),
            ).fetchone()
            if previous:
                if previous[0] != generation or previous[1] != target_id:
                    raise ValueError("promotion id reused")
                if previous[5]:
                    raise ValueError("promotion already applied")
            if target_id in heads:
                raise ValueError("promotion target already exists")
            expression = _task_spec(task)
            proposed = self.fluid._resolve(self.actor, heads, {target_id: expression}, None)
            task_scope = json.loads(task["scope_json"])
            if proposed["documents"][target_id] != task_scope["documents"][task["composition_id"]]:
                raise ValueError("promotion scope changed")
            token = hashlib.sha256(
                _json(
                    {
                        "task_id": task_id,
                        "generation": generation,
                        "target_id": target_id,
                        "expression": expression,
                        "proposed": proposed,
                    }
                ).encode()
            ).hexdigest()
            if previous:
                if previous[2] != _json(expression) or previous[3] != token:
                    raise ValueError("promotion preview stale")
                operation_id = previous[4]
            else:
                operation_id = uuid.uuid4().hex
                conn.execute(
                    "INSERT INTO fluid_task_promotions(owner,task_id,promotion_id,generation,"
                    "target_id,expression,preview_token,operation_id) "
                    "VALUES(?,?,?,?,?,?,?,?)",
                    (
                        self.actor,
                        task_id,
                        promotion_id,
                        generation,
                        target_id,
                        _json(expression),
                        token,
                        operation_id,
                    ),
                )
            return {
                "task_id": task_id,
                "generation": generation,
                "promotion_id": promotion_id,
                "target_id": target_id,
                "preview_token": token,
                "eligible_documents": len(proposed["documents"][target_id]),
                "expression": expression,
                "documents": proposed["documents"][target_id],
                "operation_id": operation_id,
                "status": "preview",
            }

    def apply_promotion(self, task_id, generation, promotion_id, preview_token):
        """Apply only a still-live, unchanged, explicitly previewed promotion."""
        _required_generation(generation)
        with self.state.backend.conn as conn:
            metadata.lock(conn)
            task = self._row(conn, _name(task_id), generation)
            row = conn.execute(
                "SELECT generation,target_id,expression,preview_token,operation_id,applied "
                "FROM fluid_task_promotions WHERE owner=? AND task_id=? AND promotion_id=?",
                (self.actor, task_id, _name(promotion_id)),
            ).fetchone()
            if not row or row[0] != generation or not preview_token or row[3] != preview_token:
                raise ValueError("promotion preview unavailable")
            target, expression, operation_id = row[1], json.loads(row[2]), row[4]
            heads = self.fluid._heads(conn, self.actor)
            if row[5]:
                if target not in heads or heads[target][0] != 1 or heads[target][1] != expression:
                    raise ValueError("promoted composition changed")
                self.fluid._resolve(self.actor, heads, {target: expression}, None)
                return {"operation_id": operation_id, "target_id": target, "revision": 1}
            if target in heads or expression != _task_spec(task):
                raise ValueError("promotion target or task changed")
            proposed = self.fluid._resolve(self.actor, heads, {target: expression}, None)
            token = hashlib.sha256(
                _json(
                    {
                        "task_id": task_id,
                        "generation": generation,
                        "target_id": target,
                        "expression": expression,
                        "proposed": proposed,
                    }
                ).encode()
            ).hexdigest()
            if token != preview_token:
                raise ValueError("promotion preview stale")
            key = "task-promotion:" + operation_id
            request = {"changes": {target: expression}, "bounds": None}
            conn.execute(
                "INSERT INTO fluid_heads(owner,id,revision,expression) VALUES(?,?,?,?)",
                (self.actor, target, 1, _json(expression)),
            )
            conn.execute(
                "INSERT INTO fluid_operations(id,owner,idem,request,expected,before_json,"
                "preview,applied) "
                "VALUES(?,?,?,?,?,?,?,1)",
                (
                    operation_id,
                    self.actor,
                    key,
                    _json(request),
                    _json({target: 0}),
                    _json({target: None}),
                    preview_token,
                ),
            )
            conn.execute(
                "UPDATE fluid_task_promotions SET applied=1 WHERE owner=? "
                "AND task_id=? AND promotion_id=?",
                (self.actor, task_id, promotion_id),
            )
            return {"operation_id": operation_id, "target_id": target, "revision": 1}

    def list_history(self, task_id, generation, limit=25):
        view = self._view(task_id, generation)
        result = fluid_evidence.list_history(view, view.subject, limit)
        self.get(task_id, generation)
        return result

    def history(self, task_id, generation, run_id, *, replay=False):
        view = self._view(task_id, generation)
        result = (fluid_evidence.replay if replay else fluid_evidence.history)(
            view, view.subject, run_id
        )
        self.get(task_id, generation)
        return result

    def compare_history(self, task_id, generation, left_run_id, right_run_id):
        view = self._view(task_id, generation)
        result = fluid_evidence.compare(view, view.subject, left_run_id, right_run_id)
        self.get(task_id, generation)
        return result

    def receipt(self, task_id, generation, run_id):
        view = self._view(task_id, generation)
        result = fluid_evidence.get(view, view.subject, run_id)
        self.get(task_id, generation)
        return result


class TaskView:
    """Search adapter whose identity, scope and receipt owner are task-bound."""

    def __init__(self, tasks, task_id, generation, composition_id):
        self.tasks, self.state = tasks, tasks.state
        self.task_id, self.generation, self.composition_id = task_id, generation, composition_id
        self.subject = _json([tasks.actor, "task", task_id, generation])

    def check_retention_transaction(self, conn):
        # Serialize receipt creation with task end, extension and expiry cleanup.
        self.tasks._row(conn, self.task_id, self.generation)

    def authorize_retention(self, actor, kb, source, document_id, path, text):
        if actor != self.subject or not callable(self.tasks.fluid.authorize_retention):
            return False
        self.tasks.get(self.task_id, self.generation)
        return self.tasks.fluid.authorize_retention(
            self.tasks.actor, kb, source, document_id, path, text
        )

    def retention_deadline(self):
        return datetime.fromisoformat(self.tasks.get(self.task_id, self.generation)["expires_at"])

    def explain(self, actor, composition_id, bounds=None):
        if actor != self.subject or composition_id != self.composition_id:
            raise ValueError("task unavailable")
        with self.state.backend.conn as conn:
            metadata.lock(conn)
            row = self.tasks._row(conn, self.task_id, self.generation)
            result = json.loads(row["scope_json"])
            if bounds is not None:
                allowed = {tuple(v) for v in bounds}
                result["documents"][composition_id] = [
                    d
                    for d in result["documents"][composition_id]
                    if (d["origin"], d["id"]) in allowed
                ]
            return result
