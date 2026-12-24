from __future__ import annotations

import hashlib
import re

_FENCE = re.compile(r"```([^\n]*)\n(.*?)```", re.S)
_FILE_NAME = re.compile(r"([A-Za-z0-9_][\w.\-/]*\.[A-Za-z0-9]+)$")
_CITED = re.compile(r"\[(\d+)\]")
_TRACE_STEPS = {"classify", "plan", "retrieve", "decide", "read", "synthesize", "review", "revise"}


EXTENSIONS = {
    "html": ".html",
    "htm": ".html",
    "svg": ".svg",
    "xml": ".xml",
    "markdown": ".md",
    "md": ".md",
    "javascript": ".js",
    "js": ".js",
    "typescript": ".ts",
    "ts": ".ts",
    "python": ".py",
    "py": ".py",
    "json": ".json",
    "yaml": ".yaml",
    "yml": ".yaml",
    "css": ".css",
    "sql": ".sql",
    "bash": ".sh",
    "sh": ".sh",
    "shell": ".sh",
    "powershell": ".ps1",
    "hcl": ".tf",
    "terraform": ".tf",
    "java": ".java",
    "csharp": ".cs",
    "go": ".go",
    "csv": ".csv",
    "text": ".txt",
}


def extension_for(language: str | None) -> str:
    return EXTENSIONS.get(str(language or "").strip().lower().split()[0] if language else "", "")


def served_fields(citation: dict) -> dict:
    if citation.get("origin") != "served":
        return {}
    passage = str(citation.get("passage") or citation.get("snippet") or "")[:4000]
    kept = ("knowledge_base", "served_by", "part", "cite", "as_of", "read_at")
    return {
        "origin": "served",
        **{key: citation[key] for key in kept if citation.get(key)},
        "source": citation.get("knowledge_base") or citation.get("source"),
        "revision": citation.get("cite") or hashlib.sha256(passage.encode()).hexdigest()[:16],
        "passage": passage,
    }


def served_names(citations: list | None) -> list[str]:
    return sorted(
        {
            str(citation.get("knowledge_base") or citation.get("source") or "")
            for citation in citations or []
            if isinstance(citation, dict) and citation.get("origin") == "served"
        }
        - {""}
    )


def artifact_payload(result: dict) -> dict:
    answer = str(result.get("answer") or "")
    written = result.get("answer_mode") in (None, "llm")
    files: list[dict] = []
    end = 0
    for number, match in enumerate(_FENCE.finditer(answer) if written else (), 1):
        lines = [line for line in answer[end : match.start()].splitlines() if line.strip()]
        heading = lines[-1].strip().strip("#*`: ").strip("`") if lines else ""
        named = _FILE_NAME.search(heading)
        files.append(
            {
                "name": named.group(1)
                if named
                else f"block-{number}{extension_for(match.group(1).strip())}",
                "language": match.group(1).strip() or None,
                "content": match.group(2),
            }
        )
        end = match.end()
    cited = set(_CITED.findall(answer))
    first = _FENCE.search(answer)
    summary = (answer[: first.start()] if first else answer).strip()
    if files and not files[0]["name"].startswith("block-"):
        head, _, last = summary.rpartition("\n")
        if files[0]["name"] in last:
            summary = head.strip()
    return {
        "summary": summary,
        "files": files,
        "not_covered": answer[end:].strip() if files else "",
        "citations": [
            {
                "index": citation.get("index"),
                "source": citation.get("source_id") or citation.get("source"),
                "path": citation.get("relative_path")
                or citation.get("path")
                or citation.get("title"),
                "section": citation.get("heading_path") or citation.get("section"),
                **{
                    k: citation[k]
                    for k in ("chunk_id", "revision", "node_id", "start_line", "end_line")
                    if k in citation
                },
                **served_fields(citation),
            }
            for citation in result.get("citations") or []
            if not cited or str(citation.get("index")) in cited
        ],
        "served": served_names(result.get("citations")),
        "trace": [
            {"step": step.get("name"), "detail": step.get("detail")}
            for step in result.get("steps") or []
            if step.get("name") in _TRACE_STEPS
        ],
        "route": result.get("route"),
        "artifact_id": (result.get("artifact") or {}).get("id"),
        "answer_mode": result.get("answer_mode"),
        "error": result.get("error"),
        "server_seconds": round(float(result.get("server_processing_ms") or 0) / 1000, 1),
    }


_DECLARED = re.compile(r'^\s*[A-Za-z_][\w-]*\s+"([^"]+)"\s+"[^"]+"\s*\{', re.M)


def declared_types(payload: dict) -> set[str]:
    return {kind for f in payload.get("files") or [] for kind in _DECLARED.findall(f["content"])}


def artifact_text(payload: dict) -> str:
    files = "\n\n".join(
        f"### `{f['name']}`\n```{f.get('language') or ''}\n{f['content']}```"
        for f in payload.get("files") or []
    )
    return "\n\n".join(
        part for part in (payload.get("summary"), files, payload.get("not_covered")) if part
    )
