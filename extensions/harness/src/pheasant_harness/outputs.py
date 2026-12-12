"""What a run made, and where it went: one answer for HTTP, MCP and the run view.

Before this, a run's deliverable reached a person as one link ("Open saved
artifact") and an agent as an opaque ``downstream_id``. Neither said which
folder the files were saved to, what the files were, or how to open the
folder where it was indexed. This module reads the facts the run already
holds (its effects, its journal, its candidates) and the saved artifact row,
and returns each deliverable with its destination, full folder path and file
tree. It writes nothing.

Four kinds of deliverable:

* ``artifact`` -- kept in the region's ``artifacts`` source: title, folder,
  files (path, bytes, type) and the two places it opens (the Artifacts page,
  and the folder in the taxonomy view);
* ``file`` -- written under the delivery root on the exports volume: its
  absolute path, which no screen shows otherwise;
* ``connection`` -- committed through a connected account: the target, the
  commit and, when one was opened, the pull request;
* ``record`` -- kept with the run (an answer, a test sink).

A run that has a verified candidate but has not delivered it yet gets a
``draft`` entry: the same file tree, marked ``saved: false``, so what will be
saved is visible before it is.
"""

from __future__ import annotations

import json
from pathlib import PurePosixPath
from typing import Any

from pheasant_harness.generated_files import unpack

ARTIFACTS_SOURCE = "artifacts"

#: Effects whose outcome is not known yet, or not yet attempted.
_PENDING = {"intended", "dispatched", "uncertain", "awaiting_approval"}


def session_for(title: str, operation_id: str) -> str:
    """The saved folder's session segment: the run's title, then a short id.

    Core files an artifact under ``<day>/<person>/<session>/``, and the
    session used to be the operation id (``op_3fa1...``), a folder name nobody
    could recognise. It is now ``<title slug>--<12 hex of the operation>``,
    40 characters at most (core truncates there), and reconciliation still
    finds it by the operation (``matches_session``).
    """

    from pheasant.services.artifact_render import slug

    return f"{slug(title)[:26]}--{_short(operation_id)}"


def _short(operation_id: str) -> str:
    return str(operation_id).removeprefix("op_")[:12]


def matches_session(session_id: str | None, operation_id: str) -> bool:
    """Whether a saved artifact's session names this operation, old or new form."""

    if not session_id:
        return False
    return session_id == operation_id or session_id.endswith(f"--{_short(operation_id)}")


def tree(files: list[dict]) -> list[dict]:
    """Nested folders and files from flat ``path`` entries, folders first."""

    root: dict[str, Any] = {"children": {}}
    for file in files:
        parts = PurePosixPath(file["path"]).parts
        node = root
        for depth, part in enumerate(parts[:-1]):
            child = node["children"].setdefault(
                part,
                {
                    "name": part,
                    "type": "folder",
                    "path": "/".join(parts[: depth + 1]),
                    "children": {},
                },
            )
            node = child
        node["children"][parts[-1]] = {"name": parts[-1], "type": "file", **file}

    def flatten(node: dict) -> list[dict]:
        out = []
        for child in sorted(
            node["children"].values(), key=lambda c: (c["type"] != "folder", c["name"].lower())
        ):
            if child["type"] == "folder":
                children = flatten(child)
                out.append(
                    {
                        "name": child["name"],
                        "type": "folder",
                        "path": child["path"],
                        "files": _count(children),
                        "children": children,
                    }
                )
            else:
                out.append(child)
        return out

    return flatten(root)


def _count(nodes: list[dict]) -> int:
    return sum(n["files"] if n["type"] == "folder" else 1 for n in nodes)


def _file_entry(path: str, content: Any, *, media_type: str | None = None) -> dict:
    if isinstance(content, (bytes, bytearray)):
        size = len(content)
    else:
        size = len(str(content or "").encode("utf-8"))
    from pheasant.services import artifact_binary

    return {
        "path": path,
        "bytes": size,
        "media_type": media_type or artifact_binary.media_type(path) or _text_type(path),
    }


def _text_type(path: str) -> str:
    suffix = PurePosixPath(path).suffix.lower()
    return {
        ".md": "text/markdown",
        ".json": "application/json",
        ".csv": "text/csv",
        ".html": "text/html",
        ".svg": "image/svg+xml",
    }.get(suffix, "text/plain")


def _artifact(services: Any, effect: dict) -> dict:
    from pheasant.services import artifacts as artifact_service
    from pheasant.services.errors import ArtifactNotFound

    artifact_id = effect["downstream_id"]
    base = {
        "kind": "artifact",
        "operation_id": effect["operation_id"],
        "state": "saved",
        "saved": True,
        "artifact_id": artifact_id,
        "source": ARTIFACTS_SOURCE,
    }
    try:
        saved = artifact_service.get(services, artifact_id)
    except ArtifactNotFound:
        return {
            **base,
            "state": "removed",
            "title": effect.get("target") or "Harness result",
            "detail": "The saved artifact was removed or archived since the run delivered it.",
            "folder": None,
            "location": None,
            "files": [],
            "tree": [],
            "links": {},
        }
    payload = saved.get("payload") or {}
    folder = saved.get("folder") or payload.get("folder")
    files = []
    for item in payload.get("files") or []:
        name = str(item.get("name") or "")
        if not name:
            continue
        if "content_base64" in item:
            entry = {
                "path": name,
                "bytes": int(item.get("bytes") or 0),
                "media_type": item.get("media_type"),
                "binary": True,
            }
        else:
            entry = _file_entry(name, item.get("content"))
        if item.get("description"):
            entry["description"] = item["description"]
        if folder:
            entry["location"] = f"{folder}/{name}"
        files.append(entry)
    return {
        **base,
        "title": saved.get("title"),
        "artifact_kind": saved.get("kind"),
        "folder": folder,
        "location": f"{ARTIFACTS_SOURCE}/{folder}" if folder else None,
        "index_status": saved.get("index_status"),
        "publication_status": saved.get("publication_status"),
        "files": files,
        "tree": tree(files),
        "bytes": sum(f["bytes"] for f in files),
        "links": {
            "artifact": f"/artifacts?artifact={artifact_id}",
            "taxonomy": {"source": ARTIFACTS_SOURCE, "path": folder} if folder else None,
        },
    }


def _file(effect: dict) -> dict:
    from pathlib import Path

    path = effect.get("downstream_id") or ""
    exists = bool(path) and Path(path).is_file()
    name = PurePosixPath(effect.get("target") or path).name or "result"
    files = [{"path": name, "bytes": Path(path).stat().st_size, "location": path}] if exists else []
    return {
        "kind": "file",
        "operation_id": effect["operation_id"],
        "state": "saved" if exists else "missing",
        "saved": exists,
        "title": effect.get("target"),
        "folder": str(Path(path).parent) if path else None,
        "location": path or None,
        "detail": "Written under the delivery root on the exports volume.",
        "files": files,
        "tree": tree(files),
        "links": {},
    }


def _connection(effect: dict, receipt: dict) -> dict:
    target = effect.get("target") or ""
    return {
        "kind": "connection",
        "operation_id": effect["operation_id"],
        "state": "saved",
        "saved": True,
        "title": target,
        "location": effect.get("downstream_id"),
        "folder": None,
        "detail": "Committed through a connected account.",
        "commit": effect.get("downstream_id"),
        "pull_request": receipt.get("pull_request"),
        "files": [],
        "tree": [],
        "links": {"pull_request": receipt.get("pull_request")}
        if receipt.get("pull_request")
        else {},
    }


def _record(effect: dict) -> dict:
    return {
        "kind": "record",
        "operation_id": effect["operation_id"],
        "state": "saved",
        "saved": True,
        "title": "Result kept with the run",
        "location": None,
        "folder": None,
        "detail": "Kept with the run: read it on the run's page or with harness_get_artifact.",
        "files": [],
        "tree": [],
        "links": {},
    }


def draft_files(payload: bytes) -> tuple[str, list[dict]]:
    """A candidate's files before delivery: what the artifact adapter will save.

    Reads the payload the way ``ArtifactAdapter._content`` and
    ``generated_files.unpack`` will, so the draft tree is the saved tree.
    """

    text = payload.decode("utf-8", errors="replace")
    try:
        bundle = json.loads(text)
    except ValueError:
        bundle = None
    if isinstance(bundle, dict) and any(
        isinstance(v, dict) and "digest" in v for v in bundle.values()
    ):
        files: list[dict] = []
        for _key, part in sorted(bundle.items()):
            if isinstance(part, dict) and isinstance(part.get("files"), dict):
                for path, content in sorted(part["files"].items()):
                    if content is not None:
                        files.append(_file_entry(path, content))
        return ("files" if files else "report"), files
    try:
        report, found = unpack(text)
    except Exception:  # noqa: BLE001 - an unreadable bundle shows as the report alone
        report, found = text, []
    out = [_file_entry(f["name"], f["content"]) for f in found]
    if report.strip():
        out.insert(0, _file_entry("report.md", report))
    return "report", out


def _draft(harness: Any, run: dict, title: str | None) -> dict | None:
    candidates = (run.get("result") or {}).get("candidates") or {}
    if isinstance(candidates, str):
        candidates = {"primary": candidates}
    if not candidates:
        return None
    from pheasant_harness.coordinator import Coordinator

    try:
        payload = Coordinator(harness, llm=None)._payload(run, candidates)
    except Exception:  # noqa: BLE001 - a blob that is gone leaves no draft to show
        return None
    _kind, files = draft_files(payload)
    if not files:
        return None
    return {
        "kind": "draft",
        "operation_id": None,
        "state": "draft",
        "saved": False,
        "title": title or "Draft",
        "location": None,
        "folder": None,
        "detail": "Verified but not saved yet: these files are saved when the run delivers.",
        "files": files,
        "tree": tree(files),
        "bytes": sum(f["bytes"] for f in files),
        "links": {},
    }


def outputs(harness: Any, run: dict) -> dict:
    """Every deliverable a run made, with where it went and its files as a tree."""

    effects = [
        dict(r)
        for r in harness.state.rows(
            "SELECT operation_id, adapter, target, state, downstream_id, disposition, "
            "created_at FROM harness_effects WHERE run_id=? ORDER BY created_at",
            (run["id"],),
        )
    ]
    receipts: dict[str, dict] = {}
    for row in harness.state.rows(
        "SELECT data_json FROM harness_events WHERE run_id=? AND type='effect.committed'",
        (run["id"],),
    ):
        data = json.loads(row["data_json"])
        receipts[data.get("operation_id")] = data
    items: list[dict] = []
    for effect in effects:
        adapter, state = effect["adapter"], effect["state"]
        if state != "committed":
            items.append(
                {
                    "kind": adapter,
                    "operation_id": effect["operation_id"],
                    "state": "pending" if state in _PENDING else state,
                    "saved": False,
                    "title": effect.get("target") or adapter,
                    "location": None,
                    "folder": None,
                    "detail": effect.get("disposition"),
                    "files": [],
                    "tree": [],
                    "links": {},
                }
            )
        elif adapter == "artifact" and effect.get("downstream_id"):
            items.append(_artifact(harness.services, effect))
        elif adapter == "file":
            items.append(_file(effect))
        elif adapter == "connection":
            items.append(_connection(effect, receipts.get(effect["operation_id"]) or {}))
        else:
            items.append(_record(effect))
    if not any(i["saved"] and i["files"] for i in items):
        destination = (run.get("request") or {}).get("destination") or {}
        draft = _draft(harness, run, destination.get("target") or run["request"].get("question"))
        if draft:
            items.append(draft)
    return {
        "run_id": run["id"],
        "state": run["state"],
        "outputs": items,
        "summary": summary(items),
    }


def summary(items: list[dict]) -> dict:
    """The light form a status carries: counts and the first saved location."""

    saved = [i for i in items if i["saved"]]
    first = next((i for i in saved if i.get("location")), None)
    return {
        "deliverables": len(items),
        "saved": len(saved),
        "files": sum(len(i["files"]) for i in items),
        "location": first.get("location") if first else None,
        "links": first.get("links") if first else {},
    }
