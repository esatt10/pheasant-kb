from __future__ import annotations

import re

SCHEMA = "pheasant.draft/1"
ADDED_LABEL = "Added, not cited"
FORMATS = ("json", "md", "html", "pdf", "docx", "pptx")
FORMATS_FOLDER = "formats"

_STORED = re.compile(rf"--[0-9a-f]{{24}}/{FORMATS_FOLDER}/draft\.(?:{'|'.join(FORMATS)})$")


def stored_format(relative_path: str) -> bool:
    return bool(_STORED.search(str(relative_path or "")))
