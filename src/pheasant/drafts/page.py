from __future__ import annotations

import html
import os
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from functools import cache
from importlib.resources import files
from typing import Any

from pheasant.drafts import ADDED_LABEL
from pheasant.drafts.theme import css_variables, mark_uri, theme
from pheasant.drafts.view import lead, meta, stamp, summary, where

POLICY = (
    "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
    "img-src data:; form-action 'none'; base-uri 'none'"
)

_OPEN = (
    "addEventListener('click',event=>{const link=event.target.closest('a[href^=\"#\"]');"
    "if(!link)return;const found=document.getElementById(link.getAttribute('href').slice(1));"
    "if(!found)return;event.preventDefault();const box=found.querySelector('details');"
    "if(box)box.open=true;found.scrollIntoView({block:'center'});});"
)


@cache
def _stylesheet() -> str:
    return files("pheasant.drafts").joinpath("page.css").read_text(encoding="utf-8")


def _css(knowledge_base: str) -> str:
    footer = "".join(" " if char in '\\"\n\r<>' else char for char in knowledge_base)
    values = {
        "font": f'"{theme()["font"]}",{theme()["fallback"]}',
        "light": css_variables("light"),
        "dark": css_variables("dark"),
        "soft": theme()["light"]["soft"],
        "footer": footer,
    }
    out = _stylesheet()
    for name, value in values.items():
        out = out.replace(f"@@{name}@@", str(value))
    return out


def esc(value: Any) -> str:
    return html.escape(str(value or ""), quote=True)


def _marks(unit: dict[str, Any]) -> str:
    if unit["origin"] == "added":
        return f'<span class="added">{ADDED_LABEL}</span>'
    return "".join(
        f'<a class="cite" href="#source-{n}" aria-label="Source {n}">[{n}]</a>'
        for n in unit["citations"]
    )


def _block(block: dict[str, Any]) -> str:
    held = block["sentences"]
    if block["type"] == "table":
        head = "".join(f'<th scope="col">{esc(name)}</th>' for name in block["columns"])
        rows = []
        for unit in held:
            cells = [f"<td>{esc(cell)}" for cell in unit["cells"]]
            cells[-1] += _marks(unit)
            rows.append(f'<tr data-sentence="{esc(unit["id"])}">{"</td>".join(cells)}</td></tr>')
        return (
            f'<div class="scroll"><table><thead><tr>{head}</tr></thead>'
            f"<tbody>{''.join(rows)}</tbody></table></div>"
        )
    if block["type"] == "code":
        unit = held[0]
        return f'<pre data-sentence="{esc(unit["id"])}">{esc(unit["text"])}</pre>' + (
            f"<p>{_marks(unit)}</p>" if _marks(unit) else ""
        )
    if block["type"] == "paragraph":
        spans = " ".join(
            f'<span data-sentence="{esc(unit["id"])}">{esc(unit["text"])}{_marks(unit)}</span>'
            for unit in held
        )
        return f"<p>{spans}</p>"
    tag = "ol" if block["type"] == "steps" else "ul"
    items = "".join(
        f'<li data-sentence="{esc(unit["id"])}">{esc(unit["text"])}{_marks(unit)}</li>'
        for unit in held
    )
    return f"<{tag}>{items}</{tag}>"


def _source(citation: dict[str, Any]) -> str:
    return (
        f'<li id="source-{citation["index"]}" value="{citation["index"]}">{esc(where(citation))}'
        f'<details><summary class="screen">Passage</summary>'
        f"<blockquote>{esc(citation['passage'])}</blockquote></details></li>"
    )


def html_page(view: dict[str, Any], *, mode: str | None = None) -> str:
    themed = f' data-theme="{mode}"' if mode in {"light", "dark"} else ""
    leads = " ".join(f"<b>{esc(name)}:</b> {esc(value)}." for name, value in lead(view))
    body = "".join(
        f"<section><h2>{esc(section['heading'])}</h2>"
        + "".join(_block(block) for block in section["blocks"])
        + "</section>"
        for section in view["sections"]
        if section["blocks"]
    )
    foot = ""
    if view["not_covered"]:
        foot += "<h2>Not covered by the sources</h2><ul>" + "".join(
            f"<li><b>{esc(gap['section'])}:</b> {esc(gap['text'])}</li>"
            for gap in view["not_covered"]
        )
        foot += "</ul>"
    if view["citations"]:
        foot += f"<h2>Sources</h2><ol>{''.join(map(_source, view['citations']))}</ol>"
    created = str(view["updated_at"])
    return (
        f'<!doctype html><html lang="en"{themed}><head><meta charset="utf-8">'
        f'<meta http-equiv="Content-Security-Policy" content="{POLICY}">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        f"<title>{esc(view['title'])}</title>"
        f'<meta name="dcterms.created" content="{esc(created)}">'
        f'<meta name="dcterms.modified" content="{esc(created)}">'
        '<meta name="generator" content="pheasant">'
        f"<style>{_css(str(view['knowledge_base']))}</style></head><body><main>"
        f'<div class="brand"><img src="{mark_uri()}" alt="pheasant logo">pheasant</div>'
        f'<h1>{esc(view["title"])}</h1><p class="meta">{esc(meta(view))}</p>'
        + (f'<p class="lead">{leads}</p>' if leads else "")
        + body
        + f"<footer>{foot}<p>{esc(summary(view))}</p>"
        f'<p class="meta">{esc(stamp(view))}</p></footer></main>'
        f"<script>{_OPEN}</script></body></html>"
    )


def html_file(view: dict[str, Any]) -> bytes:
    return html_page(view).encode("utf-8")


_CLOCK = threading.Lock()


@contextmanager
def _font_clock(when: str) -> Iterator[None]:
    with _CLOCK:
        before = os.environ.get("SOURCE_DATE_EPOCH")
        os.environ["SOURCE_DATE_EPOCH"] = str(int(datetime.fromisoformat(when).timestamp()))
        try:
            yield
        finally:
            if before is None:
                os.environ.pop("SOURCE_DATE_EPOCH", None)
            else:
                os.environ["SOURCE_DATE_EPOCH"] = before


def pdf_file(view: dict[str, Any]) -> bytes:
    import hashlib

    try:
        import weasyprint
        from weasyprint.urls import URLFetcher
    except (ImportError, OSError) as exc:
        raise RuntimeError(
            "PDF needs WeasyPrint and the Pango library, and this server can't load them"
        ) from exc
    page = html_page(view, mode="light").replace(f"<script>{_OPEN}</script>", "")
    identifier = hashlib.sha256(f"{view['id']}:{view['revision']}".encode()).digest()[:16]
    document = weasyprint.HTML(
        string=page, url_fetcher=URLFetcher(allowed_protocols=["data"]), base_url=None
    )
    with _font_clock(str(view["updated_at"])):
        return document.write_pdf(pdf_variant="pdf/ua-1", pdf_identifier=identifier)
