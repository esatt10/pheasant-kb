from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from pathlib import Path

_WINDOWS_RESERVED = {
    "con",
    "prn",
    "aux",
    "nul",
    *(f"com{i}" for i in range(1, 10)),
    *(f"lpt{i}" for i in range(1, 10)),
}

_UNSAFE = re.compile(r'[\x00-\x1f\x7f/\\:*?"<>|]+')

MAX_NAME_LENGTH = 180


def safe_filename(raw: str, *, fallback: str = "upload") -> str:
    name = unicodedata.normalize("NFC", str(raw or ""))
    name = name.replace("\\", "/").split("/")[-1].strip()
    name = _UNSAFE.sub("_", name).strip(" .")
    if not name:
        return fallback
    stem, dot, suffix = name.partition(".")
    if stem.lower() in _WINDOWS_RESERVED:
        stem = f"{stem}_file"
    name = f"{stem}{dot}{suffix}"
    return _truncate(name, fallback)


def _truncate(name: str, fallback: str) -> str:
    if len(name.encode("utf-8")) <= MAX_NAME_LENGTH:
        return name or fallback
    head, _, tail = name.rpartition(".")
    suffix = f".{tail}" if head and len(tail.encode("utf-8")) < 16 else ""
    body = head if suffix else name
    budget = MAX_NAME_LENGTH - len(suffix.encode("utf-8"))
    clipped = body.encode("utf-8")[:budget].decode("utf-8", errors="ignore")
    return (clipped + suffix) or fallback


def safe_relative_path(raw: str, *, fallback: str = "upload") -> str:
    raw_parts = unicodedata.normalize("NFC", str(raw or "")).replace("\\", "/").split("/")
    parts = [part for part in raw_parts if part.strip() not in ("", ".", "..")]
    if not parts:
        return safe_filename("", fallback=fallback)
    return "/".join(safe_filename(part, fallback=fallback) for part in parts)


def unique_path(directory: Path, filename: str) -> Path:
    candidate = directory / filename
    if not candidate.exists():
        return candidate
    stem = candidate.stem
    suffix = candidate.suffix
    for index in range(2, 10_000):
        alternative = directory / f"{stem}-{index}{suffix}"
        if not alternative.exists():
            return alternative
    raise ValueError(f"too many files named like {filename!r}")


def upload_root(state_path: Path, source_name: str) -> Path:
    root = Path(state_path) / "uploads" / safe_filename(source_name, fallback="uploads")
    root.mkdir(parents=True, exist_ok=True)
    return root


def owned_upload_directory(
    state_path: Path,
    source_name: str,
    source_type: str,
    source_path: str | Path,
) -> Path | None:
    if source_type != "document_folder":
        return None

    state_root = Path(state_path).resolve()
    upload_base = state_root / "uploads"
    if upload_base.is_symlink():
        return None

    candidate = upload_base / safe_filename(source_name, fallback="uploads")
    if candidate.parent != upload_base or candidate.is_symlink():
        return None

    registered = Path(source_path)
    if registered.is_symlink():
        return None
    try:
        if registered.resolve() != candidate.resolve():
            return None
    except OSError:
        return None
    return candidate


@dataclass
class StoredUpload:
    filename: str
    path: str
    size_bytes: int
    unchanged: bool = False


def check_submission_bytes(name: str, data: bytes, max_bytes: int | None) -> None:
    if max_bytes is not None and len(data) > max_bytes:
        raise ValueError(
            f"{name} is {len(data) // (1024 * 1024)} MB, over the "
            f"{max_bytes // (1024 * 1024)} MB per-file limit (sync.limits.max_file_size_mb)"
        )
    if not data:
        raise ValueError(f"{name} is empty")


def store_upload(
    directory: Path,
    filename: str,
    data: bytes,
    *,
    max_bytes: int | None = None,
) -> StoredUpload:
    check_submission_bytes(filename, data, max_bytes)
    relative = safe_relative_path(filename)
    *folders, name = relative.split("/")
    folder = directory.joinpath(*folders)
    folder.mkdir(parents=True, exist_ok=True)
    existing = identical_upload(folder, name, data)
    if existing is not None:
        return StoredUpload(
            filename=existing.relative_to(directory).as_posix(),
            path=str(existing),
            size_bytes=len(data),
            unchanged=True,
        )
    target = unique_path(folder, name)
    target.write_bytes(data)
    return StoredUpload(
        filename=target.relative_to(directory).as_posix(), path=str(target), size_bytes=len(data)
    )


def identical_upload(directory: Path, filename: str, data: bytes) -> Path | None:
    candidate = directory / filename
    names = [candidate] + [
        directory / f"{candidate.stem}-{index}{candidate.suffix}" for index in range(2, 10_000)
    ]
    for path in names:
        if not path.exists():
            return None
        try:
            if path.is_file() and path.stat().st_size == len(data) and path.read_bytes() == data:
                return path
        except OSError:
            continue
    return None
