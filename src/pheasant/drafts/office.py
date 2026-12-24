from __future__ import annotations

import io
import zipfile
from datetime import datetime
from typing import Any

FIXED = (2026, 1, 1, 0, 0, 0)


def settled(content: bytes) -> bytes:
    out = io.BytesIO()
    with (
        zipfile.ZipFile(io.BytesIO(content)) as source,
        zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as target,
    ):
        for info in source.infolist():
            entry = zipfile.ZipInfo(info.filename, date_time=FIXED)
            entry.compress_type = zipfile.ZIP_DEFLATED
            entry.external_attr = 0o600 << 16
            target.writestr(entry, source.read(info.filename))
    return out.getvalue()


def stamp_properties(properties: Any, view: dict[str, Any], identifier: str) -> None:
    when = datetime.fromisoformat(str(view["updated_at"])).replace(tzinfo=None, microsecond=0)
    properties.title = view["title"][:250]
    properties.author = "pheasant"
    properties.last_modified_by = "pheasant"
    properties.subject = identifier
    properties.keywords = ""
    properties.comments = ""
    properties.created = when
    properties.modified = when
    properties.revision = max(1, int(view["revision"]))


def plain(text: str) -> str:
    return "".join(
        char for char in str(text or "") if char in "\n\t" or (ord(char) >= 32 and ord(char) != 127)
    )
