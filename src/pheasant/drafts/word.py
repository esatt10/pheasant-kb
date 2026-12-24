from __future__ import annotations

import io
from typing import Any

from pheasant.drafts import ADDED_LABEL
from pheasant.drafts.office import plain, settled, stamp_properties
from pheasant.drafts.theme import mark_png, theme
from pheasant.drafts.view import lead, meta, stamp, summary, where


class _Writer:
    def __init__(self, view: dict[str, Any]) -> None:
        from docx import Document
        from docx.shared import Mm

        self.view = view
        self.colours = {k: v.lstrip("#").upper() for k, v in theme()["light"].items()}
        self.font = str(theme()["font"])
        self.document = Document()
        page = self.document.sections[0]
        page.page_width, page.page_height = Mm(210), Mm(297)
        page.left_margin = page.right_margin = Mm(22)
        page.top_margin = page.bottom_margin = Mm(20)
        self._styles()

    def _styles(self) -> None:
        self._style("Normal", 10.5, "text", after=6)
        self._style("Title", 21, "text", bold=True, before=4, after=4)
        self._style("Heading 1", 13, "text", bold=True, before=14, after=4)
        self._style("List Bullet", 10.5, "text", after=3)
        self._style("List Number", 10.5, "text", after=3)
        from docx.oxml.ns import qn

        title = self.document.styles["Title"].element.pPr
        border = title.find(qn("w:pBdr"))
        if border is not None:
            title.remove(border)

    def _style(
        self, name: str, size: float, colour: str, bold: bool | None = None, before=0, after=0
    ) -> None:
        from docx.oxml.ns import qn
        from docx.shared import Pt, RGBColor

        style = self.document.styles[name]
        style.font.name = self.font
        style.font.size = Pt(size)
        style.font.color.rgb = RGBColor.from_string(self.colours[colour])
        fonts = style.element.get_or_add_rPr().get_or_add_rFonts()
        for attribute in [a for a in fonts.attrib if "heme" in a]:
            del fonts.attrib[attribute]
        for attribute in ("w:ascii", "w:hAnsi", "w:eastAsia", "w:cs"):
            fonts.set(qn(attribute), self.font)
        if bold is not None:
            style.font.bold = bold
        style.paragraph_format.space_before = Pt(before)
        style.paragraph_format.space_after = Pt(after)

    def _shade(self, parent: Any, fill: str) -> None:
        from docx.oxml import OxmlElement
        from docx.oxml.ns import qn

        shade = OxmlElement("w:shd")
        shade.set(qn("w:val"), "clear")
        shade.set(qn("w:color"), "auto")
        shade.set(qn("w:fill"), self.colours[fill])
        parent.append(shade)

    def _run(self, paragraph: Any, text: str, size: float | None = None, colour="", bold=None):
        from docx.shared import Pt, RGBColor

        run = paragraph.add_run(plain(text))
        if size:
            run.font.size = Pt(size)
        if colour:
            run.font.color.rgb = RGBColor.from_string(self.colours[colour])
        if bold is not None:
            run.bold = bold
        return run

    def marks(self, paragraph: Any, unit: dict[str, Any]) -> None:
        if unit["origin"] == "added":
            self._run(paragraph, f" ({ADDED_LABEL})", 9, "accent_text", True)
            return
        from docx.oxml import OxmlElement
        from docx.oxml.ns import qn

        for number in unit["citations"]:
            self._run(paragraph, " ")
            run = self._run(paragraph, f"[{number}]", None, "accent_text")
            run.font.superscript = True
            self._shade(run._r.get_or_add_rPr(), "accent_soft")
            link = OxmlElement("w:hyperlink")
            link.set(qn("w:anchor"), f"source_{number}")
            run._r.addprevious(link)
            link.append(run._r)

    def _bookmark(self, paragraph: Any, name: str, number: int) -> None:
        from docx.oxml import OxmlElement
        from docx.oxml.ns import qn

        start, end = OxmlElement("w:bookmarkStart"), OxmlElement("w:bookmarkEnd")
        for element in (start, end):
            element.set(qn("w:id"), str(number))
        start.set(qn("w:name"), name)
        paragraph._p.insert(1 if paragraph._p.pPr is not None else 0, start)
        paragraph._p.append(end)

    def _restarted(self) -> int:
        from docx.oxml.ns import qn

        numbering = self.document.part.numbering_part.element
        style = self.document.styles["List Number"].element
        number = style.pPr.find(qn("w:numPr")).find(qn("w:numId")).get(qn("w:val"))
        abstract = next(
            n for n in numbering.findall(qn("w:num")) if n.get(qn("w:numId")) == number
        ).find(qn("w:abstractNumId"))
        fresh = numbering.add_num(int(abstract.get(qn("w:val"))))
        fresh.add_lvlOverride(ilvl=0).add_startOverride(1)
        return int(fresh.numId)

    def _items(self, block: dict[str, Any]) -> None:
        number = self._restarted() if block["type"] == "steps" else None
        for unit in block["sentences"]:
            style = "List Number" if number is not None else "List Bullet"
            paragraph = self.document.add_paragraph(plain(unit["text"]), style)
            if number is not None:
                properties = paragraph._p.get_or_add_pPr().get_or_add_numPr()
                properties.get_or_add_ilvl().val = 0
                properties.get_or_add_numId().val = number
            self.marks(paragraph, unit)

    def _table(self, block: dict[str, Any]) -> None:
        from docx.oxml import OxmlElement
        from docx.oxml.ns import qn
        from docx.shared import Pt

        table = self.document.add_table(1, len(block["columns"]))
        table.style = "Table Grid"
        borders = OxmlElement("w:tblBorders")
        for edge in ("top", "left", "bottom", "right", "insideH", "insideV"):
            line = OxmlElement(f"w:{edge}")
            for key, value in (("val", "single"), ("sz", "4"), ("color", self.colours["border"])):
                line.set(qn(f"w:{key}"), value)
            borders.append(line)
        table._tbl.tblPr.append(borders)
        repeat = OxmlElement("w:tblHeader")
        repeat.set(qn("w:val"), "true")
        table.rows[0]._tr.get_or_add_trPr().append(repeat)
        for cell, name in zip(table.rows[0].cells, block["columns"], strict=True):
            self._run(cell.paragraphs[0], name, bold=True)
            self._shade(cell._tc.get_or_add_tcPr(), "sunken")
        for unit in block["sentences"]:
            row = table.add_row()
            keep = OxmlElement("w:cantSplit")
            row._tr.get_or_add_trPr().append(keep)
            for cell, text in zip(row.cells, unit["cells"], strict=False):
                self._run(cell.paragraphs[0], text)
            self.marks(row.cells[-1].paragraphs[0], unit)
        for row in table.rows:
            for cell in row.cells:
                cell.paragraphs[0].paragraph_format.space_after = Pt(2)
        self.document.add_paragraph().paragraph_format.space_after = Pt(2)

    def block(self, block: dict[str, Any]) -> None:
        if block["type"] == "table":
            self._table(block)
        elif block["type"] == "paragraph":
            paragraph = self.document.add_paragraph()
            for place, unit in enumerate(block["sentences"]):
                self._run(paragraph, (" " if place else "") + unit["text"])
                self.marks(paragraph, unit)
        elif block["type"] == "code":
            unit = block["sentences"][0]
            paragraph = self.document.add_paragraph()
            self._shade(paragraph._p.get_or_add_pPr(), "sunken")
            run = self._run(paragraph, unit["text"], 9.5)
            run.font.name = "Consolas"
            self.marks(paragraph, unit)
        else:
            self._items(block)

    def _page_number(self, paragraph: Any) -> None:
        from docx.oxml import OxmlElement
        from docx.oxml.ns import qn

        for field in ("PAGE", "NUMPAGES"):
            if field == "NUMPAGES":
                self._run(paragraph, " of ", 9, "soft")
            element = OxmlElement("w:fldSimple")
            element.set(qn("w:instr"), field)
            run = self._run(paragraph, "1", 9, "soft")
            run._r.addprevious(element)
            element.append(run._r)

    def write(self) -> bytes:
        from docx.shared import Mm

        view = self.view
        brand = self.document.add_paragraph()
        picture = brand.add_run().add_picture(io.BytesIO(mark_png()), width=Mm(8))
        picture._inline.docPr.set("descr", "pheasant mark")
        self._run(brand, "  pheasant", bold=True)
        self.document.add_paragraph(plain(view["title"]), "Title")
        self._run(self.document.add_paragraph(), meta(view), 9, "soft")
        found = lead(view)
        if found:
            paragraph = self.document.add_paragraph()
            self._shade(paragraph._p.get_or_add_pPr(), "sunken")
            for name, value in found:
                self._run(paragraph, f"{name}: ", bold=True)
                self._run(paragraph, f"{value}. ")
        for section in view["sections"]:
            if section["blocks"]:
                self.document.add_paragraph(plain(section["heading"]), "Heading 1")
                for block in section["blocks"]:
                    self.block(block)
        if view["not_covered"]:
            self.document.add_paragraph("Not covered by the sources", "Heading 1")
            for gap in view["not_covered"]:
                paragraph = self.document.add_paragraph(style="List Bullet")
                self._run(paragraph, f"{gap['section']}: ", bold=True)
                self._run(paragraph, gap["text"])
        if view["citations"]:
            self.document.add_paragraph("Sources", "Heading 1")
            for citation in view["citations"]:
                paragraph = self.document.add_paragraph()
                self._run(paragraph, f"{citation['index']}. {where(citation)}")
                self._bookmark(paragraph, f"source_{citation['index']}", citation["index"])
        self._run(self.document.add_paragraph(), summary(view), 9.5, "soft")
        self._run(self.document.add_paragraph(), stamp(view), 9, "soft")
        foot = self.document.sections[0].footer.paragraphs[0]
        self._run(foot, f"{view['knowledge_base']}\t\t", 9, "soft")
        self._page_number(foot)
        stamp_properties(self.document.core_properties, view, stamp(view))
        out = io.BytesIO()
        self.document.save(out)
        return settled(out.getvalue())


def docx_file(view: dict[str, Any]) -> bytes:
    return _Writer(view).write()
