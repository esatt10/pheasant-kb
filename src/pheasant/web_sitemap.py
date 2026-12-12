"""Sitemap parsing shared by web sync and the isolated research worker."""

import re
from collections.abc import Iterator
from xml.etree import ElementTree


def sitemap_locations(text: str) -> tuple[str, Iterator[str]]:
    """Parse only the direct locations in a standard sitemap or sitemap index."""
    if re.search(r"<!\s*(?:DOCTYPE|ENTITY)", text, re.I):
        raise ValueError("Unsupported XML declaration")
    try:
        tree = ElementTree.fromstring(text)
    except ElementTree.ParseError as exc:
        raise ValueError("Malformed sitemap") from exc
    kind = tree.tag.rsplit("}", 1)[-1]
    entry_tag = {"sitemapindex": "sitemap", "urlset": "url"}.get(kind)
    if entry_tag is None:
        raise ValueError("Expected a sitemap")

    locations = (
        child.text
        for entry in tree
        if entry.tag.rsplit("}", 1)[-1] == entry_tag
        for child in entry
        if child.tag.rsplit("}", 1)[-1] == "loc" and child.text
    )
    return kind, locations
