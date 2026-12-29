from __future__ import annotations

import json
from typing import Any

from pheasant.services import artifact_binary
from pheasant.services import artifact_render as render
from pheasant.services.errors import InvalidRequest

INDEX_FILE = "README.md"
REPORT_FILE = "report.html"


def normalize_saved_files(
    files: list[dict[str, Any]] | None, max_bytes: int
) -> list[dict[str, Any]]:
    normalized = []
    for n, file in enumerate(files or [], 1):
        if not isinstance(file, dict):
            continue
        name = render.safe_name(str(file.get("name") or ""), f"file-{n}.txt")
        fields = {"name": name, "language": file.get("language")}
        if "content_base64" in file:
            fields.update(artifact_binary.normalize(name, file["content_base64"], max_bytes))
        else:
            fields["content"] = str(file.get("content") or "")
        if file.get("description"):
            fields["description"] = str(file["description"])[:500]
        normalized.append(fields)
    return normalized


def index_page(record: dict[str, Any]) -> str:
    payload = record.get("payload") or {}
    kind = render.KIND_LABELS.get(str(record.get("kind")), "Artifact")
    lines = [f"# {record.get('title')}", ""]
    if payload.get("question"):
        lines += [f"> {payload['question']}", ""]
    lines += [
        f"- Artifact: `{record.get('id')}`",
        f"- Kind: {kind}",
        f"- Saved by: {record.get('owner') or 'shared'}",
        f"- Saved: {str(record.get('created_at') or '')[:16].replace('T', ' ')} UTC",
    ]
    files = [str(f.get("name")) for f in payload.get("files") or []]
    if files:
        lines.append(f"- Files: {', '.join(f'`{name}`' for name in files)}")
    lines.append("")
    body = (
        payload.get("answer")
        if record.get("kind") in render.ANSWER_KINDS
        else payload.get("summary")
    )
    if body:
        lines += [str(body).strip(), ""]
    if payload.get("not_covered"):
        lines += ["## Not covered by the sources", "", str(payload["not_covered"]).strip(), ""]
    cited = [c for c in payload.get("citations") or [] if c.get("path")]
    if cited:
        lines += ["## Sources", ""]
        for citation in cited:
            label = f"{citation.get('source')} · {citation.get('path')}"
            if citation.get("section"):
                label += f" — {citation['section']}"
            if citation.get("turns"):
                label += f" (turn {', '.join(str(t) for t in citation['turns'])})"
            if citation.get("origin") == "served":
                label += (
                    f" (read {str(citation.get('read_at') or '')[:10]}, may have changed since)"
                )
            from pheasant.services.artifact_evidence import target as evidence_target

            target = evidence_target(citation)
            lines.append(f"{citation.get('index')}. [{label.replace(']', '')}]({target})")
        lines.append("")
    return "\n".join(lines)


def file_names(record: dict[str, Any]) -> list[str]:
    from pheasant.services import draft_exports

    if draft_exports.is_draft(record):
        return draft_exports.file_names(record)
    return [name for name, _content in source_files(record)]


def source_files(record: dict[str, Any]) -> list[tuple[str, str | bytes]]:
    from pheasant.services import draft_exports

    if record.get("kind") == "wiki":
        from pheasant.services import wiki_bundle

        return [(INDEX_FILE, wiki_bundle.indexed(record))]
    if draft_exports.is_draft(record):
        return draft_exports.source_files(record)
    payload = record.get("payload") or {}
    files: list[tuple[str, str | bytes]] = [(INDEX_FILE, index_page(record))]
    files += [
        (render.safe_name(str(f.get("name") or ""), "file.txt"), artifact_binary.file_content(f))
        for f in payload.get("files") or []
    ]
    if render.has_visual(payload):
        files.append((REPORT_FILE, render.overview(record)))
    return files


MAX_VISUAL_BYTES = 300_000
_VISUAL_KEYS = ("type", "status", "kind", "diagram", "grounding", "fallback_from", "title")


def kept_visual(value: Any) -> dict[str, Any] | None:
    if value is None:
        return None
    if (
        not isinstance(value, dict)
        or value.get("status") != "ok"
        or not isinstance(value.get("diagram"), dict)
    ):
        raise InvalidRequest(
            'visual must be a drawn diagram as create_visual returns it: {"status": "ok", '
            '"diagram": {...}}'
        )
    kept = {key: value[key] for key in _VISUAL_KEYS if key in value}
    if len(json.dumps(kept, default=str)) > MAX_VISUAL_BYTES:
        raise InvalidRequest(f"a kept diagram holds at most {MAX_VISUAL_BYTES // 1000} KB")
    return kept
