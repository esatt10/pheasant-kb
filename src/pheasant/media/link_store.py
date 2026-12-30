from __future__ import annotations

import logging
from collections.abc import Sequence
from typing import Any

from pheasant.media import captions
from pheasant.media.trouble import Trouble
from pheasant.persistence import media_link_tables as links
from pheasant.registry.kb_names import qualify
from pheasant.web import video_sites
from pheasant.web.media_fetch import Fetcher

logger = logging.getLogger(__name__)

SOURCE = "videos"
TYPE = "media_links"


def source_for(config: Any, state: Any, kb_id: str) -> str:
    from pheasant.config.schema import PLACEHOLDER_SOURCE_PATH, PheasantConfig
    from pheasant.registry.source_registry import SourceRegistry

    configured = config.knowledge_base_id
    for number in range(1, 50):
        local = SOURCE if number == 1 else f"{SOURCE}-{number}"
        name = qualify(kb_id, local, configured)
        held = state.get_source(name)
        if held and str(held.get("type")) == TYPE and not state.source_removed(name):
            SourceRegistry(config, state).adopt(name)
            return name
        if held and not state.source_removed(name):
            continue
        payload = {
            "name": name,
            "type": TYPE,
            "path": PLACEHOLDER_SOURCE_PATH,
            "description": "Videos and sound files added by their web address.",
        }
        source = PheasantConfig.model_validate({"sources": [payload]}).sources[0]
        SourceRegistry(config, state).register_source(source)
        config.sources = [one for one in config.sources if one.name != name]
        config.sources.append(source)
        return name
    raise ValueError("no free name for the videos source")


def caption_text(fetcher: Fetcher, url: str | None) -> str | None:
    if not url:
        return None
    try:
        body, _ = fetcher.small(url)
        text = body.decode("utf-8", "replace")
        return text if captions.cues(text) else None
    except (Trouble, ValueError) as exc:
        logger.info("the caption file %s was not used: %s", url, exc)
        return None


def add_files(engine: Any, kb_id: str, source_name: str, rows: Sequence[dict[str, Any]]) -> None:
    from pheasant.sync.lanes import publish_sources
    from pheasant.sync.queue import queue_from_config

    target = source_for(engine.config, engine.state, kb_id)
    fetcher = Fetcher()
    for row in rows:
        link = video_sites.identify(row["url"])
        if link is None:
            continue
        links.add(
            engine.state,
            target,
            {
                "url": link.url,
                "kind": link.kind,
                "site": link.site,
                "title": row["title"],
                "duration_ms": row["duration_ms"],
                "captions": caption_text(fetcher, row["captions"]),
            },
            "pheasant",
        )
    links.set_found(engine.state, [source_name], [row["url"] for row in rows], links.ADDED)
    queue = queue_from_config(engine.config, engine.state)
    if queue is not None:
        queue.close()
        publish_sources(engine, "incremental", names=[target])
