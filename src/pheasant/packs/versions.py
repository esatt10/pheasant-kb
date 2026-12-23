from __future__ import annotations

import json
import os
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from pheasant.packs import container, probe
from pheasant.packs.faults import Refused, Unverified
from pheasant.packs.layers import LayerReader, LayerWriter, VectorReader, VectorWriter

LOCAL = "local.json"
REMOVED = "removed.json"
TARGET = "target.json"
TARGET_SIGNATURE = "target-signature.json"
DELTA_FORMAT = 2
MAX_REMOVED_BYTES = 64 * 1024 * 1024

Place = tuple[str, str]


def document_key(series: str, source: str, path: str) -> str:
    return container.digest_of(f"{series}\0{source}\0{path}".encode())


def _without_number(row: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in row.items() if key != "n"}


def content(folder: Path) -> dict[Place, str]:
    reader = LayerReader(folder)
    try:
        return {
            (str(document["source"]), str(document["path"])): container.digest_of(
                container.canonical(
                    [_without_number(document), [_without_number(chunk) for chunk in chunks]]
                )
            )
            for document, chunks in reader.every()
        }
    finally:
        reader.close()


def section_digests(held: dict[Place, str]) -> dict[str, str]:
    lines: dict[str, list[str]] = {}
    for (source, path), digest in sorted(held.items()):
        lines.setdefault(source, []).append(f"{path}\0{digest}\n")
    return {
        source: container.digest_of("".join(found).encode("utf-8"))
        for source, found in lines.items()
    }


def same_space(left: dict[str, Any], right: dict[str, Any]) -> bool:
    return all(
        left.get(name) == right.get(name) for name in ("provider", "model", "dimensions")
    ) and probe.matches(left.get("probe"), right.get("probe"))


def withdrawn(manifest: dict[str, Any], redactions: Iterable[dict[str, Any]]) -> set[str]:
    version = int((manifest.get("series") or {}).get("version") or 0)
    return {str(held["document"]) for held in redactions if int(held["through"]) >= version}


def spaces_of(folder: Path, manifest: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        space
        for space in manifest.get("spaces") or []
        if (folder / f"vectors-{int(space.get('layer') or 0)}.sha").is_file()
    ]


def text_hash(chunk: dict[str, Any]) -> str:
    return container.digest_of(str(chunk["text"]).encode("utf-8"))


def _copy_vectors(
    folder: Path, layer: int, hashes: Iterable[str], readers: list[VectorReader]
) -> list[Path]:
    writer = VectorWriter(folder, layer)
    for found in hashes:
        for reader in readers:
            vector = reader.get(found)
            if vector is not None:
                writer.add(found, vector)
                break
    return writer.close()


def write_delta(
    base: Path,
    base_manifest: dict[str, Any],
    target: Path,
    target_manifest: dict[str, Any],
    out: Path,
) -> tuple[list[Path], dict[str, Any]]:
    before, after = content(base), content(target)
    changed = {place for place, digest in after.items() if before.get(place) != digest}
    removed = sorted(place for place in before if place not in after)
    writer = LayerWriter(out)
    hashes: set[str] = set()
    reader = LayerReader(target)
    try:
        for document, chunks in reader.every():
            if (str(document["source"]), str(document["path"])) in changed:
                writer.add(_without_number(document), [_without_number(c) for c in chunks])
                hashes.update(text_hash(chunk) for chunk in chunks)
    finally:
        reader.close()
    paths = writer.close()
    carried = []
    for space in spaces_of(target, target_manifest):
        same = next(
            (s for s in spaces_of(base, base_manifest) if same_space(s, space)),
            None,
        )
        if same is None:
            continue
        had = VectorReader(base, same)
        wanted = sorted(found for found in hashes if found not in had)
        paths += _copy_vectors(out, int(space["layer"]), wanted, [VectorReader(target, space)])
        carried.append(int(space["layer"]))
    (out / REMOVED).write_bytes(container.canonical([list(place) for place in removed]))
    (out / TARGET).write_bytes((target / container.MANIFEST).read_bytes())
    (out / TARGET_SIGNATURE).write_bytes((target / container.SIGNATURE).read_bytes())
    paths += [out / REMOVED, out / TARGET, out / TARGET_SIGNATURE]
    return paths, {
        "changed": len(changed),
        "removed": len(removed),
        "vector_layers": carried,
        "text_bytes": sum(path.stat().st_size for path in paths),
    }


def apply_delta(
    base: Path, base_manifest: dict[str, Any], delta: Path, out: Path
) -> dict[str, Any]:
    if (delta / REMOVED).stat().st_size > MAX_REMOVED_BYTES:
        raise Refused("its list of removed documents is too long")
    removed = {(str(a), str(b)) for a, b in json.loads((delta / REMOVED).read_bytes())}
    raw = (delta / TARGET).read_bytes()
    manifest = container.parse_manifest(raw)
    updates = LayerReader(delta)
    held = LayerReader(base)
    writer = LayerWriter(out)
    hashes: dict[str, None] = {}
    try:
        replaced = {(str(d["source"]), str(d["path"])) for d, _ in updates.every()}
        for reader, skipped in ((held, replaced | removed), (updates, set())):
            for document, chunks in reader.every():
                if (str(document["source"]), str(document["path"])) in skipped:
                    continue
                writer.add(_without_number(document), [_without_number(c) for c in chunks])
                hashes.update((text_hash(chunk), None) for chunk in chunks)
    finally:
        updates.close()
        held.close()
    paths = writer.close()
    for space in manifest.get("spaces") or []:
        same = next(
            (s for s in spaces_of(base, base_manifest) if same_space(s, space)),
            None,
        )
        if same is None or not spaces_of(delta, {"spaces": [space]}):
            continue
        paths += _copy_vectors(
            out,
            int(space["layer"]),
            hashes,
            [VectorReader(delta, space), VectorReader(base, same)],
        )
    (out / container.MANIFEST).write_bytes(raw)
    (out / container.SIGNATURE).write_bytes((delta / TARGET_SIGNATURE).read_bytes())
    _write_local(out, paths, "applied")
    return manifest


def check_content(folder: Path, manifest: dict[str, Any]) -> None:
    listed = {
        str(source["key"]): str(source.get("content") or "")
        for source in manifest.get("sources") or []
        if int(source.get("documents") or 0)
    }
    if section_digests(content(folder)) != listed:
        raise Unverified("the update", "applying it does not give the version it names")


def redact(folder: Path, manifest: dict[str, Any], series: str, documents: set[str]) -> list[Place]:
    reader = LayerReader(folder)
    work = folder / ".redacting"
    work.mkdir(exist_ok=True)
    gone: list[Place] = []
    hashes: dict[str, None] = {}
    writer = LayerWriter(work)
    try:
        for document, chunks in reader.every():
            place = (str(document["source"]), str(document["path"]))
            if document_key(series, *place) in documents:
                gone.append(place)
                continue
            writer.add(_without_number(document), [_without_number(c) for c in chunks])
            hashes.update((text_hash(chunk), None) for chunk in chunks)
    finally:
        reader.close()
        paths = writer.close()
    if not gone:
        for path in paths:
            path.unlink()
        work.rmdir()
        return []
    for space in spaces_of(folder, manifest):
        paths += _copy_vectors(work, int(space["layer"]), hashes, [VectorReader(folder, space)])
    _write_local(work, paths, "redacted")
    for path in [*paths, work / LOCAL]:
        os.replace(path, folder / path.name)
    work.rmdir()
    return gone


def _write_local(folder: Path, paths: list[Path], kind: str) -> None:
    (folder / LOCAL).write_bytes(
        container.canonical({"kind": kind, "layers": [container.layer_entry(p) for p in paths]})
    )


def local_layers(folder: Path) -> dict[str, dict[str, Any]] | None:
    try:
        held = json.loads((folder / LOCAL).read_bytes())
    except FileNotFoundError:
        return None
    return {str(entry["name"]): entry for entry in held["layers"]}
