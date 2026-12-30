from __future__ import annotations

import logging
from typing import Any
from urllib.parse import urlsplit

from pheasant.ingestion.media import media_store_for_config
from pheasant.media import choices
from pheasant.persistence import media_link_tables as links
from pheasant.web import page_videos

logger = logging.getLogger(__name__)

PAGE_SUFFIX = ".html"
MOST_BYTES = 8 << 20


def rows_of(page: page_videos.Page, page_url: str) -> list[dict[str, Any]]:
    about = {"page_url": page_url, "page_title": page.title}
    rows = [{**about, "captions": "", **one.as_dict()} for one in page.videos]
    for row in rows:
        row["title"] = row.get("title") or page.title
    return rows + [
        {**about, "url": url, "title": page.title, "how": "player", "state": links.UNREACHED}
        for url in page.unreached
    ]


def after_sync(engine: Any, source_name: str) -> None:
    state = engine.state
    if not state.rows("SELECT 1 FROM sources WHERE id=? AND type='web_collection'", (source_name,)):
        return
    links.forget_gone(state, source_name)
    looked = links.looked(state, source_name)
    store = media_store_for_config(engine.config)
    rows = state.rows(
        "SELECT id, path, sha256 FROM artifacts WHERE source_id=? AND path LIKE 'http%'",
        (source_name,),
    )
    for row in rows:
        artifact, sha256 = str(row["id"]), str(row["sha256"] or "")
        if looked.get(artifact) == sha256:
            continue
        held = store.path_for(sha256, PAGE_SUFFIX)
        if held is None or not held.is_file() or held.stat().st_size > MOST_BYTES:
            continue
        url = str(row["path"])
        page = page_videos.find(held.read_text("utf-8", "replace"), url)
        links.saw(state, source_name, artifact, sha256, rows_of(page, url))
    _read_allowed(engine, source_name)


def _read_allowed(engine: Any, source_name: str) -> None:
    settings, kb_id = choices.for_source(engine.config, engine.state, source_name)
    if settings.page_videos != "read_allowed" or settings.recordings == "off":
        return
    found = links.on_pages(engine.state, sources=[source_name], states=[links.FOUND])
    files = [row for row in found if _is_file(str(row["url"]))]
    if not files:
        return
    from pheasant.media import link_store

    link_store.add_files(engine, kb_id, source_name, files)


def _is_file(url: str) -> bool:
    from pheasant.web import video_sites

    link = video_sites.identify(url)
    return link is not None and link.kind == video_sites.FILE and bool(urlsplit(url).hostname)
