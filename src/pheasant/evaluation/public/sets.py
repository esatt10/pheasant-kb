from __future__ import annotations

import hashlib
import json
import shutil
import tarfile
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


class TermsRefused(ValueError): ...


class ChangedDownload(ValueError): ...


@dataclass(frozen=True)
class Manifest:
    name: str
    title: str
    ability: str
    reader: str
    files: dict[str, dict[str, str]]
    homepage: str
    license: dict[str, Any]
    main_score: bool = False
    tuning_questions: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Question:
    id: str
    text: str
    relevant: dict[str, int]
    scored: bool = True


@dataclass(frozen=True)
class BenchmarkSet:
    manifest: Manifest
    documents: dict[str, str] = field(default_factory=dict)
    questions: tuple[Question, ...] = ()
    samples: tuple[dict[str, Any], ...] = ()
    kind: str = "markdown_folder"


def load_manifest(path: Path) -> Manifest:
    data = json.loads(path.read_text(encoding="utf-8"))
    terms = data.get("license") or {}
    if not terms.get("name") or terms.get("commercial_use") is not True:
        raise TermsRefused(
            f"{path.name}: a benchmark set needs a named license that allows commercial use "
            f"(license.commercial_use: true). This one says {terms.get('name') or 'nothing'!r}."
        )
    known = {name: data[name] for name in Manifest.__dataclass_fields__ if name in data}
    return Manifest(**known)


def fetch(url: str, sha256: str, target: Path) -> Path:
    if target.is_file() and _digest(target) == sha256:
        return target
    target.parent.mkdir(parents=True, exist_ok=True)
    partial = target.with_name(target.name + ".part")
    with urllib.request.urlopen(url, timeout=300) as response, partial.open("wb") as out:  # noqa: S310
        shutil.copyfileobj(response, out)
    found = _digest(partial)
    if found != sha256:
        partial.unlink()
        raise ChangedDownload(
            f"{url} is not the file this set was built on: expected sha256 {sha256}, got {found}. "
            "Check what its owner changed before pinning the new one, because scores across the "
            "change don't compare."
        )
    partial.replace(target)
    return target


def _digest(path: Path) -> str:
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def load_set(manifest: Manifest, cache: Path) -> BenchmarkSet:
    reader = READERS.get(manifest.reader)
    if reader is None:
        raise ValueError(f"{manifest.name}: no reader called {manifest.reader!r}")
    folder = cache / manifest.name
    files = {
        name: fetch(spec["url"], spec["sha256"], folder / name)
        for name, spec in manifest.files.items()
    }
    return reader(manifest, files)


def _lines(archive: tarfile.TarFile, name: str) -> list[dict[str, Any]]:
    handle = archive.extractfile(name)
    if handle is None:
        raise ValueError(f"{name} is not a file in the archive")
    return [json.loads(line) for line in handle.read().decode("utf-8").splitlines() if line]


def _scifact(manifest: Manifest, files: dict[str, Path]) -> BenchmarkSet:
    with tarfile.open(files["data.tar.gz"], mode="r:gz") as archive:
        corpus = _lines(archive, "data/corpus.jsonl")
        claims = _lines(archive, "data/claims_dev.jsonl")
    evidenced = sorted((c for c in claims if c.get("evidence")), key=lambda c: int(c["id"]))
    count = int(manifest.tuning_questions.get("first_with_evidence", 0))
    tuning = {int(claim["id"]) for claim in evidenced[:count]}
    return BenchmarkSet(
        manifest,
        documents={
            f"{row['doc_id']}.md": f"# {row['title']}\n\n{' '.join(row['abstract'])}\n"
            for row in corpus
        },
        questions=tuple(
            Question(
                id=str(claim["id"]),
                text=claim["claim"],
                relevant={f"{doc}.md": 1 for doc in claim["cited_doc_ids"]},
                scored=int(claim["id"]) not in tuning,
            )
            for claim in claims
        ),
    )


def _cosqa(manifest: Manifest, files: dict[str, Path]) -> BenchmarkSet:
    snippets = json.loads(files["code_idx_map.txt"].read_text(encoding="utf-8"))
    asked = json.loads(files["cosqa-retrieval-test-500.json"].read_text(encoding="utf-8"))
    return BenchmarkSet(
        manifest,
        documents={f"{number}.py": f"{code}\n" for code, number in snippets.items()},
        questions=tuple(
            Question(
                id=str(row["idx"]),
                text=row["doc"],
                relevant={f"{row['retrieval_idx']}.py": 1},
            )
            for row in asked
        ),
        kind="repository",
    )


def _presidio(manifest: Manifest, files: dict[str, Path]) -> BenchmarkSet:
    rows = json.loads(files["synth_dataset_v2.json"].read_text(encoding="utf-8"))
    return BenchmarkSet(
        manifest,
        samples=tuple(
            {
                "text": row["full_text"],
                "spans": [
                    {
                        "type": span["entity_type"],
                        "start": int(span["start_position"]),
                        "end": int(span["end_position"]),
                    }
                    for span in row["spans"]
                ],
            }
            for row in rows
        ),
    )


READERS: dict[str, Callable[[Manifest, dict[str, Path]], BenchmarkSet]] = {
    "scifact": _scifact,
    "cosqa": _cosqa,
    "presidio": _presidio,
}
