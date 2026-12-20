from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass
from statistics import median

from pheasant.ingestion.math_layout import Atom, Rule, layout_to_tex
from pheasant.ingestion.pdf_regions import (
    _TALL,
    Glyph,
    Region,
    _absorb_rows,
    _bold,
    _find_regions,
    _italic,
    _merge_bands,
)
from pheasant.ingestion.tex_symbols import (
    BIG_OPERATORS,
    byte_code,
    decode_glyph,
    font_reads_codes,
    is_math_char,
    is_math_font,
    tex_font_family,
    unshift_bakoma,
)

MATH_VERSION = "1"


_OMX_BOX = {
    **{code: (0.04, 1.16) for code in range(0x00, 0x10)},
    **{code: (0.04, 1.76) for code in (0x10, 0x11)},
    **{code: (0.04, 2.36) for code in range(0x12, 0x20)},
    **{code: (0.04, 2.96) for code in range(0x20, 0x30)},
    **{code: (0.0, 1.8) for code in range(0x30, 0x44)},
    **{code: (0.0, 1.0) for code in range(0x44, 0x58)},
    **{code: (0.0, 1.4) for code in range(0x58, 0x62)},
    0x52: (0.0, 1.11), 0x5A: (0.0, 2.22), 0x48: (0.0, 1.11), 0x49: (0.0, 2.22),
    0x70: (0.04, 1.16), 0x71: (0.04, 1.76), 0x72: (0.04, 2.36), 0x73: (0.04, 2.96),
}  # fmt: skip


def _decode(glyphs: list[Glyph]) -> None:
    chars: dict[str, list[str]] = defaultdict(list)
    for glyph in glyphs:
        chars[glyph.font].append(glyph.char)
    reads = {
        font: font_reads_codes(tex_font_family(font), "".join(seen), font)
        for font, seen in chars.items()
    }
    for glyph in glyphs:
        reads_codes = reads[glyph.font]
        glyph.tex = "" if glyph.space else decode_glyph(glyph.char, glyph.font, reads_codes)
        height, depth = 0.72, 0.22
        family = tex_font_family(glyph.font)
        if family == "omx":
            code = glyph.code if glyph.code is not None else byte_code(glyph.char)
            if code is not None and (reads_codes or ord(glyph.char) < 0x20):
                height, depth = _OMX_BOX.get(unshift_bakoma(code), (0.04, 1.16))
            else:
                height, depth = (0.0, 1.4)
        elif family == "oms" and glyph.tex == "RADICAL":
            height, depth = 0.04, 0.96
        glyph.top = glyph.baseline - height * glyph.size
        glyph.bottom = glyph.baseline + depth * glyph.size
        if family is None and glyph.box_top is not None and glyph.box_bottom is not None:
            if glyph.tex in _TALL or glyph.tex in BIG_OPERATORS or glyph.tex == "RADICAL":
                glyph.top = min(glyph.top, glyph.box_top)
                glyph.bottom = max(glyph.bottom, glyph.box_bottom)


def _classify(region: Region, glyphs: list[Glyph]) -> None:
    members = set(map(id, region.glyphs))
    top = min(g.top for g in region.glyphs)
    bottom = max(g.bottom for g in region.glyphs)
    x1 = max(g.x1 for g in region.glyphs)
    size = median(g.size for g in region.glyphs)
    others = [
        g for g in glyphs
        if id(g) not in members and not g.space and g.bottom > top + 0.3 * size
        and g.top < bottom - 0.3 * size
    ]  # fmt: skip
    if not others:
        region.display = True
        return
    tag = [g for g in others if g.x0 > x1 + 1.5 * size]
    text = "".join(g.char for g in sorted(tag, key=lambda g: g.x0))
    if len(tag) == len(others) and re.fullmatch(r"\(\s*[\w.\-]{1,8}\s*\)", text):
        region.display = True
        region.tag = tag


def _atom(glyph: Glyph, text: bool = False) -> Atom:
    tex = glyph.tex
    if len(tex) == 1 and tex.isalpha() and _bold(glyph) and not is_math_font(glyph.font):
        tex = r"\mathbf{" + tex + "}"
    return Atom(
        tex=tex,
        x0=glyph.x0,
        x1=glyph.x1,
        top=glyph.top,
        bottom=glyph.bottom,
        baseline=glyph.baseline,
        size=glyph.size,
        upright=not _italic(glyph) and not is_math_font(glyph.font),
        limits=glyph.tex in BIG_OPERATORS,
        text=text,
    )


def _clean(tex: str) -> str:
    tex = tex.replace("RADICAL", r"\sqrt{}")
    tex = re.sub(r"\\not\s*=", r"\\neq ", tex)
    tex = re.sub(r"\\not\s*\\in(?![A-Za-z])", r"\\notin ", tex)
    tex = re.sub(r"(ACCENT|PIECE):\\?[A-Za-z]*\{?", "", tex)
    tex = re.sub(r"\s+", " ", tex).strip()
    depth = 0
    for char in re.sub(r"\\[{}]", "", tex):
        depth += {"{": 1, "}": -1}.get(char, 0)
        if depth < 0:
            return ""
    return tex + "}" * depth


def _region_tex(region: Region) -> str:
    atoms = [_atom(g, id(g) in region.text) for g in region.glyphs]
    tex = _clean(layout_to_tex(atoms, region.rules))
    if region.tag:
        label = "".join(g.char for g in sorted(region.tag, key=lambda g: g.x0)).strip("() ")
        tex += r" \tag{" + label + "}"
    return tex


def _anchor(region: Region) -> Glyph:
    def under(rule: Rule, glyph: Glyph) -> bool:
        centre = (glyph.x0 + glyph.x1) / 2
        return (
            rule.x0 - 0.5 <= centre <= rule.x1 + 0.5
            and abs(glyph.baseline - rule.y) <= 1.6 * glyph.size
        )

    bars = [
        rule for rule in region.rules
        if any(under(rule, g) and g.baseline < rule.y for g in region.glyphs)
        and any(under(rule, g) and g.baseline > rule.y + 0.3 * g.size for g in region.glyphs)
    ]  # fmt: skip

    def stacked(glyph: Glyph) -> bool:
        return any(under(rule, glyph) for rule in bars)

    level = [g for g in region.glyphs if not stacked(g)] or region.glyphs
    biggest = max(g.size for g in level)
    level = [g for g in level if g.size >= 0.8 * biggest]
    ordinary = [g for g in level if g.tex not in _TALL and g.tex != "RADICAL"] or level
    weights: dict[int, float] = defaultdict(float)
    for glyph in ordinary:
        weights[round(glyph.baseline)] += glyph.x1 - glyph.x0
    main = max(weights.items(), key=lambda item: item[1])[0]
    on_main = [g for g in ordinary if abs(g.baseline - main) <= 0.25 * g.size] or level
    return min(on_main, key=lambda g: (g.x0, g.order))


def page_may_hold_math(text: str, fonts: list[str]) -> bool:
    return any(is_math_font(font) for font in fonts) or any(
        is_math_char(char) or char < " " and char not in "\n\t" for char in text
    )


def find_equations(glyphs: list[Glyph], rules: list[Rule]) -> list[Region]:
    _decode(glyphs)
    found, mathlike = _find_regions(glyphs, rules)
    regions = _absorb_rows(_merge_bands(found, glyphs, mathlike), glyphs)
    for region in regions:
        _classify(region, glyphs)
        region.tex = _region_tex(region)
        region.anchor = _anchor(region)
    return [region for region in regions if region.tex]


def rewrite_page(glyphs: list[Glyph], rules: list[Rule]) -> str | None:
    regions = find_equations(glyphs, rules)
    if not regions:
        return None
    owner: dict[int, Region] = {}
    for region in regions:
        for glyph in [*region.glyphs, *region.tag]:
            owner[id(glyph)] = region
    lines: dict[int, list[Glyph]] = defaultdict(list)
    for glyph in sorted(glyphs, key=lambda g: g.order):
        lines[glyph.line].append(glyph)
    out: list[_Line] = []
    for line in lines.values():
        current = _Line()
        for position, glyph in enumerate(line):
            region = owner.get(id(glyph))
            if region is None:
                if glyph.space and _inside(line, position, owner):
                    continue
                char = glyph.char if glyph.plain is None else glyph.plain
                current.add(char, glyph.x0, glyph.x1, glyph.baseline, glyph.size)
                continue
            if glyph is not region.anchor:
                continue
            x0 = min(g.x0 for g in region.glyphs)
            x1 = max(g.x1 for g in region.glyphs)
            if region.display:
                current.display = True
                current.add("\n$$" + region.tex + "$$\n", x0, x1, glyph.baseline, glyph.size)
            else:
                current.math = True
                current.add("$" + region.tex + "$", x0, x1, glyph.baseline, glyph.size)
        if current.text.strip():
            if out and out[-1].continued_by(current):
                out[-1].extend(current)
            else:
                out.append(current)
    return "\n".join(line.text for line in out)


@dataclass
class _Line:
    text: str = ""
    x0: float | None = None
    x1: float = 0.0
    first_baseline: float = 0.0
    last_baseline: float = 0.0
    size: float = 10.0
    math: bool = False
    display: bool = False

    def add(self, text: str, x0: float, x1: float, baseline: float, size: float) -> None:
        if self.x0 is None and not text.strip():
            self.text += text
            return
        if self.x0 is None:
            self.x0, self.first_baseline, self.size = x0, baseline, size
        self.text += text
        self.x1 = max(self.x1, x1)
        self.last_baseline = baseline

    def continued_by(self, other: _Line) -> bool:
        if self.display or other.display or not (self.math or other.math) or other.x0 is None:
            return False
        same = abs(other.first_baseline - self.last_baseline) <= 0.35 * max(self.size, other.size)
        return same and other.x0 >= self.x1 - 2

    def extend(self, other: _Line) -> None:
        head, tail = self.text.rstrip(), other.text.lstrip()
        joiner = "" if tail[:1] in ".,;:)" or head.endswith("(") else " "
        self.text = head + joiner + tail
        self.x1 = max(self.x1, other.x1)
        self.last_baseline = other.last_baseline
        self.math = self.math or other.math


def _inside(line: list[Glyph], position: int, owner: dict[int, Region]) -> bool:
    before = next((g for g in reversed(line[:position]) if not g.space), None)
    after = next((g for g in line[position + 1 :] if not g.space), None)
    if before is None or after is None:
        return False
    region = owner.get(id(before))
    return region is not None and owner.get(id(after)) is region
