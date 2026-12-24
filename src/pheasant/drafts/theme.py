from __future__ import annotations

import base64
import json
from functools import cache
from importlib.resources import files
from typing import Any


@cache
def theme() -> dict[str, Any]:
    return json.loads(files("pheasant.drafts").joinpath("theme.json").read_text(encoding="utf-8"))


@cache
def mark_png() -> bytes:
    return files("pheasant.drafts").joinpath("mark.png").read_bytes()


def mark_uri() -> str:
    return "data:image/png;base64," + base64.b64encode(mark_png()).decode("ascii")


def css_variables(mode: str) -> str:
    return "".join(f"--{name.replace('_', '-')}:{value};" for name, value in theme()[mode].items())


def luminance(colour: str) -> float:
    def channel(value: int) -> float:
        part = value / 255
        return part / 12.92 if part <= 0.04045 else ((part + 0.055) / 1.055) ** 2.4

    raw = colour.lstrip("#")
    red, green, blue = (channel(int(raw[i : i + 2], 16)) for i in (0, 2, 4))
    return 0.2126 * red + 0.7152 * green + 0.0722 * blue


def contrast(first: str, second: str) -> float:
    lighter, darker = sorted((luminance(first), luminance(second)), reverse=True)
    return (lighter + 0.05) / (darker + 0.05)
