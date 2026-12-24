from __future__ import annotations

import io
import logging
import zipfile
from collections.abc import Callable
from typing import Any

from pheasant.drafts import FORMATS, FORMATS_FOLDER
from pheasant.drafts.office import settled
from pheasant.drafts.page import html_file, pdf_file
from pheasant.drafts.slides import pptx_file
from pheasant.drafts.text import json_file, markdown_file
from pheasant.drafts.word import docx_file

logger = logging.getLogger(__name__)

MEDIA_TYPES = {
    "json": "application/json",
    "md": "text/markdown; charset=utf-8",
    "html": "text/html; charset=utf-8",
    "pdf": "application/pdf",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
}
BUILDERS: dict[str, Callable[[dict[str, Any]], bytes]] = {
    "json": json_file,
    "md": markdown_file,
    "html": html_file,
    "pdf": pdf_file,
    "docx": docx_file,
    "pptx": pptx_file,
}


def file_name(kind: str) -> str:
    return f"{FORMATS_FOLDER}/draft.{kind}"


def build(view: dict[str, Any], kind: str) -> bytes:
    return BUILDERS[kind](view)


def build_all(view: dict[str, Any]) -> list[dict[str, Any]]:
    found = []
    for kind in FORMATS:
        try:
            found.append({"format": kind, "content": BUILDERS[kind](view), "error": None})
        except Exception as exc:
            logger.warning("could not build %s of draft %s", kind, view["id"], exc_info=True)
            found.append({"format": kind, "content": None, "error": str(exc)[:300] or kind})
    return found


def bundle(files: list[tuple[str, bytes]]) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, content in files:
            archive.writestr(name, content)
    return settled(out.getvalue())
