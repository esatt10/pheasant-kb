from __future__ import annotations

import hashlib
import threading
from collections import OrderedDict
from collections.abc import Callable
from pathlib import Path

MEMBER_CACHE_BYTES = 128 * 1024 * 1024
DIGEST_CACHE_ENTRIES = 1024

_lock = threading.Lock()
_digests: OrderedDict[tuple[str, int, int], str] = OrderedDict()
_members: OrderedDict[tuple[str, int, int, str, str], bytes] = OrderedDict()
_member_bytes = 0


def file_sha256(path: Path) -> str | None:
    try:
        stat = path.stat()
    except OSError:
        return None
    key = (str(path), stat.st_size, stat.st_mtime_ns)
    with _lock:
        cached = _digests.get(key)
        if cached is not None:
            _digests.move_to_end(key)
            return cached
    digest = hashlib.sha256()
    try:
        with path.open("rb") as handle:
            for block in iter(lambda: handle.read(1 << 20), b""):
                digest.update(block)
    except OSError:
        return None
    value = digest.hexdigest()
    with _lock:
        _digests[key] = value
        while len(_digests) > DIGEST_CACHE_ENTRIES:
            _digests.popitem(last=False)
    return value


def member_bytes(
    archive: Path, member: str, sha256: str, read: Callable[[], bytes | None]
) -> bytes | None:
    global _member_bytes
    try:
        stat = archive.stat()
    except OSError:
        return None
    key = (str(archive), stat.st_size, stat.st_mtime_ns, member, sha256)
    with _lock:
        cached = _members.get(key)
        if cached is not None:
            _members.move_to_end(key)
            return cached
    content = read()
    if content is None or len(content) > MEMBER_CACHE_BYTES:
        return content
    with _lock:
        if key not in _members:
            _members[key] = content
            _member_bytes += len(content)
        while _member_bytes > MEMBER_CACHE_BYTES:
            _, evicted = _members.popitem(last=False)
            _member_bytes -= len(evicted)
    return content


def clear() -> None:
    global _member_bytes
    with _lock:
        _digests.clear()
        _members.clear()
        _member_bytes = 0
