from __future__ import annotations

import io
import logging
import re
import xml.etree.ElementTree as ET
import zipfile
from collections.abc import Iterator

logger = logging.getLogger(__name__)

MAX_MEMBER_BYTES = 32 * 1024 * 1024
MAX_TOTAL_CHARS = 8 * 1024 * 1024

_EPUB_HEAD = re.compile(rb"<head\b.*?</head\s*>", re.IGNORECASE | re.DOTALL)
MAX_SHEET_ROWS = 200_000


def _local(tag: str) -> str:
    return tag.rpartition("}")[2]


def _read_member(archive: zipfile.ZipFile, name: str) -> bytes | None:
    try:
        info = archive.getinfo(name)
    except KeyError:
        return None
    if info.file_size > MAX_MEMBER_BYTES:
        logger.warning("skipping oversized archive member %s (%d bytes)", name, info.file_size)
        return None
    try:
        with archive.open(info) as handle:
            return handle.read(MAX_MEMBER_BYTES + 1)[:MAX_MEMBER_BYTES]
    except (zipfile.BadZipFile, OSError, RuntimeError) as exc:
        logger.debug("archive member %s unreadable: %s", name, exc)
        return None


def _parse_member(archive: zipfile.ZipFile, name: str) -> ET.Element | None:
    raw = _read_member(archive, name)
    if raw is None:
        return None
    try:
        return ET.fromstring(raw)
    except ET.ParseError as exc:
        logger.debug("archive member %s is not parseable XML: %s", name, exc)
        return None


def _numbered(names: Iterator[str] | list[str], pattern: str) -> list[str]:
    matcher = re.compile(pattern)
    found: list[tuple[int, str]] = []
    for name in names:
        match = matcher.fullmatch(name)
        if match:
            found.append((int(match.group(1)), name))
    return [name for _index, name in sorted(found)]


def _shape_text(root: ET.Element) -> list[str]:
    lines: list[str] = []
    for paragraph in root.iter():
        if _local(paragraph.tag) != "p":
            continue
        runs = [node.text or "" for node in paragraph.iter() if _local(node.tag) == "t"]
        text = "".join(runs).strip()
        if text:
            lines.append(text)
    return lines


def extract_pptx_text(content: bytes) -> str:
    try:
        archive = zipfile.ZipFile(io.BytesIO(content))
    except (zipfile.BadZipFile, OSError) as exc:
        logger.debug("PPTX archive unreadable: %s", exc)
        return ""

    with archive:
        names = archive.namelist()
        blocks: list[str] = []
        for slide in _numbered(names, r"ppt/slides/slide(\d+)\.xml"):
            root = _parse_member(archive, slide)
            if root is None:
                continue
            lines = _shape_text(root)
            for notes in _notes_for_slide(archive, slide):
                notes_root = _parse_member(archive, notes)
                if notes_root is not None:
                    lines.extend(_shape_text(notes_root))
            if lines:
                blocks.append("\n".join(lines))
    return "\n\n".join(blocks)[:MAX_TOTAL_CHARS]


def _notes_for_slide(archive: zipfile.ZipFile, slide: str) -> list[str]:
    prefix, _, base = slide.rpartition("/")
    rels_name = f"{prefix}/_rels/{base}.rels"
    root = _parse_member(archive, rels_name)
    if root is None:
        return []
    out: list[str] = []
    for node in root.iter():
        if _local(node.tag) != "Relationship":
            continue
        target = node.get("Target") or ""
        if "notesSlide" not in target:
            continue
        resolved = _resolve_relative(prefix, target)
        if resolved:
            out.append(resolved)
    return out


def _resolve_relative(base_dir: str, target: str) -> str | None:
    if target.startswith("/"):
        return target.lstrip("/")
    parts = [p for p in base_dir.split("/") if p] if base_dir else []
    for segment in target.split("/"):
        if segment in ("", "."):
            continue
        if segment == "..":
            if not parts:
                return None
            parts.pop()
        else:
            parts.append(segment)
    return "/".join(parts) or None


def _shared_strings(archive: zipfile.ZipFile) -> list[str]:
    root = _parse_member(archive, "xl/sharedStrings.xml")
    if root is None:
        return []
    strings: list[str] = []
    for item in root:
        if _local(item.tag) != "si":
            continue
        strings.append("".join(n.text or "" for n in item.iter() if _local(n.tag) == "t"))
    return strings


def _workbook_sheets(archive: zipfile.ZipFile) -> list[tuple[str, str]]:
    workbook = _parse_member(archive, "xl/workbook.xml")
    rels = _parse_member(archive, "xl/_rels/workbook.xml.rels")
    targets: dict[str, str] = {}
    if rels is not None:
        for node in rels.iter():
            if _local(node.tag) != "Relationship":
                continue
            rel_id = node.get("Id")
            target = node.get("Target") or ""
            if rel_id and target:
                resolved = _resolve_relative("xl", target)
                if resolved:
                    targets[rel_id] = resolved

    sheets: list[tuple[str, str]] = []
    if workbook is not None:
        for node in workbook.iter():
            if _local(node.tag) != "sheet":
                continue
            name = node.get("name") or ""
            rel_id = next(
                (v for k, v in node.attrib.items() if _local(k) == "id"),
                None,
            )
            member = targets.get(rel_id or "")
            if member and member in archive.namelist():
                sheets.append((name, member))
    if sheets:
        return sheets
    return [("", n) for n in _numbered(archive.namelist(), r"xl/worksheets/sheet(\d+)\.xml")]


def extract_xlsx_text(content: bytes) -> str:
    try:
        archive = zipfile.ZipFile(io.BytesIO(content))
    except (zipfile.BadZipFile, OSError) as exc:
        logger.debug("XLSX archive unreadable: %s", exc)
        return ""

    with archive:
        strings = _shared_strings(archive)
        blocks: list[str] = []
        for name, member in _workbook_sheets(archive):
            root = _parse_member(archive, member)
            if root is None:
                continue
            lines: list[str] = [name] if name else []
            rows = 0
            for row in root.iter():
                if _local(row.tag) != "row":
                    continue
                rows += 1
                if rows > MAX_SHEET_ROWS:
                    logger.warning("sheet %s exceeds %d rows; truncating", member, MAX_SHEET_ROWS)
                    break
                cells = [_cell_text(cell, strings) for cell in row if _local(cell.tag) == "c"]
                line = "\t".join(c for c in cells if c)
                if line.strip():
                    lines.append(line)
            if lines:
                blocks.append("\n".join(lines))
    return "\n\n".join(blocks)[:MAX_TOTAL_CHARS]


def _cell_text(cell: ET.Element, strings: list[str]) -> str:
    kind = cell.get("t") or "n"
    if kind == "inlineStr":
        return "".join(n.text or "" for n in cell.iter() if _local(n.tag) == "t").strip()
    value = next((n.text or "" for n in cell if _local(n.tag) == "v"), "")
    if kind == "s":
        try:
            return strings[int(value)]
        except (ValueError, IndexError):
            return ""
    return value.strip()


def extract_epub_text(content: bytes) -> str:
    from pheasant.ingestion.extractor import extract_html_text

    try:
        archive = zipfile.ZipFile(io.BytesIO(content))
    except (zipfile.BadZipFile, OSError) as exc:
        logger.debug("EPUB archive unreadable: %s", exc)
        return ""

    with archive:
        members = _epub_spine(archive) or _epub_fallback(archive)
        blocks: list[str] = []
        total = 0
        for member in members:
            raw = _read_member(archive, member)
            if raw is None:
                continue
            text = extract_html_text(_EPUB_HEAD.sub(b"", raw))
            if not text.strip():
                continue
            blocks.append(text)
            total += len(text)
            if total >= MAX_TOTAL_CHARS:
                break
    return "\n\n".join(blocks)[:MAX_TOTAL_CHARS]


def _epub_spine(archive: zipfile.ZipFile) -> list[str]:
    container = _parse_member(archive, "META-INF/container.xml")
    if container is None:
        return []
    opf_path = next(
        (
            node.get("full-path")
            for node in container.iter()
            if _local(node.tag) == "rootfile" and node.get("full-path")
        ),
        None,
    )
    if not opf_path:
        return []
    opf = _parse_member(archive, opf_path)
    if opf is None:
        return []
    opf_dir = opf_path.rpartition("/")[0]

    manifest: dict[str, str] = {}
    for node in opf.iter():
        if _local(node.tag) != "item":
            continue
        item_id = node.get("id")
        href = node.get("href")
        media = node.get("media-type") or ""
        if not item_id or not href:
            continue
        if "html" not in media and not href.lower().endswith((".xhtml", ".html", ".htm")):
            continue
        resolved = _resolve_relative(opf_dir, href)
        if resolved:
            manifest[item_id] = resolved

    ordered: list[str] = []
    for node in opf.iter():
        if _local(node.tag) != "itemref":
            continue
        member = manifest.get(node.get("idref") or "")
        if member and member not in ordered:
            ordered.append(member)
    return ordered


def _epub_fallback(archive: zipfile.ZipFile) -> list[str]:
    return sorted(
        name
        for name in archive.namelist()
        if name.lower().endswith((".xhtml", ".html", ".htm"))
        and not name.lower().endswith(("toc.xhtml", "nav.xhtml"))
    )


_RTF_SKIP_DESTINATIONS = frozenset(
    {
        "fonttbl",
        "colortbl",
        "stylesheet",
        "listtable",
        "listoverridetable",
        "info",
        "pict",
        "object",
        "objdata",
        "themedata",
        "colorschememapping",
        "latentstyles",
        "datastore",
        "rsidtbl",
        "generator",
        "xmlnstbl",
        "filetbl",
        "revtbl",
        "protusertbl",
        "userprops",
        "fchars",
        "lchars",
        "bkmkstart",
        "bkmkend",
        "upr",
        "falt",
        "panose",
        "fname",
    }
)

_RTF_BREAKS = {"par", "line", "sect", "page", "row", "softline"}
_RTF_TABS = {"tab", "cell"}

_RTF_TOKEN = re.compile(r"\\([a-zA-Z]+)(-?\d+)?[ ]?|\\'([0-9a-fA-F]{2})|\\(.)|([{}])|([^\\{}]+)")


def extract_rtf_text(content: bytes) -> str:
    head = content[:1024].lstrip(b"\xef\xbb\xbf \t\r\n")
    if not head.startswith(b"{\\rtf"):
        logger.debug("not an RTF document (missing {\\rtf signature))")
        return ""

    text = content.decode("latin-1", errors="ignore")
    out: list[str] = []
    stack: list[tuple[bool, int]] = []
    skip = False
    uc = 1
    skip_chars = 0
    expect_destination = False

    for match in _RTF_TOKEN.finditer(text):
        word, param, hexval, escaped, brace, literal = match.groups()

        if brace == "{":
            stack.append((skip, uc))
            expect_destination = True
            continue
        if brace == "}":
            if stack:
                skip, uc = stack.pop()
            skip_chars = 0
            expect_destination = False
            continue

        if word is not None:
            if word == "u" and param is not None:
                was_destination = expect_destination
                expect_destination = False
                if not skip:
                    try:
                        code = int(param)
                    except ValueError:
                        code = -1
                    if code < 0:
                        code += 0x10000
                    if 0 <= code <= 0x10FFFF:
                        out.append(chr(code))
                    skip_chars = uc
                del was_destination
                continue
            if word == "uc" and param is not None:
                try:
                    uc = max(0, int(param))
                except ValueError:
                    uc = 1
                expect_destination = False
                continue
            if word == "bin" and param is not None:
                expect_destination = False
                continue
            if expect_destination and word in _RTF_SKIP_DESTINATIONS:
                skip = True
            expect_destination = False
            if skip:
                continue
            if word in _RTF_BREAKS:
                out.append("\n")
            elif word in _RTF_TABS:
                out.append("\t")
            skip_chars = 0
            continue

        if escaped is not None:
            if escaped == "*":
                skip = True
                expect_destination = False
                continue
            expect_destination = False
            if not skip and escaped in ("\\", "{", "}"):
                out.append(escaped)
            elif not skip and escaped in ("\n", "\r"):
                out.append("\n")
            continue

        if hexval is not None:
            expect_destination = False
            if skip:
                continue
            if skip_chars:
                skip_chars -= 1
                continue
            out.append(bytes([int(hexval, 16)]).decode("cp1252", errors="replace"))
            continue

        if literal is not None:
            expect_destination = False
            if skip:
                continue
            chunk = literal.replace("\r", "").replace("\n", "")
            if skip_chars and chunk:
                consumed = min(skip_chars, len(chunk))
                skip_chars -= consumed
                chunk = chunk[consumed:]
            if chunk:
                out.append(chunk)

    return "".join(out)[:MAX_TOTAL_CHARS]
