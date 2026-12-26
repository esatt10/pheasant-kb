from __future__ import annotations

import io
import json
import re
import zipfile
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

from pheasant.services.errors import InvalidRequest

MAX_FILE = 2 * 1024**3
MAX_TOTAL = 8 * 1024**3
MAX_RATIO = 200


@dataclass(frozen=True)
class Member:
    name: str
    size: int

    @property
    def base(self) -> str:
        return PurePosixPath(self.name).name.lower()


class Export:
    def __init__(self, path: Path, name: str = "") -> None:
        self.path = path
        self.name = name or path.name
        self.zip: zipfile.ZipFile | None = None
        if zipfile.is_zipfile(path):
            self.zip = zipfile.ZipFile(path)
            found = [i for i in self.zip.infolist() if not i.is_dir()]
            if sum(i.file_size for i in found) > MAX_TOTAL or any(
                i.file_size > MAX_FILE or i.file_size > MAX_RATIO * max(i.compress_size, 1024)
                for i in found
            ):
                raise InvalidRequest("this ZIP unpacks to more than an export would")
            self.members = [Member(i.filename.replace("\\", "/"), i.file_size) for i in found]
        else:
            self.members = [Member(self.name, path.stat().st_size)]

    def read(self, member: Member) -> bytes:
        return self.zip.read(member.name) if self.zip else self.path.read_bytes()

    def json(self, member: Member) -> Any:
        try:
            return json.loads(self.read(member).decode("utf-8-sig"))
        except ValueError as exc:
            raise InvalidRequest(f"{member.name} isn't readable JSON") from exc

    def named(self, pattern: str) -> list[Member]:
        return [m for m in self.members if re.search(pattern, m.name, re.IGNORECASE)]

    def lists(self, members: list[Member]) -> Iterator[Any]:
        for member in members:
            held = self.json(member)
            yield from held if isinstance(held, list) else [held]

    def close(self) -> None:
        if self.zip:
            self.zip.close()

    @classmethod
    def of(cls, data: bytes, name: str, folder: Path) -> Export:
        path = folder / "export"
        path.write_bytes(data)
        return cls(path, name)


def in_memory(files: dict[str, bytes]) -> bytes:
    held = io.BytesIO()
    with zipfile.ZipFile(held, "w", zipfile.ZIP_DEFLATED) as out:
        for name, data in files.items():
            out.writestr(zipfile.ZipInfo(name), data, zipfile.ZIP_DEFLATED)
    return held.getvalue()
