from __future__ import annotations

import logging
import re
import zlib
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol, runtime_checkable
from urllib.parse import urlparse

from pheasant import cancel_scope
from pheasant.ingestion._modal import sidecar_text as _sidecar_text
from pheasant.ingestion.html_text import (  # noqa: F401 - re-exported
    HTML_CHROME_VERSION,
    ChromeStrippingExtractor,
    extract_html_text,
    html_chrome_enabled,
)
from pheasant.ingestion.pdf_pages import (
    PdfPages,
    _pdfium,
    pdf_page_texts,
)
from pheasant.ingestion.text_tidy import PagedText, _tidy, paged_text  # noqa: F401

if TYPE_CHECKING:
    from pheasant.config.schema import ExtractorSettings

logger = logging.getLogger(__name__)

EXTRACT_SIDECAR_SUFFIX = ".extract.txt"

PDF_EXTENSIONS = {".pdf"}
DOCX_EXTENSIONS = {".docx"}
PPTX_EXTENSIONS = {".pptx"}
XLSX_EXTENSIONS = {".xlsx"}
DOC_EXTENSIONS = {".doc"}
RTF_EXTENSIONS = {".rtf"}
EPUB_EXTENSIONS = {".epub"}
HTML_EXTENSIONS = {".html", ".htm", ".xhtml"}

EXTRACTED_EXTENSIONS = (
    PDF_EXTENSIONS
    | DOCX_EXTENSIONS
    | PPTX_EXTENSIONS
    | XLSX_EXTENSIONS
    | DOC_EXTENSIONS
    | RTF_EXTENSIONS
    | EPUB_EXTENSIONS
)

MAX_STREAM_INFLATED_BYTES = 32 * 1024 * 1024
MAX_TOTAL_TEXT_CHARS = 8 * 1024 * 1024

_DOCX_MAIN_NS = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


@runtime_checkable
class DocumentExtractor(Protocol):
    model: str
    calls: int

    def extract(self, content: bytes, relative_path: str) -> str: ...


_STREAM_KEYWORD = re.compile(rb"(?<![A-Za-z])stream[\r\n]")
_LENGTH_RE = re.compile(rb"/Length\s+(\d+)")


def _inflate(data: bytes) -> bytes | None:
    try:
        obj = zlib.decompressobj()
        out = obj.decompress(data, MAX_STREAM_INFLATED_BYTES)
        return out or None
    except zlib.error:
        return None


def iter_pdf_content_streams(content: bytes) -> list[bytes]:
    streams: list[bytes] = []
    for match in _STREAM_KEYWORD.finditer(content):
        start = match.end()
        end = content.find(b"endstream", start)
        if end == -1:
            end = len(content)
        raw = content[start:end]
        if not raw:
            continue
        inflated = _inflate(raw)
        if inflated is not None:
            streams.append(inflated)
            continue
        header = content[max(0, match.start() - 512) : match.start()]
        declared_lengths = _LENGTH_RE.findall(header)
        if declared_lengths:
            declared = int(declared_lengths[-1])
            if 0 < declared <= len(raw):
                raw = raw[:declared]
        if b"Tj" in raw or b"TJ" in raw or b"BT" in raw:
            streams.append(raw)
    return streams


def _decode_pdf_literal(raw: bytes) -> bytes:
    out = bytearray()
    i = 0
    simple = {
        ord("n"): 10,
        ord("r"): 13,
        ord("t"): 9,
        ord("b"): 8,
        ord("f"): 12,
        ord("("): 40,
        ord(")"): 41,
        ord("\\"): 92,
    }
    while i < len(raw):
        byte = raw[i]
        if byte != 0x5C:
            out.append(byte)
            i += 1
            continue
        i += 1
        if i >= len(raw):
            break
        nxt = raw[i]
        if nxt in simple:
            out.append(simple[nxt])
            i += 1
        elif 0x30 <= nxt <= 0x37:
            digits = bytearray()
            while i < len(raw) and len(digits) < 3 and 0x30 <= raw[i] <= 0x37:
                digits.append(raw[i])
                i += 1
            out.append(int(digits.decode("ascii"), 8) & 0xFF)
        elif nxt in (10, 13):
            i += 1
            if nxt == 13 and i < len(raw) and raw[i] == 10:
                i += 1
        else:
            out.append(nxt)
            i += 1
    return bytes(out)


def _decode_pdf_text_bytes(raw: bytes) -> str:
    if raw.startswith((b"\xfe\xff", b"\xff\xfe")):
        return raw.decode("utf-16", errors="ignore")
    return raw.decode("cp1252", errors="replace")


def scan_pdf_content_stream(stream: bytes) -> str:
    out: list[str] = []
    pending: list[str] = []
    i = 0
    n = len(stream)

    def flush_line() -> None:
        if pending:
            out.append("".join(pending))
            pending.clear()
        elif out and out[-1] != "":
            out.append("")

    while i < n:
        byte = stream[i]
        if byte == 0x28:
            depth = 1
            i += 1
            start = i
            while i < n and depth:
                if stream[i] == 0x5C:
                    i += 2
                    continue
                if stream[i] == 0x28:
                    depth += 1
                elif stream[i] == 0x29:
                    depth -= 1
                    if depth == 0:
                        break
                i += 1
            literal = stream[start:i]
            i += 1
            pending.append(_decode_pdf_text_bytes(_decode_pdf_literal(literal)))
        elif byte == 0x3C and i + 1 < n and stream[i + 1] != 0x3C:
            end = stream.find(b">", i + 1)
            if end == -1:
                break
            hex_digits = bytes(c for c in stream[i + 1 : end] if not chr(c).isspace())
            if len(hex_digits) % 2:
                hex_digits += b"0"
            try:
                pending.append(_decode_pdf_text_bytes(bytes.fromhex(hex_digits.decode("ascii"))))
            except ValueError:
                pass
            i = end + 1
        elif byte == 0x25:
            while i < n and stream[i] not in (10, 13):
                i += 1
        elif chr(byte).isalpha() or byte == 0x27 or byte == 0x22:
            start = i
            while i < n and (chr(stream[i]).isalnum() or stream[i] in (0x2A, 0x27, 0x22)):
                i += 1
            op = stream[start:i]
            if op in (b"Tj", b"'", b'"'):
                if pending:
                    out.append("".join(pending))
                    pending.clear()
                if op in (b"'", b'"'):
                    out.append("")
            elif op == b"TJ":
                if pending:
                    out.append("".join(pending))
                    pending.clear()
            elif op in (b"Td", b"TD", b"T*", b"ET"):
                flush_line()
            else:
                pending.clear()
        else:
            i += 1

    if pending:
        out.append("".join(pending))
    return "\n".join(out)


def extract_pdf_text_builtin(content: bytes, math: bool = False) -> str:
    if math:
        try:
            from pheasant.ingestion.pdf_glyphs import math_text

            rewritten = math_text(content)
        except Exception as exc:  # noqa: BLE001 - equations are an improvement, never a failure
            logger.warning("PDF equation reading failed (%s); using the plain scan", exc)
            rewritten = None
        if rewritten is not None:
            return _tidy(rewritten)
    parts: list[str] = []
    total = 0
    for stream in iter_pdf_content_streams(content):
        text = scan_pdf_content_stream(stream)
        if not text.strip():
            continue
        parts.append(text)
        total += len(text)
        if total >= MAX_TOTAL_TEXT_CHARS:
            logger.warning("PDF extraction hit the %d-char cap; truncating", MAX_TOTAL_TEXT_CHARS)
            break
    return _tidy("\n".join(parts))


def extract_docx_text_builtin(content: bytes, math: bool = False) -> str:
    from pheasant.ingestion.docx_text import extract_docx_text

    return extract_docx_text(content, math=math)


_FORMAT_BY_EXTENSION: dict[str, str] = {
    **dict.fromkeys(PDF_EXTENSIONS, "pdf"),
    **dict.fromkeys(DOCX_EXTENSIONS, "docx"),
    **dict.fromkeys(PPTX_EXTENSIONS, "pptx"),
    **dict.fromkeys(XLSX_EXTENSIONS, "xlsx"),
    **dict.fromkeys(DOC_EXTENSIONS, "doc"),
    **dict.fromkeys(RTF_EXTENSIONS, "rtf"),
    **dict.fromkeys(EPUB_EXTENSIONS, "epub"),
    **dict.fromkeys(HTML_EXTENSIONS, "html"),
}


def _format_for(relative_path: str) -> str | None:
    return _FORMAT_BY_EXTENSION.get(Path(relative_path).suffix.lower())


def extract_builtin(kind: str | None, content: bytes, math: bool = False) -> str:
    if kind == "pdf":
        return extract_pdf_text_builtin(content, math=math)
    if kind == "docx":
        return extract_docx_text_builtin(content, math=math)
    if kind == "html":
        return extract_html_text(content)
    if kind == "pptx":
        from pheasant.ingestion.office import extract_pptx_text

        return _tidy(extract_pptx_text(content))
    if kind == "xlsx":
        from pheasant.ingestion.office import extract_xlsx_text

        return _tidy(extract_xlsx_text(content))
    if kind == "epub":
        from pheasant.ingestion.office import extract_epub_text

        return _tidy(extract_epub_text(content))
    if kind == "rtf":
        from pheasant.ingestion.office import extract_rtf_text

        return _tidy(extract_rtf_text(content))
    if kind == "doc":
        from pheasant.ingestion.msdoc import extract_doc_text

        return _tidy(extract_doc_text(content))
    return ""


class BuiltinExtractor:
    def __init__(self, model: str = "builtin", math: bool = False):
        self.model = model
        self.calls = 0
        self.math = math

    def extract(self, content: bytes, relative_path: str, sidecar: bytes | None = None) -> str:
        authored = _sidecar_text(sidecar)
        if authored is not None:
            return authored
        self.calls += 1
        return extract_builtin(_format_for(relative_path), content, math=self.math)


class NativeExtractor:
    def __init__(
        self, model: str = "native", pdf_pages: PdfPages | None = None, math: bool = False
    ):
        self.model = model
        self.calls = 0
        self.math = math
        self._builtin = BuiltinExtractor(math=math)
        self.pdf_pages = pdf_pages

    def extract(self, content: bytes, relative_path: str, sidecar: bytes | None = None) -> str:
        authored = _sidecar_text(sidecar)
        if authored is not None:
            return authored
        self.calls += 1
        kind = _format_for(relative_path)
        if kind == "pdf":
            return self._extract_pdf(content, relative_path)
        if kind == "docx":
            return self._extract_docx(content, relative_path)
        if kind == "epub":
            return self._extract_epub(content, relative_path)
        return extract_builtin(kind, content, math=self.math)

    def _extract_pdf(self, content: bytes, relative_path: str) -> str:
        if _pdfium() is None:
            logger.debug("pypdfium2 unavailable; using builtin PDF extraction")
            return extract_pdf_text_builtin(content)
        try:
            if self.pdf_pages is None:
                pages = pdf_page_texts(content, math=True) if self.math else pdf_page_texts(content)
            else:
                pages = self.pdf_pages(content, relative_path)
            return paged_text(list(pages))
        except cancel_scope.Stopped:
            raise
        except Exception as exc:
            logger.warning("PDFium failed on %s (%s); using builtin", relative_path, exc)
            return extract_pdf_text_builtin(content)

    def _extract_epub(self, content: bytes, relative_path: str) -> str:
        try:
            return extract_builtin("epub", content)
        except Exception as exc:  # noqa: BLE001 - never abort a sync on one book
            logger.warning("EPUB extraction failed on %s (%s)", relative_path, exc)
            return ""

    def _extract_docx(self, content: bytes, relative_path: str) -> str:
        import io

        try:
            import docx  # type: ignore[import-not-found]
        except ModuleNotFoundError:
            logger.debug("python-docx unavailable; using builtin DOCX extraction")
            return extract_docx_text_builtin(content)
        try:
            document = docx.Document(io.BytesIO(content))
            lines = [self._paragraph(paragraph) for paragraph in document.paragraphs]
            for table in document.tables:
                for row in table.rows:
                    lines.extend(self._cell(cell) for cell in row.cells)
            return _tidy("\n".join(lines))
        except Exception as exc:
            logger.warning("python-docx failed on %s (%s); using builtin", relative_path, exc)
            return extract_docx_text_builtin(content, math=self.math)

    def _paragraph(self, paragraph: Any) -> str:
        if self.math:
            from pheasant.ingestion.omml import contains_math

            if contains_math(paragraph._p):
                from pheasant.ingestion.docx_text import docx_paragraph_text

                return docx_paragraph_text(paragraph._p)
        return paragraph.text

    def _cell(self, cell: Any) -> str:
        if self.math:
            return "\n".join(self._paragraph(paragraph) for paragraph in cell.paragraphs)
        return cell.text


class AutoExtractor:
    def __init__(self, model: str = "auto", pdf_pages: PdfPages | None = None, math: bool = False):
        self.model = model
        self.calls = 0
        self.math = math
        self._native = NativeExtractor(pdf_pages=pdf_pages, math=math)
        self._builtin = BuiltinExtractor(math=math)

    @property
    def pdf_pages(self) -> PdfPages | None:
        return self._native.pdf_pages

    @pdf_pages.setter
    def pdf_pages(self, provider: PdfPages | None) -> None:
        self._native.pdf_pages = provider

    def extract(self, content: bytes, relative_path: str, sidecar: bytes | None = None) -> str:
        authored = _sidecar_text(sidecar)
        if authored is not None:
            return authored
        self.calls += 1
        try:
            text = self._native.extract(content, relative_path)
        except cancel_scope.Stopped:
            raise
        except Exception as exc:
            logger.warning("native extraction failed on %s: %s", relative_path, exc)
            text = ""
        if text.strip():
            return text
        try:
            return self._builtin.extract(content, relative_path)
        except Exception as exc:
            logger.warning("builtin extraction failed on %s: %s", relative_path, exc)
            return ""


def build_extractor(settings: ExtractorSettings) -> DocumentExtractor:
    extractor = _build_provider(settings)
    if html_chrome_enabled(settings):
        return ChromeStrippingExtractor(extractor)
    return extractor


def _build_provider(settings: ExtractorSettings) -> DocumentExtractor:
    provider = (settings.provider or "auto").lower()
    math = math_enabled(settings)
    if provider == "auto":
        return AutoExtractor(math=math)
    if provider == "builtin":
        return BuiltinExtractor(math=math)
    if provider == "native":
        return NativeExtractor(math=math)
    if provider == "sandboxed":
        from pheasant.ingestion.extractor_sandbox import SandboxedExtractor

        return SandboxedExtractor(fallback=AutoExtractor(math=math), math=math)
    raise ValueError(
        f"Unsupported ingestion.extractor.provider {settings.provider!r}; "
        "expected 'auto', 'native', 'builtin' or 'sandboxed'"
    )


def math_enabled(settings: Any) -> bool:
    return str(getattr(settings, "math", "off") or "off").strip().lower() == "latex"


def extractable_extensions(settings: ExtractorSettings | None = None) -> set[str]:
    extensions = set(EXTRACTED_EXTENSIONS)
    if settings is not None and getattr(settings, "html_text", False):
        extensions |= set(HTML_EXTENSIONS)
    return extensions


def source_includes_documents(source: Any) -> bool:
    includes = list(getattr(source, "include", None) or [])
    from pheasant.ingestion.content_types import source_includes_zip

    if source_includes_zip(source):
        return True
    if str(getattr(getattr(source, "type", None), "value", getattr(source, "type", ""))) == (
        "sharepoint"
    ):
        return True
    broad = {"*", "**", "**/*", "*.*", "**/*.*"}
    admitted = tuple(EXTRACTED_EXTENSIONS)
    if any(
        pattern.replace("\\", "/").lower().rstrip("/") in broad
        or pattern.lower().endswith(admitted)
        for pattern in includes
    ):
        return True
    return any(
        urlparse(str(url)).path.lower().endswith(admitted)
        for url in getattr(source, "urls", None) or []
    )


def config_has_document_source(config: Any) -> bool:
    return any(source_includes_documents(source) for source in getattr(config, "sources", []))


def extractor_from_config(config: Any, *, source: Any = None) -> DocumentExtractor | None:
    settings = getattr(getattr(config, "ingestion", None), "extractor", None)
    if settings is None:
        return None
    html_on = bool(getattr(settings, "html_text", False))
    wanted = (
        source_includes_documents(source)
        if source is not None
        else config_has_document_source(config)
    )
    if not wanted and not html_on:
        return None
    try:
        return build_extractor(settings)
    except ValueError as exc:
        logger.warning("Document extraction disabled: %s", exc)
        return None
