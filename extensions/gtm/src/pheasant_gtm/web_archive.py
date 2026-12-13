"""Map admitted GTM crawl documents onto the host's ordinary web artifacts."""

from __future__ import annotations

import re
from hashlib import sha256
from urllib.parse import urlsplit

from pheasant.ingestion.media import PAGE_SUFFIX, MediaStore
from pheasant.sync.connectors import ConnectorItem, ConnectorPayload
from pheasant_gtm.sources import Document, plausible_prose

PLAIN = "text/plain"
HTML = "text/html"
LINKS_DOCUMENT = "research-links.md"


def reference(url: str) -> str:
    return sha256(url.encode()).hexdigest()[:24]


def capture(store: MediaStore | None, captures: dict, url: str, mime: str, body: str) -> None:
    if store is None or mime.partition(";")[0].strip().lower() not in {
        HTML,
        "application/xhtml+xml",
    }:
        return
    content = body.encode()
    digest = sha256(content).hexdigest()
    if store.put(digest, PAGE_SUFFIX, content) is not None:
        captures[url] = {"sha256": digest, "size_bytes": len(content)}


def admitted(documents: list[Document], captures: dict) -> dict[str, dict]:
    pages = {}
    for doc in documents:
        if not doc.attributed or doc.quarantined or not doc.text.strip():
            continue
        text = "\n\n".join(part for part in (doc.title, doc.text) if part)
        content = text.encode()
        original = captures.get(doc.url)
        html = original is not None and original["sha256"] == doc.content_sha256
        pages[reference(doc.url)] = {
            "url": doc.url,
            "mime_type": HTML if html else PLAIN,
            # The revision is the text that is indexed (`payload` hands it over
            # as `normalized_text`), never the markup around it: a page's HTML
            # changes on every fetch (nonces, cache-busting query strings), and
            # keyed on it a refresh re-indexed every page of every company --
            # 408 and 452 unchanged documents per catalog sync on prod pre.10.
            "sha256": sha256(content).hexdigest(),
            "size_bytes": original["size_bytes"] if html else len(content),
            "text": text,
            **({"html_sha256": original["sha256"]} if html else {}),
            # Not part of the revision: what a page is trusted as changes how
            # it is read (``native_description.secondary_pages``), not its text.
            **({"standing": doc.standing} if doc.standing else {}),
        }
    return pages


def research_documents(profile: dict, pages: dict, parsed: dict | None = None) -> list[Document]:
    packets = {
        (packet["url"], packet.get("content_sha256")): packet
        for packet in (parsed or {}).values()
        if isinstance(packet, dict) and isinstance(packet.get("url"), str)
    }
    documents = []
    for row in profile["source_outcomes"]:
        if not row["attributed"] or row["quarantined"]:
            continue
        page = pages.get(reference(row["url"]))
        if not page or not plausible_prose(page["text"][:16384]):
            continue
        title = row["title"] or ""
        packet = packets.get((row["url"], row.get("content_sha256")), {})
        documents.append(
            Document(
                row["url"],
                title,
                row["kind"],
                page["text"].removeprefix(f"{title}\n\n") if title else page["text"],
                published=row["published"],
                fetched_at=row["accessed_at"],
                active_board=row.get("active_board", False),
                expires=row.get("expires"),
                attributed=True,
                origin=packet.get("origin") or row["url"],
                content_sha256=row.get("content_sha256", ""),
                records=packet.get("records", []),
                links=packet.get("links", []),
                script_shell=packet.get("script_shell", False),
                acquisition=row.get("acquisition", "page"),
                acquired_from=row.get("acquired_from"),
                job_id=row.get("job_id"),
                employer=row.get("employer"),
                apply_url=row.get("apply_url"),
                ats=row.get("ats"),
            )
        )
    return documents


def page_file(key: str, url: str) -> str:
    """A saved page's file name under ``pages/``: its URL path, then its reference."""
    slug = re.sub(r"[^a-zA-Z0-9]+", "-", urlsplit(url).path.strip("/")).strip("-")
    return f"{slug[:60].lower() or 'home'}-{key}.txt"


def items(pages: dict, source: str, company: str | None = None) -> list[ConnectorItem]:
    directory = f"{company}/pages" if company else "pages"
    result = []
    for key, page in sorted(pages.items()):
        url = page["url"]
        result.append(
            ConnectorItem(
                identity=f"gtm:{source}:{directory}:{key}",
                relative_path=f"{directory}/{page_file(key, url)}",
                uri=url,
                mime_type=page["mime_type"],
                sha256=page["sha256"],
                size_bytes=page["size_bytes"],
                metadata={"company_id": company, "page_reference": key},
            )
        )
    return result


def link_index(
    outcomes: list[dict], pages: dict, source: str, company: str | None = None
) -> ConnectorItem | None:
    """Index trusted publisher URLs whose research snapshot holds no page text."""
    urls = set()
    for outcome in outcomes:
        address = outcome["url"]
        if not outcome["attributed"] or outcome["quarantined"] or reference(address) in pages:
            continue
        parts = urlsplit(address)
        if parts.scheme in {"http", "https"} and parts.netloc and not re.search(r"[\s<>]", address):
            urls.add(address)
    if not urls:
        return None
    path = f"{company}/{LINKS_DOCUMENT}" if company else LINKS_DOCUMENT
    content = (
        "# GTM research links\n\n"
        "Research attributed these publisher URLs to the company. The archive has no "
        "page text for these addresses. Read the saved documents under `pages/`.\n\n"
        + "".join(f"- <{address}>\n" for address in sorted(urls))
    )
    encoded = content.encode()
    return ConnectorItem(
        identity=f"gtm:{source}:{path}",
        relative_path=path,
        uri=f"gtm:{source}/{path}",
        mime_type="text/markdown",
        sha256=sha256(encoded).hexdigest(),
        size_bytes=len(encoded),
        metadata={"company_id": company, "research_links": content},
    )


def inputs(items: list[ConnectorItem], evidence: list[dict]) -> dict[str, list[str]]:
    field_keys = {ref["id"]: ref["field_keys"] for ref in evidence}
    return {
        item.relative_path: sorted(field_keys.get(item.metadata["page_reference"], ()))
        for item in items
    }


def payload(item: ConnectorItem, page: dict, store: MediaStore | None) -> ConnectorPayload:
    if not page or item.sha256 != page["sha256"]:
        raise ValueError("GTM page checkpoint no longer matches the listed revision")
    text = page["text"]
    html = item.mime_type == HTML
    # A page admitted before revisions were text was keyed by its HTML digest.
    snapshot = page.get("html_sha256") or page["sha256"]
    body = store.get(snapshot, PAGE_SUFFIX) if html and store is not None else None
    if html and body is None:
        raise FileNotFoundError("GTM HTML snapshot is missing. Refresh the company to fetch it.")
    return ConnectorPayload(
        item,
        body if html else text.encode(),
        mime_type=item.mime_type,
        sha256=item.sha256,
        normalized_text=text,
    )
