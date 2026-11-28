"""Convert verified text and diagram specifications into downloadable files."""

from __future__ import annotations

import io
import json
import re
import textwrap
import zipfile
from pathlib import PurePosixPath
from typing import Any

from pheasant.services import artifact_binary
from pheasant_harness.common import HarnessError

IMAGE_FORMATS = {".png": "PNG", ".jpg": "JPEG", ".jpeg": "JPEG", ".gif": "GIF", ".webp": "WEBP"}
_COLOUR = re.compile(r"#[0-9a-fA-F]{6}")


def prepare(file: dict[str, str]) -> dict:
    name, content = file["name"], file["content"]
    suffix = PurePosixPath(name).suffix.lower()
    if suffix in IMAGE_FORMATS:
        data = _image_bytes(_scene(content), suffix)
    elif suffix == ".pdf":
        from pheasant.ingestion.pdf_write import wrapped_text_pdf

        data = wrapped_text_pdf(_plain(content), font_size=11)
    elif suffix == ".docx":
        data = _word(content)
    else:
        return file
    return binary(name, data, file["description"])


def binary(name: str, data: bytes, description: str) -> dict:
    return {
        "name": name,
        "content_base64": artifact_binary.encode(data),
        "description": description,
    }


def _plain(markdown: str) -> str:
    from markdown_it import MarkdownIt

    tokens = MarkdownIt("commonmark", {"html": False}).parse(markdown)
    return "\n\n".join(
        t.content.strip() for t in tokens if t.type in {"inline", "fence", "code_block"}
    )


def _word(markdown: str) -> bytes:
    from docx import Document

    document = Document()
    for line in markdown.splitlines():
        if heading := re.match(r"^(#{1,6})\s+(.+)", line):
            document.add_heading(heading[2], level=len(heading[1]))
        elif bullet := re.match(r"^[-*]\s+(.+)", line):
            document.add_paragraph(bullet[1], style="List Bullet")
        elif line.strip():
            document.add_paragraph(line)
    original = io.BytesIO()
    document.save(original)
    # Keep the archive byte-identical when the candidate is verified and then delivered.
    output = io.BytesIO()
    with (
        zipfile.ZipFile(original) as source,
        zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as result,
    ):
        for name in source.namelist():
            result.writestr(zipfile.ZipInfo(name), source.read(name), zipfile.ZIP_DEFLATED)
    return output.getvalue()


def _colour(value: Any) -> str:
    if isinstance(value, str) and _COLOUR.fullmatch(value):
        return value
    raise HarnessError("Image colors must use six-digit hex values such as #294D78.")


def _scene(content: str):
    from PIL import Image, ImageDraw, ImageFont

    try:
        spec = json.loads(content)
    except ValueError as exc:
        raise HarnessError("The image needs a valid JSON drawing specification.") from exc
    if not isinstance(spec, dict) or not isinstance(spec.get("shapes"), list):
        raise HarnessError("The image needs a background and a shapes list.")
    if not 1 <= len(spec["shapes"]) <= 150:
        raise HarnessError("The image must contain between 1 and 150 shapes.")
    image = Image.new("RGB", (1200, 800), _colour(spec.get("background", "#F4F6FA")))
    draw = ImageDraw.Draw(image)
    for shape in spec["shapes"]:
        if not isinstance(shape, dict):
            raise HarnessError("Each image shape must be an object.")
        kind, box = shape.get("kind"), shape.get("box")
        if (
            not isinstance(box, list)
            or len(box) != 4
            or any(
                type(c) is not int or not 0 <= c <= bound
                for c, bound in zip(box, (1200, 800, 1200, 800), strict=True)
            )
        ):
            raise HarnessError(
                "Each image shape needs four coordinates within the 1200×800 canvas."
            )
        colour = _colour(shape.get("fill", "#14243C"))
        if kind == "line":
            draw.line(box, fill=colour, width=4)
        elif kind in {"rectangle", "ellipse"}:
            (draw.rectangle if kind == "rectangle" else draw.ellipse)(
                _shape_bounds(box), fill=colour
            )
        elif kind == "text" and isinstance(shape.get("text"), str):
            size = shape.get("size", 26)
            if type(size) is not int or not 12 <= size <= 84:
                raise HarnessError("Image text size must be between 12 and 84.")
            draw.text(box[:2], shape["text"][:360], fill=colour, font=ImageFont.load_default(size))
        else:
            raise HarnessError(f"Unsupported or incomplete image shape {kind!r}.")
    return image


def _shape_bounds(box: list[int]) -> tuple[int, int, int, int]:
    left, top, right, bottom = box
    if right <= left or bottom <= top:
        # Some models describe a positioned shape as x, y, width, height.
        right, bottom = min(1200, left + right), min(800, top + bottom)
    if right <= left or bottom <= top:
        raise HarnessError("A rectangle or ellipse needs a positive width and height.")
    return left, top, right, bottom


def _image_bytes(image, suffix: str) -> bytes:
    output = io.BytesIO()
    image.save(output, format=IMAGE_FORMATS[suffix])
    return output.getvalue()


def architecture(diagram: dict, suffix: str = ".png") -> bytes:
    """Draw a legible image from the same validated nodes and connections as the report."""
    from PIL import Image, ImageDraw, ImageFont

    nodes = diagram.get("nodes") or []
    edges = diagram.get("edges") or []
    if not nodes:
        raise HarnessError("The diagram has no components to draw.")
    labels = {node["id"]: str(node["label"]) for node in nodes}
    cards = list(labels.values())
    relations = [
        (labels[edge["from"]], str(edge.get("label") or "Connects to"), labels[edge["to"]])
        for edge in edges
        if edge.get("from") in labels and edge.get("to") in labels
    ]
    width, gap, margin, card_height = 1480, 18, 54, 96
    card_width = (width - margin * 2 - gap * 2) // 3
    relation_top = 239 + ((len(cards) + 2) // 3) * (card_height + gap)
    height = relation_top + (len(relations) * 63 + 90 if relations else 8)
    image = Image.new("RGB", (width, height), "#F0F4F8")
    draw = ImageDraw.Draw(image)
    font = ImageFont.load_default
    draw.rectangle((0, 0, width, 160), fill="#14243C")
    title = "\n".join(textwrap.wrap(str(diagram.get("title") or "Architecture"), width=64))
    draw.multiline_text((margin, 40), title, font=font(42), fill="#FFFFFF", spacing=5)
    draw.text((margin, 185), "Components", font=font(27), fill="#193D52")
    for ix, label in enumerate(cards):
        row, column = divmod(ix, 3)
        x = margin + column * (card_width + gap)
        y = 225 + row * (card_height + gap)
        draw.rounded_rectangle((x, y, x + card_width, y + card_height), 15, fill="#FFFFFF")
        draw.rectangle((x + 16, y + 22, x + 21, y + 73), fill="#1A807C")
        lines = "\n".join(textwrap.wrap(label, width=29))
        draw.multiline_text((x + 35, y + 19), lines, font=font(25), fill="#14243C", spacing=4)
    if relations:
        draw.text((margin, relation_top), "Connections", font=font(27), fill="#193D52")
    for ix, (source, label, target) in enumerate(relations):
        y = relation_top + 50 + ix * 63
        draw.rounded_rectangle((margin, y, width - margin, y + 52), 12, fill="#FFFFFF")
        draw.text(
            (margin + 18, y + 13), textwrap.shorten(source, 40), font=font(20), fill="#14243C"
        )
        draw.text((590, y + 13), textwrap.shorten(label, 30), font=font(20), fill="#1A6663")
        draw.line((905, y + 27, 943, y + 27), fill="#1A6663", width=3)
        draw.polygon(((943, y + 27), (934, y + 21), (934, y + 33)), fill="#1A6663")
        draw.text((957, y + 13), textwrap.shorten(target, 41), font=font(20), fill="#14243C")
    return _image_bytes(image, suffix)
