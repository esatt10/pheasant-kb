from __future__ import annotations

import hashlib
import json
import re
import tarfile
from collections.abc import Iterable
from io import BytesIO
from pathlib import Path
from typing import Any, BinaryIO

from pheasant.packs import NEWEST_FORMAT
from pheasant.packs.faults import NeedsUpgrade, Refused, Unverified

MANIFEST = "manifest.json"
SIGNATURE = "signature.json"
DOCUMENTS = "documents.parquet"
CHUNKS = "chunks.parquet"
MAX_MANIFEST_BYTES = 8 * 1024 * 1024
MAX_SIGNATURE_BYTES = 16 * 1024
MAX_LAYERS = 64
MAX_LAYER_BYTES = 64 * 1024**3
BLOCK = 1024 * 1024
_NAME = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}(?:\.[a-z0-9]{1,12}){1,2}$")
_KNOWN = re.compile(
    r"^(?:documents\.parquet|chunks\.parquet|vectors-\d{1,3}\.f32|vectors-\d{1,3}\.sha|"
    r"removed\.json|target\.json|target-signature\.json)$"
)


def canonical(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode(
        "utf-8"
    )


def digest_of(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def file_digest(path: Path) -> tuple[str, int]:
    found, size = hashlib.sha256(), 0
    with path.open("rb") as handle:
        while block := handle.read(BLOCK):
            found.update(block)
            size += len(block)
    return found.hexdigest(), size


def layer_entry(path: Path, *, optional: bool = False) -> dict[str, Any]:
    digest, size = file_digest(path)
    return {
        "name": path.name,
        "sha256": digest,
        "bytes": size,
        **({"optional": True} if optional else {}),
    }


def _add(archive: tarfile.TarFile, name: str, size: int, handle: BinaryIO) -> None:
    info = tarfile.TarInfo(name)
    info.size = size
    info.mode = 0o644
    info.mtime = 0
    archive.addfile(info, handle)


def write(target: BinaryIO, manifest: bytes, signature: bytes, layers: Iterable[Path]) -> None:
    with tarfile.open(fileobj=target, mode="w|", format=tarfile.PAX_FORMAT) as archive:
        _add(archive, MANIFEST, len(manifest), BytesIO(manifest))
        _add(archive, SIGNATURE, len(signature), BytesIO(signature))
        for layer in layers:
            with layer.open("rb") as handle:
                _add(archive, layer.name, layer.stat().st_size, handle)


def _member(archive: tarfile.TarFile, name: str, limit: int) -> bytes:
    member = archive.next()
    if member is None or member.name != name or not member.isreg():
        raise Refused(f"{name} is missing or out of place")
    if member.size > limit:
        raise Refused(f"{name} is larger than {limit} bytes")
    handle = archive.extractfile(member)
    data = handle.read(limit + 1) if handle is not None else b""
    if len(data) != member.size:
        raise Unverified(name, "it ends early")
    return data


def parse_manifest(data: bytes) -> dict[str, Any]:
    try:
        manifest = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        raise Unverified(MANIFEST, "it is not readable JSON") from None
    if not isinstance(manifest, dict) or manifest.get("type") != "KnowledgePack":
        raise Refused("its manifest does not describe a knowledge pack")
    version = manifest.get("format")
    if not isinstance(version, int) or isinstance(version, bool):
        raise Refused("its manifest names no format version")
    if version > NEWEST_FORMAT:
        raise NeedsUpgrade(str(manifest.get("needs") or f"pack format {version}"))
    return manifest


def layers_of(manifest: dict[str, Any]) -> dict[str, dict[str, Any]]:
    listed = manifest.get("layers")
    if not isinstance(listed, list) or not listed or len(listed) > MAX_LAYERS:
        raise Refused("its manifest lists no layers, or too many")
    found: dict[str, dict[str, Any]] = {}
    for entry in listed:
        name = str(entry.get("name") or "") if isinstance(entry, dict) else ""
        size = entry.get("bytes") if isinstance(entry, dict) else None
        if not _NAME.match(name) or name in found:
            raise Refused(f"a layer has an unusable name ({name[:80]!r})")
        if not isinstance(size, int) or size < 0 or size > MAX_LAYER_BYTES:
            raise Refused(f"layer {name} has an unusable size")
        if not re.fullmatch(r"[0-9a-f]{64}", str(entry.get("sha256") or "")):
            raise Refused(f"layer {name} has no digest")
        if not _KNOWN.match(name) and not entry.get("optional"):
            raise NeedsUpgrade(f"the layer {name}")
        found[name] = entry
    for needed in (DOCUMENTS, CHUNKS):
        if needed not in found:
            raise Refused(f"it holds no {needed}")
    return found


def total_bytes(manifest: dict[str, Any]) -> int:
    return sum(int(entry["bytes"]) for entry in layers_of(manifest).values())


def read_head(source: BinaryIO) -> tuple[dict[str, Any], bytes, bytes]:
    try:
        with tarfile.open(fileobj=source, mode="r|") as archive:
            raw = _member(archive, MANIFEST, MAX_MANIFEST_BYTES)
            signature = _member(archive, SIGNATURE, MAX_SIGNATURE_BYTES)
    except tarfile.TarError:
        raise Refused("it is not a pack file, or it was cut short") from None
    return parse_manifest(raw), raw, signature


def _copy(handle: BinaryIO, target: Path, entry: dict[str, Any]) -> None:
    found, size = hashlib.sha256(), 0
    with target.open("wb") as out:
        while block := handle.read(BLOCK):
            size += len(block)
            if size > int(entry["bytes"]):
                raise Unverified(target.name, "it is longer than its manifest says")
            found.update(block)
            out.write(block)
    if size != int(entry["bytes"]) or found.hexdigest() != entry["sha256"]:
        raise Unverified(target.name, "its content does not match its digest")


def unpack(source: BinaryIO, folder: Path) -> tuple[dict[str, Any], list[str]]:
    skipped: list[str] = []
    try:
        with tarfile.open(fileobj=source, mode="r|") as archive:
            raw = _member(archive, MANIFEST, MAX_MANIFEST_BYTES)
            signature = _member(archive, SIGNATURE, MAX_SIGNATURE_BYTES)
            manifest = parse_manifest(raw)
            wanted = dict(layers_of(manifest))
            while (member := archive.next()) is not None:
                entry = wanted.pop(member.name, None)
                if entry is None or not member.isreg():
                    raise Refused(
                        f"it holds {member.name[:80]!r}, which its manifest does not list"
                    )
                if member.size != int(entry["bytes"]):
                    raise Unverified(member.name, "its size does not match the manifest")
                handle = archive.extractfile(member)
                if not _KNOWN.match(member.name) or handle is None:
                    skipped.append(member.name)
                    continue
                _copy(handle, folder / member.name, entry)
    except tarfile.TarError:
        raise Unverified("the archive", "it is damaged or was cut short") from None
    missing = [name for name, entry in wanted.items() if not entry.get("optional")]
    if missing:
        raise Unverified(missing[0], "it is missing")
    (folder / MANIFEST).write_bytes(raw)
    (folder / SIGNATURE).write_bytes(signature)
    return manifest, skipped
