from __future__ import annotations

import io
import math
from typing import Any

from pheasant.drafts import ADDED_LABEL
from pheasant.drafts.office import plain, settled, stamp_properties
from pheasant.drafts.theme import mark_png, theme
from pheasant.drafts.view import lead, meta, section_numbers, stamp, summary, where

BODY = 24
SMALLEST = 20
WIDTH_MM = 298.0
BODY_TOP_MM = 52.0
BODY_MM = 112.0
MAX_COLUMNS = 5
POINT_MM = 0.3528


def marks(unit: dict[str, Any]) -> str:
    if unit["origin"] == "added":
        return f" ({ADDED_LABEL})"
    return "".join(f" [{number}]" for number in unit["citations"])


def lines_for(text: str, size: float, width_mm: float) -> int:
    per_line = max(8, int(width_mm / (size * 0.56 * POINT_MM)))
    return sum(max(1, math.ceil(len(part) / per_line)) for part in text.split("\n"))


def height_of(text: str, size: float, width_mm: float, after: float = 10) -> float:
    return lines_for(text, size, width_mm) * size * 1.25 * POINT_MM + after * POINT_MM


def cut(text: str, size: float, width_mm: float, room: float) -> list[str]:
    if height_of(text, size, width_mm) <= room:
        return [text]
    parts, current = [], ""
    for word in text.split(" "):
        trial = f"{current} {word}".strip()
        if current and height_of(trial, size, width_mm) > room:
            parts.append(current)
            current = word
        else:
            current = trial
    return [*parts, current] if current else parts


def pages_of(items: list[tuple[str, dict[str, Any] | None]], size: float) -> list[list[Any]]:
    pages: list[list[Any]] = [[]]
    used = 0.0
    for text, unit in items:
        for piece in cut(text, size, WIDTH_MM, BODY_MM):
            tall = height_of(piece, size, WIDTH_MM)
            if pages[-1] and used + tall > BODY_MM:
                pages.append([])
                used = 0.0
            pages[-1].append((piece, unit))
            used += tall
    return [page for page in pages if page]


class _Deck:
    def __init__(self, view: dict[str, Any]) -> None:
        from pptx import Presentation
        from pptx.util import Mm

        self.view = view
        self.light = theme()["light"]
        self.deck = Presentation()
        self.deck.slide_width, self.deck.slide_height = Mm(338.7), Mm(190.5)

    def _colour(self, name: str) -> Any:
        from pptx.dml.color import RGBColor

        return RGBColor.from_string(self.light[name].lstrip("#").upper())

    def _say(
        self, frame: Any, text: str, size: float, colour: str, *, bold=False, first=False, after=10
    ) -> Any:
        from pptx.util import Pt

        paragraph = frame.paragraphs[0] if first else frame.add_paragraph()
        run = paragraph.add_run()
        run.text = plain(text)
        run.font.size = Pt(size)
        run.font.bold = bold
        run.font.name = str(theme()["font"])
        run.font.color.rgb = self._colour(colour)
        paragraph.space_after = Pt(after)
        return paragraph

    def _box(self, slide: Any, left: float, top: float, width: float, height: float) -> Any:
        from pptx.util import Mm

        frame = slide.shapes.add_textbox(Mm(left), Mm(top), Mm(width), Mm(height)).text_frame
        frame.word_wrap = True
        return frame

    def _mark(self, slide: Any, left: float, top: float, size: float) -> None:
        from pptx.util import Mm

        picture = slide.shapes.add_picture(io.BytesIO(mark_png()), Mm(left), Mm(top), Mm(size))
        picture._element.nvPicPr.cNvPr.set("descr", "pheasant mark")

    def slide(self, title: str, footer: str, *, cover: bool = False) -> Any:
        from pptx.enum.text import MSO_ANCHOR, PP_ALIGN
        from pptx.util import Mm

        slide = self.deck.slides.add_slide(self.deck.slide_layouts[5])
        slide.background.fill.solid()
        slide.background.fill.fore_color.rgb = self._colour("accent" if cover else "bg")
        shape = slide.shapes.title
        shape.left, shape.width = Mm(20), Mm(WIDTH_MM)
        shape.top, shape.height = (Mm(48), Mm(56)) if cover else (Mm(14), Mm(34))
        frame = shape.text_frame
        frame.word_wrap = True
        frame.vertical_anchor = MSO_ANCHOR.BOTTOM if cover else MSO_ANCHOR.TOP
        size = 36 if cover else 30
        size = size if len(title) <= 80 else 28 if len(title) <= 120 else 24
        paragraph = self._say(
            frame, title, size, "sunken" if cover else "text", bold=True, first=True, after=0
        )
        paragraph.alignment = PP_ALIGN.LEFT
        if not cover:
            self._mark(slide, 20, 172, 9)
            self._say(self._box(slide, 31, 172, 287, 10), footer[:150], 12, "soft", first=True)
        return slide

    def _notes(self, slide: Any, text: str) -> None:
        slide.notes_slide.notes_text_frame.text = plain(text)

    def cover(self) -> None:
        slide = self.slide(self.view["title"], "", cover=True)
        self._mark(slide, 20, 18, 22)
        self._say(self._box(slide, 45, 21, 90, 14), "pheasant", 24, "sunken", bold=True, first=True)
        frame = self._box(slide, 20, 110, 290, 50)
        rows = [f"{name}: {value}" for name, value in lead(self.view)]
        for place, text in enumerate(rows):
            self._say(frame, text, 20, "sunken", first=place == 0)
        self._say(frame, meta(self.view), 14, "sunken", first=not rows)
        self._notes(slide, stamp(self.view))

    def _table_pages(self, block: dict[str, Any]) -> list[list[dict[str, Any]]]:
        width = WIDTH_MM / len(block["columns"]) - 6
        head = max(height_of(name, SMALLEST, width, 14) for name in block["columns"])
        pages: list[list[dict[str, Any]]] = [[]]
        used = head
        for unit in block["sentences"]:
            cells = [*unit["cells"][:-1], unit["cells"][-1] + marks(unit)]
            tall = max(height_of(cell, SMALLEST, width, 14) for cell in cells)
            if pages[-1] and used + tall > BODY_MM:
                pages.append([])
                used = head
            pages[-1].append(unit)
            used += tall
        return pages

    def _fits(self, block: dict[str, Any]) -> bool:
        if len(block["columns"]) > MAX_COLUMNS:
            return False
        width = WIDTH_MM / len(block["columns"]) - 6
        return all(
            height_of(cell + marks(unit), SMALLEST, width, 14) < BODY_MM * 0.7
            for unit in block["sentences"]
            for cell in unit["cells"]
        )

    def _table(self, slide: Any, block: dict[str, Any], rows: list[dict[str, Any]]) -> None:
        from pptx.util import Mm

        grid = slide.shapes.add_table(
            len(rows) + 1, len(block["columns"]), Mm(20), Mm(BODY_TOP_MM), Mm(WIDTH_MM), Mm(30)
        ).table
        grid._tbl.tblPr.set("bandRow", "0")
        written = [
            block["columns"],
            *([*u["cells"][:-1], u["cells"][-1] + marks(u)] for u in rows),
        ]
        for place, row in enumerate(written):
            for column, text in enumerate(row):
                cell = grid.cell(place, column)
                cell.fill.solid()
                cell.fill.fore_color.rgb = self._colour("sunken" if place == 0 else "bg")
                self._say(
                    cell.text_frame, text, SMALLEST, "text", bold=place == 0, first=True, after=0
                )

    def section(self, section: dict[str, Any]) -> None:
        by_index = {c["index"]: c for c in self.view["citations"]}
        footer = "   ".join(
            f"[{number}] {by_index[number].get('path') or by_index[number].get('source')}"
            for number in section_numbers(section)
            if number in by_index
        )
        footer = footer or str(self.view["knowledge_base"])
        notes = "\n".join(
            f"{unit['text']}{marks(unit)}"
            for block in section["blocks"]
            for unit in block["sentences"]
        )
        parts: list[tuple[str, Any, Any]] = []
        waiting: list[tuple[str, dict[str, Any] | None]] = []

        def flush() -> None:
            if waiting:
                parts.extend(("text", None, page) for page in pages_of(waiting, BODY))
                waiting.clear()

        for block in section["blocks"]:
            if block["type"] == "table" and self._fits(block):
                flush()
                parts.extend(("table", block, rows) for rows in self._table_pages(block))
                continue
            for number, unit in enumerate(block["sentences"], 1):
                ordered = block["type"] == "steps"
                lead_in = f"{number}.  " if ordered else "•  " if block["type"] == "list" else ""
                waiting.append((f"{lead_in}{unit['text']}{marks(unit)}", unit))
        flush()
        for place, (kind, block, rows) in enumerate(parts, 1):
            title = section["heading"]
            if len(parts) > 1:
                title = f"{title} ({place} of {len(parts)})"
            slide = self.slide(title, footer)
            if kind == "table":
                self._table(slide, block, rows)
            else:
                frame = self._box(slide, 20, BODY_TOP_MM, WIDTH_MM, BODY_MM)
                for line, (text, unit) in enumerate(rows):
                    cited = bool(unit and unit["citations"])
                    self._say(frame, text, BODY, "text" if cited else "soft", first=line == 0)
            self._notes(slide, notes)

    def closing(self) -> None:
        view = self.view
        items: list[tuple[str, dict[str, Any] | None]] = [(summary(view), None)]
        items += [(f"Not covered, {g['section']}: {g['text']}", None) for g in view["not_covered"]]
        items += [(f"[{c['index']}] {where(c)}", None) for c in view["citations"]]
        pages = pages_of(items, SMALLEST)
        for place, rows in enumerate(pages, 1):
            title = "What the sources back, and what they don't"
            title = f"{title} ({place} of {len(pages)})" if len(pages) > 1 else title
            slide = self.slide(title, str(view["knowledge_base"]))
            frame = self._box(slide, 20, BODY_TOP_MM, WIDTH_MM, BODY_MM)
            for line, (text, _unit) in enumerate(rows):
                self._say(frame, text, SMALLEST, "text", first=line == 0)
            self._notes(slide, stamp(view))

    def write(self) -> bytes:
        self.cover()
        for section in self.view["sections"]:
            if section["blocks"]:
                self.section(section)
        self.closing()
        stamp_properties(self.deck.core_properties, self.view, stamp(self.view))
        out = io.BytesIO()
        self.deck.save(out)
        return settled(out.getvalue())


def pptx_file(view: dict[str, Any]) -> bytes:
    return _Deck(view).write()
