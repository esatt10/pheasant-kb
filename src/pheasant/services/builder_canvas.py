"""Versioned Builder layouts. Canvas membership never grants document access."""

import json
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from pheasant.persistence import fluid as storage

Key = Annotated[str, Field(min_length=1, max_length=8192)]
Coord = Annotated[float, Field(ge=-1000000, le=1000000, allow_inf_nan=False)]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Point(Strict):
    x: Coord
    y: Coord


class File(Strict):
    origin: Key
    id: Key
    source: Key
    path: Key


class Group(Strict):
    uid: Key
    name: Key
    kind: Literal["drawn", "manual", "shallow", "deep", "parent"]
    query: str = Field(max_length=2048)
    scope: str = Field(max_length=2048)
    members: list[File] = Field(max_length=1000)


class KbSelector(Strict):
    type: Literal["kb"]
    kb: Key


class SourceSelector(Strict):
    type: Literal["source"]
    kb: Key
    source: Key


class FolderSelector(SourceSelector):
    type: Literal["folder"]
    folder: Key


class TaxonomySelector(Strict):
    type: Literal["taxonomy"]
    kb: Key
    path: list[Key] = Field(min_length=1, max_length=64)


class FileSelector(Strict):
    type: Literal["files"]
    files: list[File] = Field(min_length=1, max_length=1000)


class SelectionRule(Strict):
    include: bool
    selector: KbSelector | SourceSelector | FolderSelector | TaxonomySelector | FileSelector


class Layout(Strict):
    positions: dict[Key, Point] = Field(default_factory=dict, max_length=5000)
    target: Point | None = None
    pinned: bool = False
    right: bool = False
    mode: Literal["Folders", "Taxonomy"] = "Folders"
    expanded: list[Key] = Field(default_factory=list, max_length=5000)
    hidden: list[Key] = Field(default_factory=list, max_length=5000)
    name: str = Field(default="", max_length=128)
    files: list[File] = Field(default_factory=list, max_length=5000)
    explicit: list[File] | None = Field(default=None, max_length=5000)
    groups: list[Group] = Field(default_factory=list, max_length=100)
    rules: list[SelectionRule] = Field(default_factory=list, max_length=100)


def _authorized(service, actor, layout):
    # A later ACL change can withdraw a draft input without removing the layout.
    members = (
        layout["files"]
        + (layout["explicit"] or [])
        + [m for g in layout["groups"] for m in g["members"]]
    )
    rule_files = [
        m
        for r in layout["rules"]
        if r["selector"]["type"] == "files"
        for m in r["selector"]["files"]
    ]
    origins = (
        {m["origin"] for m in members}
        | {
            rule["selector"]["kb"]
            for rule in layout["rules"]
            if rule["selector"]["type"] != "files"
        }
        | {m["origin"] for m in rule_files}
    )
    unique_members = {(m["origin"], m["id"], m["source"], m["path"]) for m in members + rule_files}
    if len(origins) > 50 or len(unique_members) > 6000:
        raise ValueError("canvas selection too large")
    allowed = set()
    for origin in origins:
        if service.authorize_kb(actor, origin):
            allowed.update(
                (origin, d["id"], d["source"], d["path"]) for d in service.documents(actor, origin)
            )

    def readable(files):
        return [f for f in files if (f["origin"], f["id"], f["source"], f["path"]) in allowed]

    layout["files"] = readable(layout["files"])
    if layout["explicit"] is not None:
        layout["explicit"] = readable(layout["explicit"])
    for group in layout["groups"]:
        group["members"] = readable(group["members"])
    layout["groups"] = [g for g in layout["groups"] if g["members"]]
    for rule in layout["rules"]:
        selector = rule["selector"]
        if selector["type"] == "files":
            selector["files"] = readable(selector["files"])
    layout["rules"] = [
        r
        for r in layout["rules"]
        if (
            bool(r["selector"]["files"])
            if r["selector"]["type"] == "files"
            else service.authorize_kb(actor, r["selector"]["kb"])
        )
    ]
    return layout


def canvas(service, actor, kind, kb, layout=None, expected=None):
    if kind not in ("kb", "built", "catalog") or not isinstance(kb, str) or not kb or len(kb) > 256:
        raise ValueError("invalid canvas")
    if kind == "kb":
        if not service.authorize_kb(actor, kb):
            raise ValueError("knowledge base unavailable")
    elif kind == "built":
        service.explain(actor, kb)
    elif kb != "catalog":
        raise ValueError("invalid canvas")
    if layout is not None:
        if type(expected) is not int or expected < 0:
            raise ValueError("canvas revision required")
        try:
            data = Layout.model_validate(layout).model_dump()
        except ValidationError as exc:
            raise ValueError("invalid canvas layout") from exc
        encoded = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
        if len(encoded.encode()) > 2_000_000:
            raise ValueError("canvas too large")
        if _authorized(service, actor, data) != json.loads(encoded):
            raise ValueError("canvas files changed; reload before saving")
    with service.state.backend.conn as conn:
        storage.lock(conn)
        row = conn.execute(
            "SELECT revision, layout FROM builder_canvases WHERE owner=? AND kind=? AND kb=?",
            (actor, kind, kb),
        ).fetchone()
        revision = int(row[0]) if row else 0
        if layout is not None:
            if revision != expected:
                raise ValueError("Canvas changed in another tab. Reload before saving.")
            conn.execute(
                "INSERT INTO builder_canvases(owner,kind,kb,revision,layout) VALUES(?,?,?,?,?) "
                "ON CONFLICT(owner,kind,kb) DO UPDATE SET revision=excluded.revision, "
                "layout=excluded.layout",
                (actor, kind, kb, revision + 1, encoded),
            )
            return {"revision": revision + 1}
    return {
        "revision": revision,
        "layout": _authorized(service, actor, Layout.model_validate_json(row[1]).model_dump())
        if row
        else None,
    }
