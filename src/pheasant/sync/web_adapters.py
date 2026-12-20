from __future__ import annotations

import json
import re
from collections.abc import Callable
from typing import Any, Protocol
from urllib.parse import quote, urlparse

from pheasant.sync.connectors import logger

WEB_ADAPTERS_VERSION = 1

Fetch = Callable[[str], dict[str, Any]]


class SiteAdapter(Protocol):
    name: str
    suffix: str
    mime_type: str

    def matches(self, url: str) -> bool: ...

    def fetch(self, url: str, fetch: Fetch, cache: dict[str, Any]) -> dict[str, Any]: ...


class SiteAdapterError(RuntimeError): ...


class TerraformRegistryAdapter:
    name = "terraform-registry"
    suffix = ".md"
    mime_type = "text/markdown"
    hosts = frozenset({"registry.terraform.io"})
    api_base = "https://registry.terraform.io"
    _route = re.compile(
        r"^/providers/(?P<ns>[^/]+)/(?P<name>[^/]+)/(?P<version>[^/]+)/docs"
        r"(?:/(?P<category>[^/]+)/(?P<slug>[^/]+))?/?$"
    )

    def _parts(self, url: str) -> dict[str, str] | None:
        parsed = urlparse(url)
        if (parsed.hostname or "").lower() not in self.hosts:
            return None
        found = self._route.match(parsed.path)
        return found.groupdict() if found else None

    def matches(self, url: str) -> bool:
        return self._parts(url) is not None

    def fetch(self, url: str, fetch: Fetch, cache: dict[str, Any]) -> dict[str, Any]:
        parts = self._parts(url)
        if parts is None:  # pragma: no cover - callers ask `matches` first
            raise SiteAdapterError(f"not a Terraform Registry docs URL: {url}")
        provider = f"{quote(parts['ns'], safe='')}/{quote(parts['name'], safe='')}"
        version = parts["version"]
        listing_url = f"{self.api_base}/v1/providers/{provider}"
        if version != "latest":
            listing_url += f"/{quote(version, safe='')}"
        listing = cache.get(listing_url)
        if listing is None:
            listing = _json(fetch(listing_url), listing_url)
            cache[listing_url] = listing
        category = parts["category"] or "overview"
        slug = parts["slug"] or "index"
        candidates = [
            doc
            for doc in listing.get("docs") or []
            if doc.get("category") == category and doc.get("slug") == slug
        ]
        if not candidates:
            raise SiteAdapterError(
                f"the Terraform Registry lists no {category}/{slug} page for "
                f"{parts['ns']}/{parts['name']} {listing.get('version') or version}: {url}"
            )
        doc = next((d for d in candidates if d.get("language") == "hcl"), candidates[0])
        doc_url = f"{self.api_base}/v2/provider-docs/{quote(str(doc['id']), safe='')}"
        response = fetch(doc_url)
        attributes = (_json(response, doc_url).get("data") or {}).get("attributes") or {}
        content = attributes.get("content")
        if not isinstance(content, str) or not content.strip():
            raise SiteAdapterError(f"the Terraform Registry returned no content for {url}")
        if attributes.get("truncated"):
            logger.warning("Terraform Registry: %s is truncated in the registry's API", url)
        return {
            "not_modified": False,
            "content": content.encode("utf-8"),
            "mime_type": self.mime_type,
            "etag": None,
            "last_modified": None,
            "headers": response.get("headers") or {},
            "adapter": self.name,
            "api_url": doc_url,
            "version": listing.get("version"),
        }


def _json(response: dict[str, Any], url: str) -> dict[str, Any]:
    try:
        parsed = json.loads(response.get("content") or b"")
    except ValueError as exc:
        raise SiteAdapterError(f"{url} did not return JSON: {exc}") from exc
    if not isinstance(parsed, dict):
        raise SiteAdapterError(f"{url} returned JSON that is not an object")
    return parsed


SITE_ADAPTERS: tuple[SiteAdapter, ...] = (TerraformRegistryAdapter(),)


def adapter_for(url: str) -> SiteAdapter | None:
    return next((adapter for adapter in SITE_ADAPTERS if adapter.matches(url)), None)


def adapted_names(urls: list[str]) -> list[str]:
    return sorted({adapter.name for url in urls if (adapter := adapter_for(url)) is not None})
