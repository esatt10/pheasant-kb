"""Read operator-installed open technology catalog snapshots."""

from __future__ import annotations

import csv
import json
import os
import re
from functools import lru_cache
from pathlib import Path

from pydantic import ValidationError

from pheasant_gtm.catalog import TechnologyWatch, words

_CONTEXT = ["software", "platform", "system", "tool", "experience with"]


def _terms_from_onet(path: Path):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        for row in csv.DictReader(stream, delimiter="\t"):
            name = (row.get("Workplace Example") or row.get("Example") or "").strip()
            code = row.get("Element ID") or row.get("Commodity Code")
            if name and code:
                yield {
                    "name": name,
                    "category": row.get("Element Name")
                    or row.get("Commodity Title")
                    or "O*NET technology skill",
                    "context": _CONTEXT if len(words(name).split()) == 1 else [],
                    "catalog_id": f"onet:{code}:{words(name).replace(' ', '-')}",
                }


def _terms_from_wikidata(path: Path):
    entities = json.loads(path.read_text(encoding="utf-8"))["entities"]
    for key, entity in entities.items():
        if not re.fullmatch(r"Q[1-9][0-9]{0,11}", key):
            continue
        name = entity.get("labels", {}).get("en", {}).get("value")
        if not name:
            continue
        yield {
            "name": name,
            "aliases": [
                alias["value"]
                for alias in entity.get("aliases", {}).get("en", [])[:12]
                if isinstance(alias.get("value"), str)
            ],
            "description": entity.get("descriptions", {}).get("en", {}).get("value"),
            "context": _CONTEXT,
            "category": "Wikidata software",
            "catalog_id": f"wikidata:{key}",
        }


@lru_cache(maxsize=8)
def _snapshot(source: str, path: Path, modified: int, size: int) -> tuple[TechnologyWatch, ...]:
    del modified, size  # Invalidate when the operator replaces the snapshot.
    entries = {}
    rows = _terms_from_onet(path) if source == "onet" else _terms_from_wikidata(path)
    for row in rows:
        try:
            entry = TechnologyWatch.model_validate(row)
        except ValidationError:
            continue
        key = entry.catalog_id if source == "wikidata" else words(entry.name)
        entries.setdefault(key, entry)
        if len(entries) >= 5000:
            break
    return tuple(entries.values())


def load() -> tuple[list[TechnologyWatch], dict]:
    entries = []
    outcomes = {}
    for source, variable in (
        ("onet", "PHEASANT_GTM_ONET_TECHNOLOGIES"),
        ("wikidata", "PHEASANT_GTM_WIKIDATA_SOFTWARE"),
    ):
        if not (location := os.getenv(variable)):
            continue
        try:
            path = Path(location)
            stat = path.stat()
            if not path.is_file() or stat.st_size > 32_000_000:
                raise ValueError("invalid catalog snapshot size")
            items = _snapshot(source, path, stat.st_mtime_ns, stat.st_size)
        except (OSError, ValueError, TypeError, AttributeError, KeyError, csv.Error):
            outcomes[source] = {"status": "unavailable"}
        else:
            entries.extend(items)
            outcomes[source] = {"status": "loaded", "entries": len(items)}
    return entries, outcomes
